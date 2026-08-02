from __future__ import annotations

from typing import Any

from factorio_companion.capabilities.site_support import (
    distance_squared as _distance_squared,
)
from factorio_companion.capabilities.site_support import (
    position_in_zone as _position_in_zone,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.enums import (
    RiskLevel,
)
from factorio_companion.contracts.models.world import (
    GoalSpec,
    RiskAssessment,
)
from factorio_companion.contracts.models.technology import (
    CapabilitySnapshot,
)
from factorio_companion.contracts.models.mission import (
    MissionStage,
    MissionState,
)
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.contracts.models.planning import (
    PlanAction,
    PlanRevision,
    VerificationSpec,
)
from factorio_companion.models import Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.packages import (
    make_work_packages as _make_work_packages,
)


class RocketLaunchCapabilityPlanner:
    """Compile an approved, physical launch against an existing live silo."""

    id = "nauvis-rocket-launch-v1"

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
    ):
        self.mission = mission
        self.stage = stage
        self.snapshot = snapshot
        self.catalog = catalog
        self._compiled: dict[str, PlanRevision] = {}

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        del capabilities
        domain = str(sketch.strategy_preferences.get("domain", ""))
        reasons: list[str] = []
        if domain != "rocket-launch":
            reasons.append(f"domain {domain or 'unspecified'} is not rocket launch")
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current rocket launcher supports Nauvis only")
        if self._approved_silo() is None:
            reasons.append(
                "no force-owned rocket silo exists inside the approved mission zone"
            )
        return not reasons, tuple(reasons)

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._plan(sketch, capabilities)
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote={},
            power_kw=0,
            area_tiles=0,
            throughput_headroom=1,
            risk=plan.risk,
            score=2500,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def verify(
        self,
        plan: PlanRevision,
        observation: dict[str, Any],
    ) -> dict[str, Any]:
        del plan
        return {
            "ok": int(observation.get("rockets_launched", 0)) >= 1,
            "rockets_launched": int(observation.get("rockets_launched", 0)),
        }

    def _approved_silo(self) -> dict[str, Any] | None:
        candidates = []
        for blocker in (self.snapshot.site_context or {}).get("blockers", []):
            if (
                str(blocker.get("name", "")) != "rocket-silo"
                or str(blocker.get("force", "")) != self.mission.spec.force
            ):
                continue
            position = Position.from_dict(blocker.get("position"))
            if not any(
                _position_in_zone(position, zone)
                for zone in self.mission.envelope.expansion_zones
                if str(zone.get("surface", "nauvis")) == "nauvis"
            ):
                continue
            candidates.append(
                (
                    _distance_squared(position, self._owner_position()),
                    int(blocker.get("unit_number", 0)),
                    position.y,
                    position.x,
                    blocker,
                )
            )
        return min(candidates)[-1] if candidates else None

    def _owner_position(self) -> Position:
        player = next(
            (
                value
                for value in self.snapshot.players
                if value.index == self.mission.spec.owner_player
            ),
            None,
        )
        return player.position if player is not None else Position(0, 0)

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        del capabilities
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        silo = self._approved_silo()
        if silo is None:
            raise MissionStrategyRequired(
                "no force-owned rocket silo exists inside the approved mission zone"
            )
        position = Position.from_dict(silo.get("position"))
        launch_count = max(
            1,
            int(self.stage.verification.get("minimum_launches", 1)),
        )
        actions: list[PlanAction] = []
        previous_action = ""
        for index in range(1, launch_count + 1):
            action_id = f"launch-rocket-{index:04d}"
            actions.append(
                PlanAction(
                    action_id,
                    "launch_rocket",
                    (
                        f"Launch rocket {index} of {launch_count} from the "
                        "approved silo."
                    ),
                    {
                        "entity": "rocket-silo",
                        "unit_number": int(silo.get("unit_number", 0)),
                        "position": position.to_dict(),
                        "owner_player": self.mission.spec.owner_player,
                        "block_id": "rocket-launch",
                        "role": "mission-launch",
                        "launch_index": index,
                        "launch_count": launch_count,
                    },
                    risk=RiskLevel.MEDIUM,
                    preconditions=(
                        "approved_revision",
                        "approved_mission_grant",
                        "approved_silo_identity",
                    ),
                    depends_on=((previous_action,) if previous_action else ()),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previous_action = action_id
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface="nauvis",
        )
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                f"One physical companion worker will order exactly "
                f"{launch_count} launch"
                f"{'es' if launch_count != 1 else ''} from the approved live "
                "rocket silo, waiting for each rocket to become ready."
            ),
            actions=tuple(actions),
            required_items={},
            acceptance_criteria=(
                "The approved silo accepts one launch order.",
                (
                    "The force rocket-launch statistic increases by at least "
                    f"{launch_count}."
                ),
            ),
            risk=RiskAssessment(
                RiskLevel.MEDIUM,
                (f"Consumes {launch_count} completed rockets.",),
            ),
            anchor=position,
            planner_version=self.id,
            work_packages=tuple(
                _make_work_packages(
                    actions,
                    self.catalog,
                    self._owner_position(),
                    package_count=1,
                )
            ),
            verification=VerificationSpec(
                target_item="rocket-launch",
                target_rate_per_minute=0,
                minimum_rate_per_minute=0,
                warmup_ticks=0,
                window_ticks=0,
                deadline_ticks=21600,
                domain="rocket-launch",
                contracts={
                    "silo_unit_number": int(silo.get("unit_number", 0)),
                    "silo_position": position.to_dict(),
                    "minimum_launches": launch_count,
                },
            ),
            revision_schema=6,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote={
                "materials": {},
                "power_kw": 0,
                "area_tiles": 0,
            },
        )
        self._compiled[sketch.id] = plan
        return plan
