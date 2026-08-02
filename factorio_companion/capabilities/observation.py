from __future__ import annotations

from typing import Any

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
    PlanRevision,
    VerificationSpec,
)
from factorio_companion.models import Position, WorldSnapshot


class ObservationCapabilityPlanner:
    id = "mission-observation-v1"

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
    ):
        self.mission = mission
        self.stage = stage
        self.snapshot = snapshot

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        del capabilities
        domain = str(sketch.strategy_preferences.get("domain", ""))
        context = self.snapshot.site_context or {}
        if domain == "resource-discovery":
            required = tuple(
                str(value)
                for value in self.stage.verification.get(
                    "required_resources",
                    ["iron-ore", "copper-ore", "coal", "stone", "crude-oil"],
                )
            )
            discovered = {
                str(value.get("name", ""))
                for value in context.get("resource_patches", [])
            }
            missing = sorted(set(required) - discovered)
            reasons = [f"bounded survey has not found {name}" for name in missing]
            if self.stage.verification.get("require_water", True) and not context.get(
                "water_samples"
            ):
                reasons.append("bounded survey has not found water")
            return not reasons, tuple(reasons)
        if domain == "power":
            poles = context.get("power_poles", [])
            producers = context.get("power_producers", [])
            reasons = []
            if not poles:
                reasons.append(
                    "no existing electric pole anchors are in the mission zone"
                )
            if not producers:
                reasons.append("no existing electrical producer is in the mission zone")
            return not reasons, tuple(reasons)
        if domain == "supply-stock":
            target_item = str(sketch.strategy_preferences.get("target_item", ""))
            minimum_count = max(
                1,
                int(sketch.strategy_preferences.get("minimum_count", 1)),
            )
            stocked = self._supply_count(
                target_item,
                sketch.surfaces[0],
            )
            if stocked < minimum_count:
                return False, (
                    f"registered supply has {stocked} {target_item} but "
                    f"requires {minimum_count}",
                )
            return True, ()
        return False, (f"domain {domain or 'unspecified'} is not observational",)

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        del capabilities
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            risk=RiskAssessment(RiskLevel.LOW),
            score=2000,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        del capabilities
        domain = str(sketch.strategy_preferences.get("domain", ""))
        owner = next(
            (
                value
                for value in self.snapshot.players
                if value.index == self.mission.spec.owner_player
            ),
            None,
        )
        anchor = owner.position if owner else Position(0, 0)
        contracts: dict[str, Any]
        if domain == "resource-discovery":
            contracts = {
                "required_resources": list(
                    self.stage.verification.get(
                        "required_resources",
                        ["iron-ore", "copper-ore", "coal", "stone", "crude-oil"],
                    )
                ),
                "require_water": bool(
                    self.stage.verification.get("require_water", True)
                ),
                "radius": int((self.snapshot.site_context or {}).get("radius", 256)),
            }
        elif domain == "supply-stock":
            contracts = {
                "item": str(sketch.strategy_preferences.get("target_item", "")),
                "minimum_count": max(
                    1,
                    int(
                        sketch.strategy_preferences.get(
                            "minimum_count",
                            1,
                        )
                    ),
                ),
            }
        else:
            contracts = {
                "require_power_anchor": True,
                "require_power_producer": True,
                "radius": int((self.snapshot.site_context or {}).get("radius", 256)),
            }
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        return PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=f"Deterministic bounded {domain} acceptance check.",
            actions=(),
            acceptance_criteria=(
                f"The live {domain} contract is satisfied inside the approved zone.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            planner_version=self.id,
            verification=VerificationSpec(
                target_item="",
                target_rate_per_minute=0,
                minimum_rate_per_minute=0,
                warmup_ticks=0,
                window_ticks=0,
                deadline_ticks=0,
                domain=domain,
                contracts=contracts,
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

    def _supply_count(self, item: str, surface: str) -> int:
        if not item:
            return 0
        supplies = self.snapshot.supply_chests.get(
            self.mission.spec.force,
            [],
        )
        return sum(
            int((chest.get("inventory") or {}).get(item, 0))
            for chest in supplies
            if str(chest.get("surface", "")) == surface
        )

    def verify(
        self,
        plan: PlanRevision,
        observation: dict[str, Any],
    ) -> dict[str, Any]:
        del plan
        return {"ok": bool(observation.get("contract_satisfied", False))}
