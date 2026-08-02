from __future__ import annotations

from typing import Any, Protocol

from factorio_companion.contracts.models.mission import (
    MissionStage,
    MissionState,
)
from factorio_companion.contracts.models.technology import (
    CapabilitySnapshot,
    ResearchPlan,
    TechnologySpec,
)
from factorio_companion.contracts.models.topology import (
    PlanSketch,
)

from .contracts.errors import MissionStrategyRequired
from .generic_production import GenericProductionCompiler
from .mission_planner import TechnologyGraph
from .rail.planner import RailOutpostCapabilityPlanner


class MissionStrategist(Protocol):
    def plan_sketch(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> PlanSketch: ...

    def research_plan(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> ResearchPlan: ...


class RuleBasedMissionStrategist:
    """Deterministic strategy fixture and offline mission fallback."""

    def plan_sketch(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> PlanSketch:
        del technologies
        domain = str(stage.verification.get("domain", stage.kind))
        target_item = str(stage.verification.get("target_item", ""))
        target_rate = float(stage.verification.get("target_rate_per_minute", 0))
        block: dict[str, Any] = {"id": f"{stage.id}-target"}
        if target_item:
            block["recipe"] = target_item
        sketch_schema = (
            2
            if domain
            in {
                GenericProductionCompiler.id,
                "rail-deliveries",
            }
            else 1
        )
        if sketch_schema == 2:
            block.update(
                {
                    "capability": (
                        RailOutpostCapabilityPlanner.id
                        if domain == "rail-deliveries"
                        else GenericProductionCompiler.id
                    ),
                    "objective": stage.objective,
                    "target_item": target_item,
                    "target_rate_per_minute": target_rate,
                    "zone_id": str(mission.envelope.expansion_zones[0].get("id", "")),
                }
            )
        blocks = (block,)
        acceptance_metrics = (
            {target_item: target_rate} if target_item and target_rate > 0 else {}
        )
        if domain == "rail-deliveries":
            output_rates = {
                str(item): float(rate)
                for item, rate in (stage.verification.get("output_rates") or {}).items()
            }
            blocks = tuple(
                {
                    "id": f"{stage.id}-{item}-service",
                    "capability": RailOutpostCapabilityPlanner.id,
                    "objective": (f"Mine and deliver dedicated {item} cargo."),
                    "target_item": item,
                    "target_rate_per_minute": rate,
                    "zone_id": str(mission.envelope.expansion_zones[0].get("id", "")),
                    "inputs": [],
                    "outputs": [
                        {
                            "material_kind": "item",
                            "material_name": item,
                            "rate_per_minute": rate,
                        }
                    ],
                    "strategy_preferences": {
                        "logistics_mode": "dedicated-rail",
                        "buffer_kind": "managed-chest",
                        "prefer_underground": False,
                    },
                }
                for item, rate in sorted(output_rates.items())
            )
            acceptance_metrics = {
                item: rate * 0.8 for item, rate in output_rates.items()
            }
        return PlanSketch(
            id=f"{mission.spec.id}-{stage.id}-sketch-{capabilities.fingerprint}",
            mission_id=mission.spec.id,
            stage_id=stage.id,
            objective=stage.objective,
            surfaces=tuple(
                surface
                for surface in mission.envelope.approved_surfaces
                if surface in capabilities.surfaces
            ),
            zones=tuple(
                {"id": str(zone.get("id", ""))}
                for zone in mission.envelope.expansion_zones
            ),
            blocks=blocks,
            logistics_modes=tuple(
                str(value)
                for value in stage.verification.get(
                    "logistics_modes",
                    (
                        [
                            "dedicated-rail",
                            "belt",
                            "inserter",
                            "managed-chest",
                        ]
                        if domain == "rail-deliveries"
                        else ["belt", "inserter", "chest-buffer"]
                    ),
                )
            ),
            strategy_preferences={
                "domain": domain,
                "target_item": target_item,
                "target_rate_per_minute": target_rate,
                "science_items": tuple(
                    str(value)
                    for value in stage.verification.get(
                        "science_items",
                        (),
                    )
                ),
                "preserve_existing": True,
            },
            acceptance_metrics=acceptance_metrics,
            capability_fingerprint=capabilities.fingerprint,
            sketch_schema=sketch_schema,
        )

    def research_plan(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> ResearchPlan:
        if not stage.required_capabilities:
            raise MissionStrategyRequired(
                f"research stage {stage.id} has no strategic technology objective"
            )
        graph = TechnologyGraph(technologies)
        return graph.make_research_plan(
            mission.spec.id,
            stage.required_capabilities,
            capabilities.fingerprint,
            allow_military=mission.envelope.allow_military,
        )

