from __future__ import annotations

import math
from typing import Any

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
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.packages import (
    make_work_packages as _make_work_packages,
)


class FishGatheringCapabilityPlanner:
    id = "nauvis-fish-gathering-v1"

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
        domain = str(sketch.strategy_preferences.get("domain", ""))
        if domain != "fish-gathering":
            return False, (f"domain {domain or 'unspecified'} is not fish gathering",)
        reasons: list[str] = []
        if sketch.surfaces != ("nauvis",):
            reasons.append("the fish-gathering compiler supports Nauvis only")
        if "gathering" not in self.mission.envelope.allowed_actions:
            reasons.append("gathering is outside the approved mission envelope")
        if "raw-fish" not in self.catalog.items:
            reasons.append("raw-fish is absent from the live item catalog")
        if self._chest_name(capabilities) is None:
            reasons.append("no currently placeable gathering chest is available")
        try:
            self._selection(capabilities)
        except MissionStrategyRequired as exc:
            reasons.append(str(exc))
        return not reasons, tuple(dict.fromkeys(reasons))

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        chest_name, _, _ = self._selection(capabilities)
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote={chest_name: 1},
            power_kw=0,
            area_tiles=9,
            throughput_headroom=1,
            risk=RiskAssessment(RiskLevel.LOW),
            score=1500,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        chest_name, gatherable, shore = self._selection(capabilities)
        chest_position = Position.from_dict(shore.get("position"))
        gatherable_position = Position.from_dict(gatherable.get("position"))
        endpoint_id = (
            f"fc-mission-input-{self.mission.spec.id}-{self.stage.id}-raw-fish-01"
        )
        block_id = f"{self.stage.id}-raw-fish-buffer"
        build_id = "build-raw-fish-buffer"
        gather_id = "gather-raw-fish-01"
        register_id = "register-raw-fish-01"
        actions = [
            PlanAction(
                build_id,
                "build",
                "Build the approved raw-fish shore buffer.",
                {
                    "entity": chest_name,
                    "item": chest_name,
                    "position": chest_position.to_dict(),
                    "direction": Direction.NORTH,
                    "owner_player": self.mission.spec.owner_player,
                    "block_id": block_id,
                },
                idempotency_key=(f"{self.mission.spec.id}:{self.stage.id}:{build_id}"),
            ),
            PlanAction(
                gather_id,
                "gather_resource",
                "Gather the approved fish into its adjacent shore buffer.",
                {
                    "position": chest_position.to_dict(),
                    "destination_entity": chest_name,
                    "destination_position": chest_position.to_dict(),
                    "gatherable_name": str(gatherable.get("name", "fish")),
                    "gatherable_unit_number": int(
                        gatherable.get("unit_number", 0) or 0
                    ),
                    "gatherable_id": str(gatherable.get("id", "")),
                    "gatherable_position": gatherable_position.to_dict(),
                    "item": "raw-fish",
                    "amount": 1,
                    "owner_player": self.mission.spec.owner_player,
                    "block_id": block_id,
                },
                depends_on=(build_id,),
                idempotency_key=(f"{self.mission.spec.id}:{self.stage.id}:{gather_id}"),
            ),
            PlanAction(
                register_id,
                "register_input",
                "Register the gathered raw-fish buffer.",
                {
                    "endpoint_id": endpoint_id,
                    "entity": chest_name,
                    "item": "raw-fish",
                    "rate_per_minute": 1.0,
                    "position": chest_position.to_dict(),
                    "owner_player": self.mission.spec.owner_player,
                    "block_id": block_id,
                    "egress_direction": int(shore["egress_direction"]),
                    "egress_inserter_position": dict(shore["egress_inserter_position"]),
                    "egress_belt_position": dict(shore["egress_belt_position"]),
                },
                depends_on=(gather_id,),
                idempotency_key=(
                    f"{self.mission.spec.id}:{self.stage.id}:{register_id}"
                ),
            ),
        ]
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        previews = (
            {
                "name": chest_name,
                "position": chest_position.to_dict(),
                "direction": Direction.NORTH,
                "role": "gathered-input-buffer:raw-fish",
                "block_id": block_id,
            },
        )
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "A physical worker gathers one approved fish into a registered "
                "shore-side material source."
            ),
            actions=tuple(actions),
            entity_previews=previews,
            required_items={chest_name: 1},
            acceptance_criteria=(
                "The approved fish identity is consumed exactly once.",
                "The gathered raw fish is present in the approved shore buffer.",
                "The buffer is registered as a normal immutable input contract.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=chest_position,
            expected_metrics={"raw-fish": 1.0},
            planner_version=self.id,
            work_packages=tuple(
                _make_work_packages(
                    actions,
                    self.catalog,
                    chest_position,
                    package_count=1,
                )
            ),
            verification=VerificationSpec(
                target_item="",
                target_rate_per_minute=0,
                minimum_rate_per_minute=0,
                warmup_ticks=0,
                window_ticks=0,
                deadline_ticks=0,
                domain="fish-gathering",
                contracts={
                    "endpoint_id": endpoint_id,
                    "entity": chest_name,
                    "position": chest_position.to_dict(),
                    "item": "raw-fish",
                    "minimum_count": 1,
                    "gatherable_name": str(gatherable.get("name", "fish")),
                    "gatherable_unit_number": int(
                        gatherable.get("unit_number", 0) or 0
                    ),
                    "gatherable_id": str(gatherable.get("id", "")),
                    "gatherable_position": gatherable_position.to_dict(),
                },
            ),
            revision_schema=6,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote={
                "materials": {chest_name: 1},
                "power_kw": 0,
                "area_tiles": 9,
                "gatherable_unit_number": int(gatherable.get("unit_number", 0) or 0),
                "gatherable_id": str(gatherable.get("id", "")),
            },
        )
        self._compiled[sketch.id] = plan
        return plan

    def verify(
        self,
        plan: PlanRevision,
        observation: dict[str, Any],
    ) -> dict[str, Any]:
        contracts = plan.verification.contracts if plan.verification else {}
        expected = str(contracts.get("endpoint_id", ""))
        registered = {
            str(value.get("id", "")) for value in observation.get("inputs", [])
        }
        return {
            "ok": expected in registered,
            "missing_endpoints": [] if expected in registered else [expected],
        }

    @staticmethod
    def _chest_name(capabilities: CapabilitySnapshot) -> str | None:
        return next(
            (
                name
                for name in ("steel-chest", "iron-chest", "wooden-chest")
                if name in capabilities.entities
            ),
            None,
        )

    def _selection(
        self,
        capabilities: CapabilitySnapshot,
    ) -> tuple[str, dict[str, Any], dict[str, Any]]:
        chest_name = self._chest_name(capabilities)
        if chest_name is None:
            raise MissionStrategyRequired(
                "fish gathering has no currently placeable chest"
            )
        gatherables = sorted(
            (
                dict(value)
                for value in (self.snapshot.site_context or {}).get(
                    "gatherables",
                    [],
                )
                if str(value.get("item", "")) == "raw-fish" and str(value.get("id", ""))
            ),
            key=lambda value: (
                Position.from_dict(value.get("position")).y,
                Position.from_dict(value.get("position")).x,
                str(value.get("id", "")),
            ),
        )
        for gatherable in gatherables:
            gatherable_position = Position.from_dict(gatherable.get("position"))
            candidates = sorted(
                (
                    dict(value)
                    for value in gatherable.get("shore_candidates", [])
                    if str(value.get("chest_name", "")) == chest_name
                    and self._candidate_distance(
                        value,
                        gatherable_position,
                    )
                    <= 10.0
                ),
                key=lambda value: (
                    Position.from_dict(value.get("position")).y,
                    Position.from_dict(value.get("position")).x,
                    int(value.get("egress_direction", 0)),
                ),
            )
            if candidates:
                return chest_name, gatherable, candidates[0]
        raise MissionStrategyRequired(
            "bounded survey has no raw fish with a reachable shore buffer "
            "and extraction corridor"
        )

    @staticmethod
    def _candidate_distance(
        candidate: dict[str, Any],
        gatherable: Position,
    ) -> float:
        declared = candidate.get("gather_distance")
        if declared is not None:
            return float(declared)
        position = Position.from_dict(candidate.get("position"))
        return math.hypot(position.x - gatherable.x, position.y - gatherable.y)
