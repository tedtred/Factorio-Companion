from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, Protocol

from .blueprint_ir import BlueprintIRError, PlanBlueprintCompiler
from .capabilities.advanced_oil import AdvancedOilComponentsCapabilityPlanner
from .capabilities.fish import FishGatheringCapabilityPlanner
from .capabilities.fluid_chemistry import FluidChemistryCapabilityPlanner
from .capabilities.generic_production_capability import (
    GenericProductionCapabilityPlanner,
)
from .capabilities.mining import MiningCapabilityPlanner
from .capabilities.observation import ObservationCapabilityPlanner
from .capabilities.research import ResearchTriggerCapabilityPlanner
from .capabilities.rocket_construction import RocketConstructionCapabilityPlanner
from .capabilities.rocket_launch import RocketLaunchCapabilityPlanner
from .capabilities.rocket_propellant import RocketPropellantCapabilityPlanner
from .capabilities.science_labs import ScienceLabCapabilityPlanner
from .capabilities.site_support import (
    bind_explicit_power_connections as _bind_explicit_power_connections,
)
from .capabilities.site_support import (
    planned_natural_clearances as _planned_natural_clearances,
)
from .capabilities.smelting import SmeltingCapabilityPlanner
from .capabilities.solid_assembly import SolidAssemblyCapabilityPlanner
from .capabilities.sulfuric_electronics import SulfuricElectronicsCapabilityPlanner
from .capabilities.uranium import UraniumProcessingCapabilityPlanner
from .capabilities.water_assembly import WaterFedAssemblyCapabilityPlanner
from .contracts.errors import (
    MissionEngineError,
    MissionStrategyRequired,
    TopologyValidationError,
)
from .copilot_models import (
    ArchitectureQuote,
    CapabilitySnapshot,
    CatalogProfile,
    FactoryArchitecture,
    FluidEndpoint,
    InputEndpoint,
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
    MissionStatus,
    ModuleTemplate,
    Observation,
    PlanRevision,
    PlanSketch,
    ResearchPlan,
    RiskLevel,
    StrategyCandidate,
    TechnologySpec,
    TopologyBlock,
    TopologyFlow,
    ValidationIssue,
)
from .factory_architecture import (
    ArchitecturePlanningError,
    FactoryArchitecturePlanner,
    default_module_templates,
)
from .generic_production import (
    GenericProductionCompiler,
)
from .legacy_catalog import LegacyCatalog, LegacyCatalogError
from .mission_planner import (
    PlannerRegistry,
    ResearchPlanError,
    TechnologyGraph,
)
from .mission_planner import (
    select_strategy_candidate as _select_strategy_candidate,
)
from .models import BridgeEvent, Position, WorldSnapshot
from .planning.catalog import PrototypeCatalog
from .planning.kernel import ProceduralPlanner
from .planning.types import MissingInputError
from .rail_network import RailNetworkPlanner, RailServiceRequest
from .rail_planner import RailOutpostCapabilityPlanner
from .reasoners import ReasonerDecision
from .state_store import CompanionStateStore

MISSION_EVENT_TYPES = {
    "mission_approved",
    "mission_architecture_requested",
    "mission_catalog_batch_complete",
    "mission_capabilities_changed",
    "mission_research_queued",
    "mission_stage_blocked",
    "mission_stage_complete",
    "research_started",
    "research_finished",
    "research_cancelled",
    "research_reversed",
    "research_moved",
    "rocket_launch_ordered",
    "rocket_launched",
    "rail_delivery",
    "task_completed",
}

RAIL_OUTPOST_TECHNOLOGIES = (
    "railway",
    "automated-rail-transportation",
    "fast-inserter",
)

# One fast inserter moving between a belt and chest is materially slower than
# its idealized rotation-only rate. Generated one-inserter contracts use this
# measured-safe ceiling; user-declared endpoints retain their explicit rates.
FAST_INSERTER_CHEST_RATE = 75.0
BULK_INSERTER_CHEST_RATE = 120.0
# Mining source merges do not deliberately balance both belt lanes. Size each
# collector for the one lane the deterministic direct-output routes guarantee.
TRANSPORT_BELT_SINGLE_LANE_RATE = 450.0
MINING_ENDPOINT_EGRESS_RUNWAY = 16
SMELTING_INPUT_APPROACH_RUNWAY = 12
SMELTING_OUTPUT_EGRESS_RUNWAY = 6
SMELTING_STEADY_STATE_BUFFER_TICKS = 7200














class MissionBridge(Protocol):
    def capabilities(self, force: str = "player") -> CapabilitySnapshot: ...

    def technologies(
        self,
        force: str = "player",
        page_size: int = 100,
    ) -> list[TechnologySpec]: ...

    def missions(
        self,
        *,
        player_index: int | None = None,
        force: str = "",
        status: str = "",
    ) -> list[MissionState]: ...

    def stage_mission(
        self,
        mission: MissionState,
        research_plans: tuple[ResearchPlan, ...] | list[ResearchPlan] = (),
        *,
        catalog_profile: CatalogProfile | None = None,
        module_templates: tuple[ModuleTemplate, ...] | list[ModuleTemplate] = (),
    ) -> dict[str, Any]: ...

    def mission_step(self, mission_id: str) -> dict[str, Any]: ...

    def queue_research(
        self,
        mission_id: str,
        stage_id: str,
        plan: ResearchPlan,
        capability_fingerprint: str,
    ) -> dict[str, Any]: ...

    def snapshot(self) -> WorldSnapshot: ...

    def prototype_catalog(self, force: str = "player") -> dict[str, Any]: ...

    def validate_plan(self, plan: PlanRevision) -> dict[str, Any]: ...

    def stage_plan(self, plan: PlanRevision) -> dict[str, Any]: ...

    def say(
        self,
        message: str,
        player_index: int | None = None,
        idempotency_key: str = "",
    ) -> dict[str, Any]: ...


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


ROCKET_MATERIAL_BUDGET = {
    "assembling-machine-1": 100,
    "assembling-machine-2": 200,
    "assembling-machine-3": 100,
    "boiler": 40,
    "burner-mining-drill": 100,
    "chemical-plant": 100,
    "electric-mining-drill": 400,
    "fast-inserter": 1000,
    "iron-chest": 500,
    "inserter": 1500,
    "lab": 100,
    "long-handed-inserter": 500,
    "medium-electric-pole": 5000,
    "offshore-pump": 20,
    "oil-refinery": 40,
    "pipe": 2000,
    "pipe-to-ground": 500,
    "pumpjack": 100,
    "rocket-silo": 2,
    "small-electric-pole": 1000,
    "splitter": 500,
    "steam-engine": 100,
    "steel-chest": 500,
    "stone-furnace": 400,
    "storage-tank": 100,
    "transport-belt": 12000,
    "underground-belt": 1000,
    "wooden-chest": 500,
}


@dataclass(frozen=True)
class MissionBlueprintCompiler:
    zone_width: int = 512
    zone_height: int = 512

    def compile(
        self,
        decision: ReasonerDecision,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        capabilities: CapabilitySnapshot,
        technologies: Iterable[TechnologySpec],
        catalog: dict[str, Any],
    ) -> MissionState:
        player = snapshot.player_for_event(event)
        if player is None:
            raise MissionEngineError(
                "a connected player is required to stage a mission"
            )
        mission_id = f"fc-mission-{event.id}"
        surface = decision.mission_surface or player.surface
        if surface not in capabilities.surfaces:
            raise MissionEngineError(
                f"surface {surface} is not currently available to force {player.force}"
            )
        objective = (
            decision.mission_objective
            or str(event.payload.get("text", ""))
            or decision.title
        )
        if decision.mission_kind == "legacy_catalog_campaign":
            return self._compile_legacy_campaign(
                decision,
                event,
                snapshot,
                capabilities,
                tuple(technologies),
                catalog,
                player.index,
                player.force,
                surface,
                objective,
                player.position,
            )
        completion_metrics = {}
        if decision.completion_target and decision.completion_amount > 0:
            completion_metrics[decision.completion_target] = decision.completion_amount
        spec = MissionSpec(
            id=mission_id,
            objective=objective,
            title=decision.title or "Factory mission",
            owner_player=player.index,
            force=player.force,
            created_event_id=event.id,
            preferred_surfaces=(surface,),
            constraints={
                "preserve_existing": True,
                "allowed_technologies": self._strategic_technology_targets(
                    decision,
                    technologies,
                ),
                "mission_kind": decision.mission_kind,
            },
            completion_metrics=completion_metrics,
        )
        zone = (
            self._rail_expansion_zone(surface, player.position)
            if decision.mission_kind == "rail_outpost"
            else self._expansion_zone(surface, player.position)
        )
        material_budget = self._material_budget(decision, catalog)
        allowed_actions = ["construction", "configuration"]
        if decision.allow_research:
            allowed_actions.append("research")
        envelope = MissionEnvelope(
            mission_id=mission_id,
            owner_player=player.index,
            force=player.force,
            approved_surfaces=(surface,),
            expansion_zones=(zone,),
            allowed_actions=tuple(allowed_actions),
            max_risk=RiskLevel.MEDIUM,
            material_budget=material_budget,
            power_budget_kw=150_000
            if decision.mission_kind == "rocket_launch"
            else 25_000,
            area_budget_tiles=float(
                self.zone_width
                * self.zone_height
                * (16 if decision.mission_kind == "rocket_launch" else 1)
            ),
            tolerance=0.15,
            allow_deconstruction=False,
            allow_military=False,
            allow_cross_surface=False,
        )
        stages = self._stages(decision, mission_id, technologies)
        return MissionState(
            spec=spec,
            envelope=envelope,
            stages=stages,
            status=MissionStatus.DRAFTED,
            capability_fingerprint=capabilities.fingerprint,
        )

    def compile_linked_military(
        self,
        civilian: MissionState,
        capabilities: CapabilitySnapshot,
        technologies: Iterable[TechnologySpec],
        catalog: dict[str, Any],
    ) -> MissionState:
        """Create the separately approvable military half of a catalog campaign."""
        if not civilian.spec.linked_military_mission_id:
            raise MissionEngineError(
                "civilian catalog campaign has no linked military mission"
            )
        technology_specs = tuple(technologies)
        legacy = LegacyCatalog.load().bind_runtime(catalog, technology_specs)
        all_targets = legacy.targets(include_military=True)
        military_targets = tuple(
            target for target in all_targets if target.permission_class == "military"
        )
        military_ledger = replace(
            legacy.initialize_ledger(
                civilian.spec.linked_military_mission_id,
                include_military=True,
            ),
            targets=military_targets,
        )
        research_order = legacy.finite_research_plan(
            technology_specs,
            include_military=True,
        )
        military_names = {
            technology.name for technology in technology_specs if technology.military
        }
        military_research = tuple(
            name
            for name in research_order
            if name in military_names
            or any(
                entry.military and name in entry.technologies
                for entry in legacy.entries.values()
            )
        )
        mission_id = civilian.spec.linked_military_mission_id
        spec = MissionSpec(
            id=mission_id,
            objective=(
                "Research and manufacture the military portion of the "
                "Factorio 1.0 compatibility catalog without deploying weapons."
            ),
            title="Base 1.0 military catalog",
            owner_player=civilian.spec.owner_player,
            force=civilian.spec.force,
            created_event_id=civilian.spec.created_event_id,
            preferred_surfaces=civilian.spec.preferred_surfaces,
            constraints={
                "preserve_existing": True,
                "mission_kind": "legacy_catalog_military",
                "parent_mission_id": civilian.spec.id,
                "manufacture_only": True,
                "allowed_technologies": list(military_research),
            },
            completion_metrics={
                "catalog_targets": float(len(military_targets)),
                "military_science_rate": 60.0,
            },
            catalog_profile=legacy.profile.id,
            catalog_profile_hash=legacy.profile.manifest_hash,
            architecture=civilian.spec.architecture,
            completion_policy="all-military-targets-stocked",
        )
        envelope = MissionEnvelope(
            mission_id=mission_id,
            owner_player=spec.owner_player,
            force=spec.force,
            approved_surfaces=civilian.envelope.approved_surfaces,
            expansion_zones=civilian.envelope.expansion_zones,
            allowed_actions=(
                "construction",
                "configuration",
                "research",
                "military",
            ),
            max_risk=RiskLevel.MEDIUM,
            material_budget=dict(civilian.envelope.material_budget),
            power_budget_kw=150_000,
            area_budget_tiles=civilian.envelope.area_budget_tiles,
            tolerance=0.15,
            allow_deconstruction=False,
            allow_military=True,
            allow_cross_surface=False,
            envelope_schema=2,
            catalog_profile_hash=legacy.profile.manifest_hash,
            architecture=civilian.spec.architecture,
            module_template_versions=dict(civilian.envelope.module_template_versions),
            rail_standard=civilian.envelope.rail_standard,
            research_closure_hash=legacy.research_hash(military_research),
            stock_targets_hash=legacy.targets_hash(military_targets),
        )
        stages = self._legacy_military_stages(
            mission_id,
            technology_specs,
            military_research,
        )
        return MissionState(
            spec=spec,
            envelope=envelope,
            stages=stages,
            status=MissionStatus.DRAFTED,
            capability_fingerprint=capabilities.fingerprint,
            catalog_ledger=military_ledger,
            architecture_quotes=civilian.architecture_quotes,
        )

    def _compile_legacy_campaign(
        self,
        decision: ReasonerDecision,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
        catalog: dict[str, Any],
        owner_player: int,
        force: str,
        surface: str,
        objective: str,
        origin: Position,
    ) -> MissionState:
        del snapshot
        try:
            source_catalog = LegacyCatalog.load()
            legacy = source_catalog.bind_runtime(catalog, technologies)
        except LegacyCatalogError as exc:
            raise MissionEngineError(str(exc)) from exc
        mission_id = f"fc-mission-{event.id}"
        military_mission_id = f"{mission_id}-military"
        zone = self._legacy_expansion_zone(surface, origin)
        topology_blocks, topology_flows = self._legacy_topology(zone["id"])
        architecture_planner = FactoryArchitecturePlanner()
        requested = decision.mission_architecture or FactoryArchitecture.AUTO.value
        material_budget = self._legacy_material_budget(catalog)
        try:
            architecture = architecture_planner.select(
                requested,
                topology_blocks,
                topology_flows,
                zone,
                material_quote=material_budget,
                power_kw=500_000,
            )
        except (ArchitecturePlanningError, ValueError) as exc:
            raise MissionEngineError(str(exc)) from exc
        ledger = legacy.initialize_ledger(
            mission_id,
            include_military=False,
        )
        research_order = legacy.finite_research_plan(
            technologies,
            include_military=False,
        )
        legacy_science_bill = legacy.legacy_science_bill(
            technologies,
            include_military=False,
        )
        launches_for_research = legacy.required_legacy_launches(
            technologies,
            include_military=False,
        )
        spec = MissionSpec(
            id=mission_id,
            objective=objective,
            title=decision.title or "Base 1.0 autonomous factory campaign",
            owner_player=owner_player,
            force=force,
            created_event_id=event.id,
            preferred_surfaces=(surface,),
            constraints={
                "preserve_existing": True,
                "mission_kind": "legacy_catalog_campaign",
                "requested_architecture": requested,
                "legacy_source_manifest_hash": (source_catalog.profile.manifest_hash),
                "allowed_technologies": list(research_order),
                "space_science_launches": launches_for_research,
                "legacy_science_bill": legacy_science_bill,
                "military_requires_linked_grant": True,
                "planning_center": origin.to_dict(),
            },
            completion_metrics={
                "catalog_targets": float(len(ledger.targets)),
                "finite_technologies": float(len(research_order)),
                "science_rate": 60.0,
                "final_rocket_launch": 1.0,
            },
            catalog_profile=legacy.profile.id,
            catalog_profile_hash=legacy.profile.manifest_hash,
            architecture=architecture.selected,
            completion_policy=("all-finite-research-catalog-stock-and-final-launch"),
            linked_military_mission_id=military_mission_id,
        )
        envelope = MissionEnvelope(
            mission_id=mission_id,
            owner_player=owner_player,
            force=force,
            approved_surfaces=(surface,),
            expansion_zones=(zone,),
            allowed_actions=(
                "construction",
                "configuration",
                "gathering",
                "research",
            ),
            max_risk=RiskLevel.MEDIUM,
            material_budget=material_budget,
            power_budget_kw=500_000,
            area_budget_tiles=self._zone_area(zone),
            tolerance=0.15,
            allow_deconstruction=False,
            allow_military=False,
            allow_cross_surface=False,
            envelope_schema=2,
            catalog_profile_hash=legacy.profile.manifest_hash,
            architecture=architecture.selected,
            module_template_versions=architecture_planner.template_versions,
            rail_standard="rhd-two-track-1-4-item-1-2-fluid-v1",
            research_closure_hash=legacy.research_hash(research_order),
            stock_targets_hash=legacy.targets_hash(ledger.targets),
        )
        return MissionState(
            spec=spec,
            envelope=envelope,
            stages=self._legacy_campaign_stages(
                mission_id,
                military_mission_id,
                technologies,
                research_order,
                launches_for_research,
                legacy.profile.manifest_hash,
                catalog,
            ),
            status=MissionStatus.DRAFTED,
            capability_fingerprint=capabilities.fingerprint,
            catalog_ledger=ledger,
            architecture_quotes=architecture.quotes,
        )

    @staticmethod
    def _legacy_expansion_zone(
        surface: str,
        origin: Position,
    ) -> dict[str, Any]:
        return {
            "id": "legacy-campaign-expansion",
            "surface": surface,
            "left_top_x": round(origin.x - 1024),
            "left_top_y": round(origin.y - 2048),
            "right_bottom_x": round(origin.x + 1024),
            "right_bottom_y": round(origin.y + 1024),
        }

    @staticmethod
    def _zone_area(zone: dict[str, Any]) -> float:
        return float(
            (float(zone["right_bottom_x"]) - float(zone["left_top_x"]))
            * (float(zone["right_bottom_y"]) - float(zone["left_top_y"]))
        )

    @staticmethod
    def _legacy_material_budget(catalog: dict[str, Any]) -> dict[str, int]:
        available = {
            str(item.get("name", ""))
            for item in catalog.get("items", [])
            if item.get("name")
        }
        budget = {
            **ROCKET_MATERIAL_BUDGET,
            "electric-mining-drill": 2000,
            "fast-inserter": 20000,
            "inserter": 20000,
            "long-handed-inserter": 10000,
            "medium-electric-pole": 20000,
            "steel-chest": 10000,
            "rail": 20000,
            "rail-signal": 1200,
            "rail-chain-signal": 600,
            "train-stop": 64,
            "locomotive": 64,
            "cargo-wagon": 128,
            "coal": 5000,
            "fluid-wagon": 64,
            "pump": 256,
            "storage-tank": 256,
            "electric-furnace": 512,
            "centrifuge": 128,
            "assembling-machine-3": 512,
            "oil-refinery": 128,
            "chemical-plant": 512,
            "substation": 1024,
            "big-electric-pole": 2048,
            "transport-belt": 50000,
            "underground-belt": 8000,
            "splitter": 4000,
            "pipe": 12000,
            "pipe-to-ground": 4000,
        }
        return {
            item: int(count)
            for item, count in sorted(budget.items())
            if not available or item in available
        }

    @staticmethod
    def _legacy_science_demands(
        catalog: dict[str, Any],
        *,
        science_rate_per_minute: float = 60.0,
        intermediate_headroom: float = 0.25,
    ) -> dict[str, float]:
        science_items = (
            "automation-science-pack",
            "logistic-science-pack",
            "chemical-science-pack",
            "production-science-pack",
            "utility-science-pack",
        )
        recipes = {
            recipe.name: recipe
            for recipe in PrototypeCatalog.from_dict(catalog).recipes.values()
        }
        baseline: Counter[str] = Counter()

        def expand(
            item: str,
            rate: float,
            stack: tuple[str, ...],
        ) -> None:
            baseline[item] += rate
            recipe = recipes.get(item)
            if recipe is None or not recipe.ingredients:
                return
            if item in stack:
                cycle = " -> ".join((*stack, item))
                raise MissionEngineError(
                    f"legacy science recipe cycle detected: {cycle}"
                )
            products = [
                product
                for product in recipe.products
                if product.name == item and product.probability > 0
            ]
            if not products or any(
                product.name != item for product in recipe.products
            ):
                return
            output_per_craft = sum(
                product.amount * product.probability
                for product in products
            )
            if output_per_craft <= 0:
                return
            crafts_per_minute = rate / output_per_craft
            for ingredient in recipe.ingredients:
                expand(
                    ingredient.name,
                    crafts_per_minute * ingredient.amount,
                    (*stack, item),
                )

        for science_item in science_items:
            expand(
                science_item,
                science_rate_per_minute,
                (),
            )
        multiplier = 1.0 + intermediate_headroom
        return {
            item: round(
                rate if item in science_items else rate * multiplier,
                6,
            )
            for item, rate in sorted(baseline.items())
        }

    @staticmethod
    def _legacy_topology(
        zone_id: str,
    ) -> tuple[tuple[TopologyBlock, ...], tuple[TopologyFlow, ...]]:
        block_specs = (
            ("survey", "resource-discovery", "Survey resources"),
            ("power", "power", "Generate campaign power"),
            ("iron-mine", "mining", "Mine iron"),
            ("copper-mine", "mining", "Mine copper"),
            ("coal-mine", "mining", "Mine coal"),
            ("stone-mine", "mining", "Mine stone"),
            ("uranium-mine", "mining", "Mine uranium"),
            ("ore-railhead", "railhead", "Receive remote ores"),
            ("oil-railhead", "railhead", "Receive remote crude oil"),
            ("iron-smelting", "smelting", "Smelt iron"),
            ("copper-smelting", "smelting", "Smelt copper"),
            ("steel-smelting", "smelting", "Smelt steel"),
            ("stone-smelting", "smelting", "Smelt brick"),
            ("oil-processing", "fluid-production", "Balance oil products"),
            ("chemistry", "fluid-production", "Produce chemical intermediates"),
            ("solids", "generic-production", "Produce solid intermediates"),
            ("automation-science", "science", "Produce automation science"),
            ("logistic-science", "science", "Produce logistic science"),
            ("military-science", "science", "Produce military science"),
            ("chemical-science", "science", "Produce chemical science"),
            ("production-science", "science", "Produce production science"),
            ("utility-science", "science", "Produce utility science"),
            ("labs", "science-labs", "Consume all pre-space science"),
            ("batch-mall", "batch-mall", "Stock the legacy catalog"),
            ("replenishment", "supply-replenishment", "Restock workers"),
            ("rocket", "rocket-construction", "Build and launch rockets"),
        )
        blocks = tuple(
            TopologyBlock(
                id=block_id,
                capability=capability,
                objective=objective,
                zone_id=zone_id,
            )
            for block_id, capability, objective in block_specs
        )
        flow_specs = (
            ("iron-ore", "iron-mine", "iron-smelting", "item", 3600),
            ("copper-ore", "copper-mine", "copper-smelting", "item", 2400),
            ("coal", "coal-mine", "oil-processing", "item", 1200),
            ("stone", "stone-mine", "stone-smelting", "item", 900),
            ("uranium-ore", "uranium-mine", "batch-mall", "item", 300),
            ("iron-plate", "iron-smelting", "solids", "item", 3000),
            ("copper-plate", "copper-smelting", "solids", "item", 1800),
            ("steel-plate", "steel-smelting", "solids", "item", 900),
            ("stone-brick", "stone-smelting", "solids", "item", 600),
            ("electronic-circuit", "solids", "logistic-science", "item", 900),
            ("advanced-circuit", "solids", "chemical-science", "item", 600),
            ("processing-unit", "solids", "utility-science", "item", 300),
            ("low-density-structure", "solids", "rocket", "item", 300),
            ("crude-oil", "oil-railhead", "oil-processing", "fluid", 12000),
            ("water", "survey", "oil-processing", "fluid", 12000),
            ("lubricant", "oil-processing", "chemistry", "fluid", 3000),
        )
        flows = tuple(
            TopologyFlow(
                id=f"campaign-flow-{index:03d}-{material}",
                material_kind=kind,
                material_name=material,
                source_id=source,
                target_id=target,
                rate_per_minute=float(rate),
                logistics_modes=(
                    ("rail", "pipe")
                    if kind == "fluid" and source.endswith("railhead")
                    else ("pipe", "underground-pipe")
                    if kind == "fluid"
                    else ("rail", "belt")
                    if source.endswith("mine")
                    else ("belt", "underground-belt")
                ),
            )
            for index, (material, source, target, kind, rate) in enumerate(
                flow_specs,
                start=1,
            )
        )
        return blocks, flows

    def _legacy_campaign_stages(
        self,
        mission_id: str,
        military_mission_id: str,
        technologies: tuple[TechnologySpec, ...],
        research_order: tuple[str, ...],
        launches_for_research: int,
        profile_hash: str,
        catalog: dict[str, Any],
    ) -> tuple[MissionStage, ...]:
        stages: list[MissionStage] = []
        rail_inserted = False
        science_demands = self._legacy_science_demands(catalog)
        local_mining_targets = {
            "iron-ore": min(
                science_demands.get("iron-ore", 3300.0),
                3300.0,
            ),
            "copper-ore": min(
                science_demands.get("copper-ore", 2100.0),
                2100.0,
            ),
            "coal": science_demands.get("coal", 650.0),
            "stone": science_demands.get("stone", 875.0),
        }
        target_rate_stages = {
            "stage-036-transport-belt-supply": "transport-belt",
            "stage-037-inserter-supply": "inserter",
            "stage-077-electronic-circuit": "electronic-circuit",
            "stage-085-engine-unit": "engine-unit",
            "stage-087-advanced-circuit": "advanced-circuit",
            "stage-096-rail": "rail",
            "stage-097-electric-furnace": "electric-furnace",
            "stage-098-productivity-module": "productivity-module",
            "stage-113-low-density-structure": "low-density-structure",
            "stage-114-flying-robot-frame": "flying-robot-frame",
        }
        output_rate_stages = {
            "stage-052-capacity-mining": (
                "coal",
                "stone",
            ),
            "stage-075-chemical-smelting": (
                "steel-plate",
                "stone-brick",
            ),
            "stage-076-campaign-plate-capacity": (
                "iron-plate",
                "copper-plate",
            ),
            "stage-086-chemical-precursors": (
                "plastic-bar",
                "sulfur",
            ),
            "stage-111-sulfuric-electronics": (
                "processing-unit",
                "battery",
            ),
            "stage-112-advanced-oil-components": (
                "electric-engine-unit",
            ),
        }
        for stage in self._rocket_stages(mission_id, technologies):
            verification = dict(stage.verification)
            target_item = str(verification.get("target_item", ""))
            if stage.id == "stage-052-capacity-mining":
                verification["output_rates"] = dict(local_mining_targets)
                stage = replace(
                    stage,
                    objective=(
                        "Use the certified local patches for compact base-load "
                        "extraction before remote rail supply comes online."
                    ),
                    verification=verification,
                )
            if target_item in {
                "automation-science-pack",
                "logistic-science-pack",
                "chemical-science-pack",
                "production-science-pack",
                "utility-science-pack",
            }:
                verification["target_rate_per_minute"] = 60.0
                if "output_rates" in verification:
                    verification["output_rates"] = {target_item: 60.0}
                stage = replace(
                    stage,
                    objective=(f"Produce and sustain 60 {target_item} per minute."),
                    verification=verification,
                )
            demand_item = target_rate_stages.get(stage.id)
            if demand_item and demand_item in science_demands:
                demand_rate = science_demands[demand_item]
                verification["target_rate_per_minute"] = demand_rate
                stage = replace(
                    stage,
                    objective=(
                        f"Produce {demand_rate:g} {demand_item} per minute "
                        "for the sustained science campaign."
                    ),
                    verification=verification,
                )
            demand_outputs = output_rate_stages.get(stage.id, ())
            if demand_outputs:
                current_outputs = dict(verification.get("output_rates") or {})
                changed = False
                for item in demand_outputs:
                    if item in science_demands:
                        current_outputs[item] = science_demands[item]
                        changed = True
                if changed:
                    verification["output_rates"] = current_outputs
                    stage = replace(
                        stage,
                        objective=(
                            "Build the catalog-derived intermediate capacity "
                            "required to sustain every pre-space science at "
                            "60 per minute."
                        ),
                        verification=verification,
                    )
            if str(verification.get("domain", "")) == "rocket-launch":
                verification["minimum_launches"] = launches_for_research
                stage = replace(
                    stage,
                    objective=(
                        f"Complete {launches_for_research} launch"
                        f"{'es' if launches_for_research != 1 else ''} "
                        "to reserve the exact space-science research bill."
                    ),
                    verification=verification,
                )
            stages.append(stage)
            science_items = tuple(stage.verification.get("science_items", ()))
            if (
                not rail_inserted
                and str(stage.verification.get("domain", "")) == "science-labs"
                and "logistic-science-pack" in science_items
            ):
                stages.append(
                    MissionStage(
                        id="stage-066-research-railway",
                        mission_id=mission_id,
                        sequence=66,
                        kind="research",
                        objective=(
                            "Research the legal prerequisite closure for "
                            "railway logistics."
                        ),
                        required_capabilities=("automated-rail-transportation",),
                    )
                )
                rail_stage = _construction_stage(
                    mission_id,
                    67,
                    "remote-resource-rail",
                    (
                        "Build the right-hand two-track backbone and dedicated "
                        "long-range iron and copper services."
                    ),
                    "rail-deliveries",
                )
                stages.append(
                    replace(
                        rail_stage,
                        verification={
                            **rail_stage.verification,
                            "output_rates": {
                                "iron-ore": max(
                                    0.0,
                                    science_demands.get(
                                        "iron-ore",
                                        local_mining_targets["iron-ore"]
                                        + 1800.0,
                                    )
                                    - local_mining_targets["iron-ore"],
                                ),
                                "copper-ore": max(
                                    0.0,
                                    science_demands.get(
                                        "copper-ore",
                                        local_mining_targets["copper-ore"]
                                        + 1200.0,
                                    )
                                    - local_mining_targets["copper-ore"],
                                ),
                            },
                            "rail_standard": ("rhd-two-track-1-4-item-1-2-fluid-v1"),
                        },
                    )
                )
                rail_inserted = True
            if (
                stage.id == "stage-125-utility-science-pack-labs"
                and any(
                    technology.name == "uranium-processing"
                    for technology in technologies
                )
            ):
                stages.append(
                    MissionStage(
                        id="stage-126-research-uranium-processing",
                        mission_id=mission_id,
                        sequence=126,
                        kind="research",
                        objective=(
                            "Research the legal prerequisite closure for "
                            "uranium processing and efficient extraction."
                        ),
                        required_capabilities=(
                            "uranium-processing",
                            "mining-productivity-3",
                            "bulk-inserter",
                        ),
                    )
                )
                bulk_inserter_supply = _construction_stage(
                    mission_id,
                    127,
                    "bulk-inserter-supply",
                    (
                        "Manufacture bulk inserters into registered worker "
                        "supply for the compact uranium collector."
                    ),
                    "solid-assembly",
                    target_item="bulk-inserter",
                    target_rate=4.0,
                )
                stages.append(
                    replace(
                        bulk_inserter_supply,
                        verification={
                            **bulk_inserter_supply.verification,
                            "register_supply": True,
                            "batch_production": True,
                        },
                    )
                )
                centrifuge_supply = _construction_stage(
                    mission_id,
                    127,
                    "centrifuge-supply",
                    (
                        "Manufacture centrifuges into registered worker supply "
                        "for isotope processing."
                    ),
                    "solid-assembly",
                    target_item="centrifuge",
                    target_rate=9.0,
                )
                stages.append(
                    replace(
                        centrifuge_supply,
                        verification={
                            **centrifuge_supply.verification,
                            "register_supply": True,
                            "batch_production": True,
                        },
                    )
                )
                uranium_mining = _construction_stage(
                    mission_id,
                    128,
                    "uranium-mining",
                    (
                        "Mine 450 uranium ore per minute using the managed "
                        "sulfuric-acid contract."
                    ),
                    "mining",
                )
                stages.append(
                    replace(
                        uranium_mining,
                        verification={
                            **uranium_mining.verification,
                            "output_rates": {"uranium-ore": 450.0},
                        },
                    )
                )
                uranium_processing = _construction_stage(
                    mission_id,
                    129,
                    "uranium-processing",
                    (
                        "Process registered uranium ore until managed isotope "
                        "stock reaches the catalog targets."
                    ),
                    "uranium-processing",
                )
                stages.append(
                    replace(
                        uranium_processing,
                        verification={
                            **uranium_processing.verification,
                            "ore_rate_per_minute": 450.0,
                            "stock_targets": {
                                "uranium-235": 200,
                                "uranium-238": 200,
                            },
                        },
                    )
                )
        requires_raw_fish = any(
            str(ingredient.get("name", "")) == "raw-fish"
            for recipe in catalog.get("recipes", [])
            for ingredient in recipe.get("ingredients", [])
        )
        if requires_raw_fish:
            stages.append(
                MissionStage(
                    id="stage-199-raw-fish-gathering",
                    mission_id=mission_id,
                    sequence=199,
                    kind="construction",
                    objective=(
                        "Gather one surveyed raw fish into an approved shore "
                        "buffer for the legacy spidertron recipe."
                    ),
                    verification={
                        "domain": "fish-gathering",
                        "target_item": "raw-fish",
                        "amount": 1,
                    },
                )
            )
        stages.extend(
            (
                MissionStage(
                    id="stage-200-research-finite-catalog",
                    mission_id=mission_id,
                    sequence=200,
                    kind="research",
                    objective=(
                        "Research the complete finite nonmilitary legacy "
                        "technology closure."
                    ),
                    required_capabilities=research_order,
                ),
                MissionStage(
                    id="stage-210-catalog-production",
                    mission_id=mission_id,
                    sequence=210,
                    kind="catalog",
                    objective=(
                        "Run compact deterministic batch modules until every "
                        "civilian legacy catalog stock target is verified."
                    ),
                    verification={
                        "domain": "catalog-production",
                        "catalog_profile_hash": profile_hash,
                        "include_military": False,
                        "batch_production": True,
                    },
                ),
                MissionStage(
                    id="stage-220-linked-military",
                    mission_id=mission_id,
                    sequence=220,
                    kind="linked_mission",
                    objective=(
                        "Wait for the separately approved military research "
                        "and manufacturing mission."
                    ),
                    verification={
                        "linked_mission_id": military_mission_id,
                    },
                ),
                _construction_stage(
                    mission_id,
                    230,
                    "final-proof-launch",
                    "Launch one final proof rocket after catalog completion.",
                    "rocket-launch",
                ),
            )
        )
        return self._chain_stages(stages)

    @staticmethod
    def _legacy_military_stages(
        mission_id: str,
        technologies: tuple[TechnologySpec, ...],
        research_order: tuple[str, ...],
    ) -> tuple[MissionStage, ...]:
        researched = {
            technology.name for technology in technologies if technology.researched
        }
        stages: list[MissionStage] = []
        if "military" not in researched:
            stages.append(
                MissionStage(
                    id="stage-010-research-military-science",
                    mission_id=mission_id,
                    sequence=10,
                    kind="research",
                    objective="Unlock military science production.",
                    required_capabilities=("military",),
                )
            )
        stages.extend(
            (
                _construction_stage(
                    mission_id,
                    20,
                    "military-science",
                    "Produce and sustain 60 military science packs per minute.",
                    "solid-assembly",
                    target_item="military-science-pack",
                    target_rate=60,
                ),
                replace(
                    _construction_stage(
                        mission_id,
                        30,
                        "military-science-labs",
                        "Feed military science into the shared powered lab bank.",
                        "science-labs",
                    ),
                    verification={
                        "domain": "science-labs",
                        "science_items": (
                            "automation-science-pack",
                            "logistic-science-pack",
                            "military-science-pack",
                        ),
                    },
                ),
                MissionStage(
                    id="stage-040-research-finite-military",
                    mission_id=mission_id,
                    sequence=40,
                    kind="research",
                    objective=(
                        "Research the remaining finite military technology "
                        "closure without deploying weapons."
                    ),
                    required_capabilities=tuple(
                        name for name in research_order if name != "military"
                    ),
                ),
                MissionStage(
                    id="stage-050-military-catalog",
                    mission_id=mission_id,
                    sequence=50,
                    kind="catalog",
                    objective=(
                        "Manufacture every military catalog target into managed "
                        "stock without deployment."
                    ),
                    verification={
                        "domain": "catalog-production",
                        "include_military": True,
                    },
                ),
            )
        )
        return MissionBlueprintCompiler._chain_stages(stages)

    @staticmethod
    def _chain_stages(
        stages: Iterable[MissionStage],
    ) -> tuple[MissionStage, ...]:
        result: list[MissionStage] = []
        previous = ""
        for stage in stages:
            result.append(
                replace(
                    stage,
                    dependencies=(previous,) if previous else (),
                )
            )
            previous = stage.id
        return tuple(result)

    @staticmethod
    def _space_science_launches(
        research_order: Iterable[str],
        technologies: Iterable[TechnologySpec],
    ) -> int:
        by_name = {technology.name: technology for technology in technologies}
        required = 0.0
        for name in research_order:
            technology = by_name.get(name)
            if technology is None or technology.researched:
                continue
            required += technology.unit_count * float(
                technology.science_ingredients.get(
                    "space-science-pack",
                    0,
                )
            )
        return max(1, math.ceil(required / 1000.0))

    def _expansion_zone(
        self,
        surface: str,
        player_position: Position,
    ) -> dict[str, Any]:
        left = round(player_position.x - self.zone_width / 4)
        top = round(player_position.y - self.zone_height / 2)
        return {
            "id": "primary-expansion",
            "surface": surface,
            "left_top_x": left,
            "left_top_y": top,
            "right_bottom_x": left + self.zone_width,
            "right_bottom_y": top + self.zone_height,
        }

    @staticmethod
    def _rail_expansion_zone(
        surface: str,
        player_position: Position,
    ) -> dict[str, Any]:
        return {
            "id": "north-rail-expansion",
            "surface": surface,
            "left_top_x": round(player_position.x - 256),
            "left_top_y": round(player_position.y - 320),
            "right_bottom_x": round(player_position.x + 256),
            "right_bottom_y": round(player_position.y + 128),
        }

    @staticmethod
    def _material_budget(
        decision: ReasonerDecision,
        catalog: dict[str, Any],
    ) -> dict[str, int]:
        available_items = {
            str(item.get("name", ""))
            for item in catalog.get("items", [])
            if item.get("name")
        }
        if decision.mission_kind == "rocket_launch":
            source = ROCKET_MATERIAL_BUDGET
        elif decision.mission_kind == "rail_outpost":
            source = {
                **ROCKET_MATERIAL_BUDGET,
                "rail": 4000,
                "train-stop": 8,
                "locomotive": 8,
                "cargo-wagon": 8,
                "electric-mining-drill": 160,
                "transport-belt": 5000,
                "fast-inserter": 500,
                "medium-electric-pole": 1000,
                "steel-chest": 200,
                "coal": 1000,
            }
        else:
            source = {
                **ROCKET_MATERIAL_BUDGET,
                "transport-belt": 4000,
                "inserter": 600,
                "fast-inserter": 400,
                "medium-electric-pole": 400,
            }
        if not available_items:
            return dict(source)
        return {
            item: count for item, count in source.items() if item in available_items
        }

    @staticmethod
    def _strategic_technology_targets(
        decision: ReasonerDecision,
        technologies: Iterable[TechnologySpec],
    ) -> list[str]:
        known = {technology.name for technology in technologies}
        if decision.mission_kind == "rocket_launch" and "rocket-silo" in known:
            return ["rocket-silo"]
        if decision.mission_kind == "rail_outpost":
            return [name for name in RAIL_OUTPOST_TECHNOLOGIES if name in known]
        normalized = decision.completion_target.replace(" ", "-")
        return [normalized] if normalized in known else []

    def _stages(
        self,
        decision: ReasonerDecision,
        mission_id: str,
        technologies: Iterable[TechnologySpec],
    ) -> tuple[MissionStage, ...]:
        if decision.mission_kind == "rocket_launch":
            return self._rocket_stages(mission_id, technologies)
        if decision.mission_kind == "technology_progression":
            target = decision.completion_target.replace(" ", "-")
            if not target:
                raise MissionEngineError(
                    "a technology-progression mission needs a completion target"
                )
            return (
                MissionStage(
                    id="stage-010-research",
                    mission_id=mission_id,
                    sequence=10,
                    kind="research",
                    objective=f"Research the legal prerequisites for {target}.",
                    required_capabilities=(target,),
                ),
            )
        if decision.mission_kind == "rail_outpost":
            return self._rail_outpost_stages(mission_id, technologies)
        target = _normalize_target_item(
            decision.completion_target or decision.mission_objective
        )
        if not target:
            raise MissionEngineError(
                "a production mission needs a measurable target item"
            )
        rate = max(1.0, decision.completion_amount or 60.0)
        return (
            _construction_stage(
                mission_id,
                10,
                "production",
                f"Produce {target} at {rate:g} per minute.",
                "solid-assembly",
                target_item=target,
                target_rate=rate,
            ),
        )

    @staticmethod
    def _rail_outpost_stages(
        mission_id: str,
        technologies: Iterable[TechnologySpec],
    ) -> tuple[MissionStage, ...]:
        technology_by_name = {
            technology.name: technology for technology in technologies
        }
        required_research = tuple(
            name
            for name in RAIL_OUTPOST_TECHNOLOGIES
            if name in technology_by_name and not technology_by_name[name].researched
        )
        stages: list[MissionStage] = []
        dependency = ""
        if required_research:
            research = MissionStage(
                id="stage-010-research-rail-logistics",
                mission_id=mission_id,
                sequence=10,
                kind="research",
                objective=(
                    "Research the legal prerequisites for dedicated ore rail service."
                ),
                required_capabilities=required_research,
            )
            stages.append(research)
            dependency = research.id
        construction = _construction_stage(
            mission_id,
            20,
            "north-ore-rail-outpost",
            (
                "Mine the surveyed northern iron and copper deposits and "
                "deliver each ore through a separate dedicated rail service."
            ),
            "rail-deliveries",
        )
        stages.append(
            replace(
                construction,
                dependencies=(dependency,) if dependency else (),
                verification={
                    **construction.verification,
                    "output_rates": {
                        "iron-ore": 900.0,
                        "copper-ore": 900.0,
                    },
                    "logistics_modes": (
                        "dedicated-rail",
                        "belt",
                        "inserter",
                        "managed-chest",
                    ),
                },
            )
        )
        return tuple(stages)

    @staticmethod
    def _rocket_stages(
        mission_id: str,
        technologies: Iterable[TechnologySpec],
    ) -> tuple[MissionStage, ...]:
        technology_names = {technology.name for technology in technologies}
        stages: list[MissionStage] = []
        previous = ""

        def add(stage: MissionStage) -> None:
            nonlocal previous
            bound = replace(
                stage,
                dependencies=(previous,) if previous else (),
            )
            stages.append(bound)
            previous = bound.id

        add(
            _construction_stage(
                mission_id,
                10,
                "survey",
                "Discover bounded iron, copper, coal, stone, crude oil, and water sources.",
                "resource-discovery",
            )
        )
        add(
            _construction_stage(
                mission_id,
                20,
                "power",
                "Establish verified starter power with expansion headroom.",
                "power",
            )
        )
        mining_stage = _construction_stage(
            mission_id,
            30,
            "mining",
            "Mine iron, copper, coal, and stone into registered production buffers.",
            "mining",
        )
        add(
            replace(
                mining_stage,
                verification={
                    **mining_stage.verification,
                    "output_rates": {
                        "iron-ore": 720.0,
                        "copper-ore": 240.0,
                        "coal": 120.0,
                        "stone": 60.0,
                    },
                },
            )
        )
        smelting_stage = _construction_stage(
            mission_id,
            35,
            "smelting",
            "Smelt iron and copper ore into registered plate buffers.",
            "smelting",
        )
        add(
            replace(
                smelting_stage,
                verification={
                    **smelting_stage.verification,
                    "output_rates": {
                        "iron-plate": 720.0,
                        "copper-plate": 240.0,
                    },
                },
            )
        )
        for sequence, item, rate, objective in (
            (
                36,
                "transport-belt",
                120.0,
                "Replenish transport belts into registered worker supply.",
            ),
            (
                37,
                "inserter",
                60.0,
                "Replenish inserters into registered worker supply.",
            ),
        ):
            supply_stage = _construction_stage(
                mission_id,
                sequence,
                f"{item}-supply",
                objective,
                "solid-assembly",
                target_item=item,
                target_rate=rate,
            )
            add(
                replace(
                    supply_stage,
                    verification={
                        **supply_stage.verification,
                        "register_supply": True,
                        **(
                            {"minimum_supply_count": 4000}
                            if item == "transport-belt"
                            else {}
                        ),
                    },
                )
            )
        furnace_supply = _construction_stage(
            mission_id,
            39,
            "stone-furnace-supply",
            "Replenish stone furnaces into registered worker supply.",
            "solid-assembly",
            target_item="stone-furnace",
            target_rate=12.0,
        )
        add(
            replace(
                furnace_supply,
                verification={
                    **furnace_supply.verification,
                    "register_supply": True,
                    "batch_production": True,
                    "minimum_supply_count": 220,
                },
            )
        )
        add(
            _construction_stage(
                mission_id,
                40,
                "automation-science",
                "Produce 60 automation science packs per minute and feed labs.",
                "solid-assembly",
                target_item="automation-science-pack",
                target_rate=60,
            )
        )
        lab_supply = _construction_stage(
            mission_id,
            44,
            "lab-supply",
            "Replenish labs into registered worker supply.",
            "solid-assembly",
            target_item="lab",
            target_rate=6.0,
        )
        add(
            replace(
                lab_supply,
                verification={
                    **lab_supply.verification,
                    "register_supply": True,
                    "batch_production": True,
                },
            )
        )
        science_items = ["automation-science-pack"]
        add(
            replace(
                _construction_stage(
                    mission_id,
                    45,
                    "automation-science-labs",
                    "Feed automation science into a powered research lab bank.",
                    "science-labs",
                ),
                verification={
                    "domain": "science-labs",
                    "science_items": tuple(science_items),
                },
            )
        )

        science_targets = (
            ("logistic-science-pack", 50),
            ("chemical-science-pack", 70),
            ("production-science-pack", 90),
            ("utility-science-pack", 110),
        )
        for technology_name, sequence in science_targets:
            if technology_name not in technology_names:
                continue
            if technology_name == "chemical-science-pack":
                add(
                    MissionStage(
                        id="stage-070-research-oil-gathering",
                        mission_id=mission_id,
                        sequence=sequence,
                        kind="research",
                        objective="Research the legal path to oil gathering.",
                        required_capabilities=("oil-gathering",),
                    )
                )
                oil_bootstrap_smelting = _construction_stage(
                    mission_id,
                    sequence + 1,
                    "oil-bootstrap-steel",
                    (
                        "Produce registered steel plates for the first "
                        "pumpjack and oil-machinery bootstrap."
                    ),
                    "smelting",
                )
                add(
                    replace(
                        oil_bootstrap_smelting,
                        verification={
                            **oil_bootstrap_smelting.verification,
                            "output_rates": {
                                "steel-plate": 30.0,
                            },
                        },
                    )
                )
                pumpjack_supply = _construction_stage(
                    mission_id,
                    sequence + 2,
                    "pumpjack-supply",
                    (
                        "Manufacture pumpjacks into registered worker supply "
                        "before satisfying the oil-processing trigger."
                    ),
                    "solid-assembly",
                    target_item="pumpjack",
                    target_rate=3.0,
                )
                add(
                    replace(
                        pumpjack_supply,
                        verification={
                            **pumpjack_supply.verification,
                            "register_supply": True,
                            "batch_production": True,
                        },
                    )
                )
                add(
                    replace(
                        _construction_stage(
                            mission_id,
                            sequence + 3,
                            "trigger-oil-processing",
                            (
                                "Pump the surveyed crude-oil well to satisfy "
                                "the oil-processing research trigger."
                            ),
                            "research-trigger",
                        ),
                        verification={
                            "domain": "research-trigger",
                            "technology": "oil-processing",
                            "trigger": {
                                "type": "mine-entity",
                                "entity": "crude-oil",
                            },
                        },
                    )
                )
                add(
                    MissionStage(
                        id="stage-074-research-chemical-science-pack",
                        mission_id=mission_id,
                        sequence=sequence + 4,
                        kind="research",
                        objective=(
                            "Research the remaining legal path to "
                            "chemical-science-pack."
                        ),
                        required_capabilities=(technology_name,),
                    )
                )
                assembler_supply = _construction_stage(
                    mission_id,
                    sequence + 4,
                    "assembling-machine-2-supply",
                    (
                        "Manufacture assembling machine 2 units into "
                        "registered worker supply before the campaign "
                        "capacity build."
                    ),
                    "solid-assembly",
                    target_item="assembling-machine-2",
                    target_rate=6.0,
                )
                add(
                    replace(
                        assembler_supply,
                        verification={
                            **assembler_supply.verification,
                            "register_supply": True,
                            "batch_production": True,
                        },
                    )
                )
            else:
                add(
                    MissionStage(
                        id=f"stage-{sequence:03d}-research-{technology_name}",
                        mission_id=mission_id,
                        sequence=sequence,
                        kind="research",
                        objective=f"Research the legal path to {technology_name}.",
                        required_capabilities=(technology_name,),
                    )
                )
            if technology_name == "logistic-science-pack":
                drill_supply = _construction_stage(
                    mission_id,
                    sequence + 1,
                    "electric-mining-drill-supply",
                    (
                        "Manufacture electric mining drills into registered "
                        "worker supply for the capacity expansion."
                    ),
                    "solid-assembly",
                    target_item="electric-mining-drill",
                    target_rate=30.0,
                )
                expanded_mining = _construction_stage(
                    mission_id,
                    sequence + 2,
                    "capacity-mining",
                    (
                        "Expand bounded ore extraction for the science and "
                        "rocket-component campaign."
                    ),
                    "mining",
                )
                add(
                    replace(
                        expanded_mining,
                        verification={
                            **expanded_mining.verification,
                            "output_rates": {
                                "iron-ore": 2700.0,
                                "copper-ore": 1080.0,
                                "coal": 600.0,
                                "stone": 300.0,
                            },
                        },
                    )
                )
                expanded_plates = _construction_stage(
                    mission_id,
                    sequence + 6,
                    "capacity-smelting",
                    "Expand registered iron-plate and copper-plate capacity.",
                    "smelting",
                )
                add(
                    replace(
                        expanded_plates,
                        verification={
                            **expanded_plates.verification,
                            "output_rates": {
                                "iron-plate": 2700.0,
                                "copper-plate": 900.0,
                            },
                        },
                    )
                )
                add(
                    replace(
                        drill_supply,
                        verification={
                            **drill_supply.verification,
                            "register_supply": True,
                            "batch_production": True,
                            "minimum_supply_count": 700,
                        },
                    )
                )
                for offset, item, rate, objective in (
                    (
                        3,
                        "underground-belt",
                        60.0,
                        (
                            "Replenish underground belts into registered "
                            "worker supply."
                        ),
                    ),
                    (
                        4,
                        "long-handed-inserter",
                        30.0,
                        (
                            "Replenish long-handed inserters into registered "
                            "worker supply."
                        ),
                    ),
                ):
                    logistics_supply = _construction_stage(
                        mission_id,
                        sequence + offset,
                        f"{item}-supply",
                        objective,
                        "solid-assembly",
                        target_item=item,
                        target_rate=rate,
                    )
                    add(
                        replace(
                            logistics_supply,
                            verification={
                                **logistics_supply.verification,
                                "register_supply": True,
                                "batch_production": True,
                            },
                        )
                    )
                belt_resupply = _construction_stage(
                    mission_id,
                    sequence + 5,
                    "transport-belt-resupply",
                    (
                        "Restock transport belts for the capacity smelting and "
                        "logistic-science districts."
                    ),
                    "solid-assembly",
                    target_item="transport-belt",
                    target_rate=300.0,
                )
                add(
                    replace(
                        belt_resupply,
                        verification={
                            **belt_resupply.verification,
                            "register_supply": True,
                            "batch_production": True,
                            "minimum_supply_count": 7000,
                        },
                    )
                )
                rail_steel = _construction_stage(
                    mission_id,
                    sequence + 7,
                    "rail-bootstrap-steel",
                    (
                        "Produce registered steel plates before manufacturing "
                        "the remote-station buffer chests."
                    ),
                    "smelting",
                )
                add(
                    replace(
                        rail_steel,
                        verification={
                            **rail_steel.verification,
                            "output_rates": {
                                "steel-plate": 150.0,
                            },
                        },
                    )
                )
                assembler_supply = _construction_stage(
                    mission_id,
                    sequence + 7,
                    "assembling-machine-1-supply",
                    (
                        "Manufacture assembling machine 1 units into "
                        "registered worker supply."
                    ),
                    "solid-assembly",
                    target_item="assembling-machine-1",
                    target_rate=12.0,
                )
                add(
                    replace(
                        assembler_supply,
                        verification={
                            **assembler_supply.verification,
                            "register_supply": True,
                            "batch_production": True,
                        },
                    )
                )
                for offset, item, rate, minimum_count, objective in (
                    (
                        8,
                        "steel-chest",
                        15.0,
                        500,
                        (
                            "Manufacture steel chests into registered worker "
                            "supply for the remote rail stations."
                        ),
                    ),
                    (
                        9,
                        "fast-inserter",
                        60.0,
                        600,
                        (
                            "Manufacture fast inserters into registered worker "
                            "supply for the remote rail stations."
                        ),
                    ),
                ):
                    rail_supply = _construction_stage(
                        mission_id,
                        sequence + offset,
                        f"{item}-rail-supply",
                        objective,
                        "solid-assembly",
                        target_item=item,
                        target_rate=rate,
                    )
                    add(
                        replace(
                            rail_supply,
                            verification={
                                **rail_supply.verification,
                                "register_supply": True,
                                "batch_production": True,
                                "minimum_supply_count": minimum_count,
                            },
                        )
                    )
            if technology_name == "chemical-science-pack":
                advanced_smelting = _construction_stage(
                    mission_id,
                    sequence + 5,
                    "chemical-smelting",
                    (
                        "Produce reusable steel plates and stone bricks for "
                        "engines and advanced machines."
                    ),
                    "smelting",
                )
                campaign_plates = _construction_stage(
                    mission_id,
                    sequence + 6,
                    "campaign-plate-capacity",
                    (
                        "Add the remaining bounded iron-plate and copper-plate "
                        "capacity required by the campaign."
                    ),
                    "smelting",
                )
                add(
                    replace(
                        campaign_plates,
                        verification={
                            **campaign_plates.verification,
                            "output_rates": {
                                "iron-plate": 600.0,
                                "copper-plate": 480.0,
                            },
                        },
                    )
                )
                add(
                    replace(
                        advanced_smelting,
                        verification={
                            **advanced_smelting.verification,
                            "output_rates": {
                                "steel-plate": 75.0,
                                "stone-brick": 60.0,
                            },
                        },
                    )
                )
                add(
                    _construction_stage(
                        mission_id,
                        sequence + 7,
                        "electronic-circuit",
                        (
                            "Produce 300 electronic circuits per minute as a "
                            "shared registered campaign input."
                        ),
                        "solid-assembly",
                        target_item="electronic-circuit",
                        target_rate=300,
                    )
                )
                for offset, item, rate, objective in (
                    (
                        8,
                        "medium-electric-pole",
                        120.0,
                        (
                            "Replenish medium electric poles into registered "
                            "worker supply."
                        ),
                    ),
                    (
                        9,
                        "steel-chest",
                        30.0,
                        "Replenish steel chests into registered worker supply.",
                    ),
                    (
                        11,
                        "oil-refinery",
                        1.0,
                        "Replenish oil refineries into registered worker supply.",
                    ),
                    (
                        12,
                        "chemical-plant",
                        4.0,
                        "Replenish chemical plants into registered worker supply.",
                    ),
                    (
                        13,
                        "pipe",
                        120.0,
                        "Replenish pipes into registered worker supply.",
                    ),
                ):
                    machinery_supply = _construction_stage(
                        mission_id,
                        sequence + offset,
                        f"{item}-supply",
                        objective,
                        "solid-assembly",
                        target_item=item,
                        target_rate=rate,
                    )
                    add(
                        replace(
                            machinery_supply,
                            verification={
                                **machinery_supply.verification,
                                "register_supply": True,
                                "batch_production": True,
                            },
                        )
                    )
                add(
                    _construction_stage(
                        mission_id,
                        sequence + 15,
                        "engine-unit",
                        (
                            "Produce 30 engine units per minute for chemical "
                            "science and electric engines."
                        ),
                        "solid-assembly",
                        target_item="engine-unit",
                        target_rate=30,
                    )
                )
                precursor_stage = _construction_stage(
                    mission_id,
                    sequence + 16,
                    "chemical-precursors",
                    (
                        "Produce 180 plastic bars and 30 sulfur per minute from "
                        "surveyed oil, water, and registered coal."
                    ),
                    "fluids-chemistry",
                )
                add(
                    replace(
                        precursor_stage,
                        verification={
                            **precursor_stage.verification,
                            "output_rates": {
                                "plastic-bar": 180.0,
                                "sulfur": 30.0,
                            },
                        },
                    )
                )
                add(
                    _construction_stage(
                        mission_id,
                        sequence + 17,
                        "advanced-circuit",
                        (
                            "Produce 60 advanced circuits per minute from "
                            "registered plastic, copper, and electronic circuits."
                        ),
                        "solid-assembly",
                        target_item="advanced-circuit",
                        target_rate=60,
                    )
                )
                add(
                    _construction_stage(
                        mission_id,
                        sequence + 18,
                        technology_name,
                        (
                            "Produce 15 chemical science packs per minute from "
                            "currently registered solid and chemistry inputs."
                        ),
                        "solid-assembly",
                        target_item=technology_name,
                        target_rate=15,
                    )
                )
            elif technology_name == "utility-science-pack":
                sulfuric_stage = _construction_stage(
                    mission_id,
                    sequence + 1,
                    "sulfuric-electronics",
                    (
                        "Produce processing units and batteries from live oil, "
                        "water, and registered circuit inputs."
                    ),
                    "sulfuric-electronics",
                )
                add(
                    replace(
                        sulfuric_stage,
                        verification={
                            **sulfuric_stage.verification,
                            "output_rates": {
                                "processing-unit": 20.0,
                                "battery": 8.0,
                            },
                            "fluid_output_rates": {
                                "sulfuric-acid": 4500.0,
                            },
                        },
                    )
                )
                advanced_oil_stage = _construction_stage(
                    mission_id,
                    sequence + 2,
                    "advanced-oil-components",
                    (
                        "Use advanced oil processing to produce electric "
                        "engines and a registered solid-fuel reserve."
                    ),
                    "advanced-oil-components",
                )
                add(
                    replace(
                        advanced_oil_stage,
                        verification={
                            **advanced_oil_stage.verification,
                            "output_rates": {
                                "electric-engine-unit": 12.0,
                                "solid-fuel": 60.0,
                            },
                        },
                    )
                )
                add(
                    _construction_stage(
                        mission_id,
                        sequence + 3,
                        "low-density-structure",
                        "Produce 15 low-density structures per minute.",
                        "solid-assembly",
                        target_item="low-density-structure",
                        target_rate=15,
                    )
                )
                add(
                    _construction_stage(
                        mission_id,
                        sequence + 4,
                        "flying-robot-frame",
                        "Produce three flying robot frames per minute.",
                        "solid-assembly",
                        target_item="flying-robot-frame",
                        target_rate=3,
                    )
                )
                add(
                    _construction_stage(
                        mission_id,
                        sequence + 10,
                        technology_name,
                        (
                            "Produce three utility science packs per minute "
                            "and feed labs."
                        ),
                        "advanced-assembly",
                        target_item=technology_name,
                        target_rate=3,
                    )
                )
            else:
                domain = (
                    "solid-assembly"
                    if technology_name == "logistic-science-pack"
                    else "advanced-assembly"
                )
                if technology_name == "production-science-pack":
                    for offset, item, rate, objective in (
                        (
                            1,
                            "offshore-pump",
                            3.0,
                            (
                                "Replenish offshore pumps into registered "
                                "worker supply."
                            ),
                        ),
                        (
                            2,
                            "pipe-to-ground",
                            30.0,
                            (
                                "Replenish underground pipes into registered "
                                "worker supply."
                            ),
                        ),
                    ):
                        fluid_supply = _construction_stage(
                            mission_id,
                            sequence + offset,
                            f"{item}-supply",
                            objective,
                            "solid-assembly",
                            target_item=item,
                            target_rate=rate,
                        )
                        add(
                            replace(
                                fluid_supply,
                                verification={
                                    **fluid_supply.verification,
                                    "register_supply": True,
                                    "batch_production": True,
                                },
                            )
                        )
                    advanced_smelting = _construction_stage(
                        mission_id,
                        sequence + 5,
                        "advanced-smelting",
                        (
                            "Produce 45 steel plates and 20 stone bricks per "
                            "minute for production science."
                        ),
                        "smelting",
                    )
                    add(
                        replace(
                            advanced_smelting,
                            verification={
                                **advanced_smelting.verification,
                                "output_rates": {
                                    "steel-plate": 45.0,
                                    "stone-brick": 20.0,
                                },
                            },
                        )
                    )
                    for offset, item, rate, objective in (
                        (
                            6,
                            "rail",
                            45.0,
                            "Produce 45 rails per minute for production science.",
                        ),
                        (
                            7,
                            "electric-furnace",
                            2.0,
                            "Produce two electric furnaces per minute.",
                        ),
                        (
                            8,
                            "productivity-module",
                            2.0,
                            "Produce two productivity modules per minute.",
                        ),
                    ):
                        add(
                            _construction_stage(
                                mission_id,
                                sequence + offset,
                                item,
                                objective,
                                "solid-assembly",
                                target_item=item,
                                target_rate=rate,
                            )
                        )
                target_rate = (
                    4.0
                    if technology_name == "production-science-pack"
                    else 3.0
                    if technology_name == "utility-science-pack"
                    else 60.0
                )
                add(
                    _construction_stage(
                        mission_id,
                        sequence + 10,
                        technology_name,
                        (
                            f"Produce {target_rate:g} {technology_name} per "
                            "minute and feed labs."
                        ),
                        domain,
                        target_item=technology_name,
                        target_rate=target_rate,
                    )
                )
            science_items.append(technology_name)
            lab_sequence = (
                sequence + 19
                if technology_name == "chemical-science-pack"
                else sequence + 15
            )
            add(
                replace(
                    _construction_stage(
                        mission_id,
                        lab_sequence,
                        f"{technology_name}-labs",
                        (
                            "Feed all currently required science packs into a "
                            "powered research lab bank."
                        ),
                        "science-labs",
                    ),
                    verification={
                        "domain": "science-labs",
                        "science_items": tuple(science_items),
                    },
                )
            )
            if (
                technology_name == "logistic-science-pack"
                and "electric-energy-distribution-1" in technology_names
            ):
                add(
                    MissionStage(
                        id="stage-068-research-electric-distribution",
                        mission_id=mission_id,
                        sequence=68,
                        kind="research",
                        objective=(
                            "Research medium-pole distribution for campaign "
                            "construction replenishment."
                        ),
                        required_capabilities=(
                            "electric-energy-distribution-1",
                        ),
                    )
                )

        if "rocket-silo" in technology_names:
            add(
                MissionStage(
                    id="stage-130-research-rocket-silo",
                    mission_id=mission_id,
                    sequence=130,
                    kind="research",
                    objective="Research the legal prerequisite closure for rocket-silo.",
                    required_capabilities=("rocket-silo",),
                )
            )
        concrete_stage = _construction_stage(
            mission_id,
            132,
            "concrete",
            "Produce 60 concrete per minute from registered ore, brick, and water.",
            "water-fed-assembly",
        )
        add(
            replace(
                concrete_stage,
                verification={
                    **concrete_stage.verification,
                    "output_rates": {"concrete": 60.0},
                },
            )
        )
        rocket_fuel_stage = _construction_stage(
            mission_id,
            134,
            "rocket-fuel",
            "Produce ten rocket fuel per minute from advanced oil processing.",
            "rocket-propellant",
        )
        add(
            replace(
                rocket_fuel_stage,
                verification={
                    **rocket_fuel_stage.verification,
                    "output_rates": {"rocket-fuel": 10.0},
                },
            )
        )
        add(
            _construction_stage(
                mission_id,
                136,
                "rocket-silo-item",
                "Manufacture one rocket silo at a sustained 0.02 per minute.",
                "solid-assembly",
                target_item="rocket-silo",
                target_rate=0.02,
            )
        )
        add(
            _construction_stage(
                mission_id,
                140,
                "rocket-silo",
                "Construct and supply one rocket silo.",
                "rocket-construction",
            )
        )
        add(
            _construction_stage(
                mission_id,
                150,
                "rocket-launch",
                "Launch one rocket and verify the launch statistic.",
                "rocket-launch",
            )
        )
        return tuple(stages)


































@dataclass
class MissionEngine:
    bridge: MissionBridge
    strategist: MissionStrategist = RuleBasedMissionStrategist()
    planner: ProceduralPlanner = ProceduralPlanner()
    state_store: CompanionStateStore | None = None
    blueprint_compiler: MissionBlueprintCompiler = MissionBlueprintCompiler()

    def stage_from_decision(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        decision: ReasonerDecision,
    ) -> MissionState:
        player = snapshot.player_for_event(event)
        if player is None:
            raise MissionEngineError("cannot stage a mission without a player")
        capabilities = self.bridge.capabilities(player.force)
        technologies = tuple(self.bridge.technologies(player.force))
        catalog = self.bridge.prototype_catalog(player.force)
        mission = self.blueprint_compiler.compile(
            decision,
            event,
            snapshot,
            capabilities,
            technologies,
            catalog,
        )
        campaign_profile: CatalogProfile | None = None
        linked_military: MissionState | None = None
        templates: tuple[ModuleTemplate, ...] = ()
        if mission.envelope.envelope_schema >= 2:
            campaign_profile = (
                LegacyCatalog.load()
                .bind_runtime(
                    catalog,
                    technologies,
                )
                .profile
            )
            templates = default_module_templates()
            linked_military = self.blueprint_compiler.compile_linked_military(
                mission,
                capabilities,
                technologies,
                catalog,
            )
        response = self._stage_mission(
            mission,
            catalog_profile=campaign_profile,
            module_templates=templates,
        )
        canonical = MissionState.from_dict(
            dict(response.get("mission") or mission.to_dict())
        )
        if linked_military is not None:
            self._stage_mission(
                linked_military,
                catalog_profile=campaign_profile,
                module_templates=templates,
            )
            self._remember(
                linked_military,
                (
                    "Linked military catalog mission is waiting for its own "
                    "explicit approval."
                ),
            )
        if self.state_store and campaign_profile is not None:
            self.state_store.save_catalog_profile(campaign_profile)
            self.state_store.save_architecture_quotes(
                canonical.spec.id,
                capabilities.fingerprint,
                canonical.architecture_quotes,
            )
            self.state_store.save_catalog_planning(
                canonical.spec.id,
                campaign_profile.manifest_hash,
                {
                    "selected_architecture": (canonical.spec.architecture.value),
                    "linked_military_mission_id": (
                        canonical.spec.linked_military_mission_id
                    ),
                    "catalog_target_count": len(
                        canonical.catalog_ledger.targets
                        if canonical.catalog_ledger is not None
                        else ()
                    ),
                    "finite_research_count": len(
                        canonical.spec.constraints.get(
                            "allowed_technologies",
                            [],
                        )
                    ),
                },
            )
        self._remember(
            canonical,
            "Mission is waiting for its owner to approve the bounded envelope.",
        )
        self._say(
            (
                f"Mission {canonical.spec.id} is ready for review. Its grant covers "
                f"{len(canonical.stages)} stages on "
                f"{', '.join(canonical.envelope.approved_surfaces)} and remains "
                "bounded by the displayed materials, power, area, and risk."
                + (
                    " Its military catalog is a linked, separately approvable "
                    f"mission: {canonical.spec.linked_military_mission_id}."
                    if canonical.spec.linked_military_mission_id
                    else ""
                )
            ),
            canonical.spec.owner_player,
            f"mission:{canonical.spec.id}:staged",
        )
        return canonical

    def handle_event(self, event: BridgeEvent) -> None:
        if event.type not in MISSION_EVENT_TYPES:
            return
        mission_id = str(event.payload.get("mission_id", ""))
        if not mission_id:
            return
        if event.type == "mission_architecture_requested":
            architecture = str(event.payload.get("architecture", "auto"))
            self.revise_architecture(mission_id, architecture)
            return
        self.advance_mission(mission_id, reconsider=True)

    def revise_architecture(
        self,
        mission_id: str,
        requested: FactoryArchitecture | str,
    ) -> MissionState:
        requested_architecture = (
            requested
            if isinstance(requested, FactoryArchitecture)
            else FactoryArchitecture(str(requested))
        )
        missions = {mission.spec.id: mission for mission in self.bridge.missions()}
        mission = missions.get(mission_id)
        if mission is None:
            raise MissionEngineError(f"mission not found: {mission_id}")
        if mission.envelope.envelope_schema < 2:
            raise MissionEngineError(
                "architecture revisions require a schema-2 campaign"
            )
        if mission.grant is not None:
            raise MissionEngineError(
                "an approved architecture is immutable; cancel the grant first"
            )
        selected = self._select_architecture_quote(
            mission.architecture_quotes,
            requested_architecture,
        )
        related_ids = {mission_id}
        if mission.spec.linked_military_mission_id:
            related_ids.add(mission.spec.linked_military_mission_id)
        parent = str(mission.spec.constraints.get("parent_mission_id", ""))
        if parent:
            related_ids.add(parent)
        profile = self._campaign_profile(mission)
        canonical: MissionState | None = None
        for related_id in sorted(related_ids):
            related = missions.get(related_id)
            if related is None or related.grant is not None:
                continue
            constraints = {
                **related.spec.constraints,
                "requested_architecture": requested_architecture.value,
            }
            revised = replace(
                related,
                spec=replace(
                    related.spec,
                    architecture=selected,
                    constraints=constraints,
                ),
                envelope=replace(
                    related.envelope,
                    architecture=selected,
                ),
                module_instances=(),
                revision=related.revision + 1,
                status=MissionStatus.DRAFTED,
                blocker="",
            )
            response = self._stage_mission(
                revised,
                catalog_profile=profile,
                module_templates=default_module_templates(),
            )
            staged = MissionState.from_dict(
                dict(response.get("mission") or revised.to_dict())
            )
            if related_id == mission_id:
                canonical = staged
            if self.state_store:
                self.state_store.save_architecture_quotes(
                    staged.spec.id,
                    staged.capability_fingerprint,
                    staged.architecture_quotes,
                )
        if canonical is None:
            raise MissionEngineError("no unapproved campaign mission could be revised")
        self._say(
            (
                f"Mission {canonical.spec.id} now uses "
                f"{canonical.spec.architecture.value}; its envelope hash changed "
                "and requires approval."
            ),
            canonical.spec.owner_player,
            (
                f"mission:{canonical.spec.id}:architecture:"
                f"{canonical.revision}:{canonical.spec.architecture.value}"
            ),
        )
        return canonical

    def continue_active_missions(self) -> list[MissionState]:
        changed: list[MissionState] = []
        for mission in self.bridge.missions():
            if mission.status not in {
                MissionStatus.ACTIVE,
                MissionStatus.PAUSED_STRATEGY,
            }:
                continue
            advanced = self.advance_mission(mission.spec.id)
            if advanced is not None:
                changed.append(advanced)
        return changed

    def advance_mission(
        self,
        mission_id: str,
        *,
        reconsider: bool = False,
    ) -> MissionState | None:
        response = self.bridge.mission_step(mission_id)
        raw = response.get("mission")
        if not isinstance(raw, dict):
            return None
        mission = MissionState.from_dict(raw)
        if mission.status == MissionStatus.PAUSED_STRATEGY:
            mission = self._resolve_strategy(mission, reconsider=reconsider)
        self._remember(
            mission,
            mission.blocker or f"Mission status is {mission.status.value}.",
        )
        return mission

    def _resolve_strategy(
        self,
        mission: MissionState,
        *,
        reconsider: bool,
    ) -> MissionState:
        stage = next(
            (value for value in mission.stages if value.id == mission.current_stage_id),
            None,
        )
        if stage is None:
            return mission
        capabilities = self.bridge.capabilities(mission.spec.force)
        technologies = tuple(self.bridge.technologies(mission.spec.force))
        try:
            if stage.kind == "research":
                research_plan = self.strategist.research_plan(
                    mission,
                    stage,
                    capabilities,
                    technologies,
                )
                self.bridge.queue_research(
                    mission.spec.id,
                    stage.id,
                    research_plan,
                    capabilities.fingerprint,
                )
                return self._canonical_mission(mission.spec.id)
            return self._compile_construction(
                mission,
                stage,
                capabilities,
                technologies,
                reconsider=reconsider,
            )
        except (
            MissionEngineError,
            ResearchPlanError,
            MissingInputError,
            ValueError,
        ) as exc:
            failed = replace(mission, blocker=str(exc))
            self._say(
                (
                    f"Mission {mission.spec.id} is paused at {stage.id}: {exc}. "
                    "Compiled work, monitoring, status, and cancellation remain available."
                ),
                mission.spec.owner_player,
                (
                    f"mission:{mission.spec.id}:{stage.id}:strategy:"
                    f"{capabilities.fingerprint}:{type(exc).__name__}"
                ),
            )
            self._remember(failed, str(exc), {"stage_id": stage.id})
            return failed

    def _compile_construction(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
        *,
        reconsider: bool = False,
    ) -> MissionState:
        sketch = (
            self._catalog_plan_sketch(
                mission,
                stage,
                capabilities,
                technologies,
            )
            if stage.kind == "catalog"
            else self.strategist.plan_sketch(
                mission,
                stage,
                capabilities,
                technologies,
            )
        )
        sketch = self._prefer_existing_supply_stock(
            mission,
            stage,
            sketch,
        )
        repair = getattr(self.strategist, "repair_plan_sketch", None)
        maximum_repairs = 3
        for attempt in range(maximum_repairs + 1):
            try:
                return self._compile_construction_once(
                    mission,
                    stage,
                    capabilities,
                    technologies,
                    sketch,
                    reconsider=reconsider,
                )
            except TopologyValidationError as exc:
                if (
                    attempt >= maximum_repairs
                    or sketch.sketch_schema < 2
                    or not callable(repair)
                ):
                    raise
                sketch = repair(
                    mission,
                    stage,
                    capabilities,
                    technologies,
                    sketch,
                    exc.issues,
                    attempt + 1,
                )
        raise MissionStrategyRequired(
            "topology repair stopped without a compilable proposal"
        )

    def _prefer_existing_supply_stock(
        self,
        mission: MissionState,
        stage: MissionStage,
        sketch: PlanSketch,
    ) -> PlanSketch:
        verification = stage.verification
        if not (
            verification.get("register_supply")
            and verification.get("batch_production")
        ):
            return sketch
        target_item = str(verification.get("target_item", ""))
        if not target_item:
            return sketch
        minimum_count = max(
            1,
            int(
                verification.get(
                    "minimum_supply_count",
                    math.ceil(
                        float(
                            verification.get(
                                "target_rate_per_minute",
                                0,
                            )
                        )
                    ),
                )
            ),
        )
        snapshot_reader = getattr(self.bridge, "snapshot", None)
        if not callable(snapshot_reader):
            return sketch
        snapshot = snapshot_reader()
        approved_surfaces = set(mission.envelope.approved_surfaces)
        stocked = sum(
            int((chest.get("inventory") or {}).get(target_item, 0))
            for chest in snapshot.supply_chests.get(
                mission.spec.force,
                [],
            )
            if str(chest.get("surface", "")) in approved_surfaces
        )
        if stocked < minimum_count:
            return sketch
        return replace(
            sketch,
            id=f"{sketch.id}:stocked:{target_item}:{minimum_count}",
            blocks=(),
            logistics_modes=("managed-chest",),
            strategy_preferences={
                **sketch.strategy_preferences,
                "domain": "supply-stock",
                "target_item": target_item,
                "minimum_count": minimum_count,
                "observed_count": stocked,
            },
            acceptance_metrics={target_item: float(minimum_count)},
            sketch_schema=max(2, sketch.sketch_schema),
        )

    def _catalog_plan_sketch(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> PlanSketch:
        if mission.catalog_ledger is None:
            raise MissionStrategyRequired(
                "catalog stage has no authoritative stock ledger"
            )
        catalog_payload = self.bridge.prototype_catalog(mission.spec.force)
        legacy = LegacyCatalog.load().bind_runtime(
            catalog_payload,
            technologies,
        )
        batches = legacy.pending_batches(
            mission.catalog_ledger,
            limit=100,
        )
        if not batches:
            raise MissionStrategyRequired(
                "catalog ledger has no pending deterministic batch"
            )
        enabled_recipes = {
            str(recipe.get("name", ""))
            for recipe in catalog_payload.get("recipes", [])
            if recipe.get("enabled", False)
        }
        batch = next(
            (value for value in batches if value.recipe in enabled_recipes),
            None,
        )
        if batch is None:
            names = ", ".join(value.recipe for value in batches[:5])
            raise MissionStrategyRequired(
                "catalog batches are waiting on currently locked recipes: " + names
            )
        if batch.mechanic_family not in {
            "fixed-recipe",
            "fluid-recipe",
            "catalyst",
            "centrifuging",
            "smelting",
        }:
            raise MissionStrategyRequired(
                f"catalog target {batch.item} requires the unimplemented "
                f"{batch.mechanic_family} capability family"
            )
        recipe_payload = next(
            (
                recipe
                for recipe in catalog_payload.get("recipes", [])
                if str(recipe.get("name", "")) == batch.recipe
            ),
            None,
        )
        if recipe_payload is None:
            raise MissionStrategyRequired(
                f"catalog recipe {batch.recipe} is missing from the live catalog"
            )
        product_names = tuple(
            sorted(
                {
                    str(product.get("name", ""))
                    for product in recipe_payload.get("products", [])
                    if str(product.get("type", "item")) == "item"
                    and str(product.get("name", ""))
                    and float(product.get("probability", 1) or 0) > 0
                }
            )
        )
        production_item = batch.item
        if production_item not in product_names:
            if len(product_names) != 1 or not batch.behavior_check:
                raise MissionStrategyRequired(
                    f"catalog recipe {batch.recipe} does not produce "
                    f"{batch.item}: {', '.join(product_names) or 'no item output'}"
                )
            production_item = product_names[0]
        desired_rate = self._catalog_desired_rate(
            batch.amount,
            recipe_payload,
        )
        source_snapshot = self._catalog_source_snapshot(mission)
        target_rate, window_ticks = self._catalog_batch_throughput(
            PrototypeCatalog.from_dict(catalog_payload),
            production_item,
            desired_rate,
            batch.amount,
            source_snapshot.input_endpoints,
            source_snapshot.fluid_endpoints,
        )
        zone_id = str(mission.envelope.expansion_zones[0].get("id", ""))
        planner_domain = (
            "smelting"
            if batch.mechanic_family == "smelting"
            else GenericProductionCompiler.id
        )
        block = TopologyBlock(
            id=f"{stage.id}-{production_item}",
            capability=planner_domain,
            objective=(f"Manufacture {batch.amount} {batch.item} into managed stock."),
            recipe=batch.recipe,
            target_item=production_item,
            target_rate_per_minute=target_rate,
            zone_id=zone_id,
            outputs=(
                {
                    "material_kind": "item",
                    "material_name": production_item,
                    "rate_per_minute": target_rate,
                },
            ),
            strategy_preferences={
                "buffer_kind": "managed-chest",
                "batch_amount": batch.amount,
            },
        )
        return PlanSketch(
            id=(
                f"{mission.spec.id}-{stage.id}-{batch.item}-{capabilities.fingerprint}"
            ),
            mission_id=mission.spec.id,
            stage_id=stage.id,
            objective=block.objective,
            surfaces=mission.envelope.approved_surfaces,
            zones=({"id": zone_id},),
            blocks=(block.to_dict(),),
            logistics_modes=(
                "belt",
                "underground-belt",
                "pipe",
                "underground-pipe",
                "managed-chest",
            ),
            strategy_preferences={
                "domain": planner_domain,
                "target_item": production_item,
                "target_rate_per_minute": target_rate,
                "catalog_target_ids": (batch.catalog_id,),
                "catalog_item": production_item,
                "catalog_recipe": batch.recipe,
                "catalog_amount": batch.amount,
                "catalog_behavior_check": batch.behavior_check,
                "catalog_behavior_item": batch.item,
                "catalog_mechanic_family": batch.mechanic_family,
                "batch_production": True,
                "catalog_window_ticks": window_ticks,
            },
            acceptance_metrics={production_item: target_rate * 0.9},
            capability_fingerprint=capabilities.fingerprint,
            sketch_schema=2,
        )

    @staticmethod
    def _catalog_desired_rate(
        batch_amount: int,
        recipe_payload: dict[str, Any],
    ) -> float:
        desired_rate = max(1.0, math.ceil(batch_amount / 2))
        solid_ingredients = tuple(
            ingredient
            for ingredient in recipe_payload.get("ingredients", [])
            if str(ingredient.get("type", "item")) == "item"
        )
        if len(solid_ingredients) > 5:
            radial_cell_limit = min(
                120.0 / float(ingredient.get("amount", 1) or 1)
                for ingredient in solid_ingredients
            )
            desired_rate = min(desired_rate, radial_cell_limit)
        return desired_rate

    def _compile_construction_once(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
        sketch: PlanSketch,
        *,
        reconsider: bool = False,
    ) -> MissionState:
        previous_candidate: StrategyCandidate | None = None
        if self.state_store:
            previous_sketch = self.state_store.latest_plan_sketch(
                mission.spec.id,
                stage.id,
            )
            if previous_sketch is not None:
                previous_candidates = self.state_store.strategy_candidates(
                    previous_sketch.id
                )
                previous_candidate = next(
                    (
                        value
                        for value in previous_candidates
                        if value.id == stage.strategy_id and value.supported
                    ),
                    next(
                        (value for value in previous_candidates if value.supported),
                        None,
                    ),
                )
        if self.state_store:
            self.state_store.save_plan_sketch(sketch)
        catalog_payload = self.bridge.prototype_catalog(mission.spec.force)
        catalog = PrototypeCatalog.from_dict(catalog_payload)
        planner_stage = stage
        if stage.kind == "catalog":
            target_item = str(
                sketch.strategy_preferences.get("catalog_item", "")
            )
            target_rate = float(
                sketch.strategy_preferences.get(
                    "target_rate_per_minute",
                    0,
                )
            )
            planner_stage = replace(
                stage,
                verification={
                    **stage.verification,
                    "batch_production": True,
                    **(
                        {"output_rates": {target_item: target_rate}}
                        if str(
                            sketch.strategy_preferences.get(
                                "catalog_mechanic_family",
                                "",
                            )
                        )
                        == "smelting"
                        and target_item
                        and target_rate > 0
                        else {}
                    ),
                },
            )
        snapshot = self._planning_snapshot(
            mission,
            sketch=sketch,
            catalog=catalog,
        )
        if stage.kind == "catalog":
            target_item = str(
                sketch.strategy_preferences.get("catalog_item", "")
            )
            snapshot = replace(
                snapshot,
                input_endpoints=[
                    value
                    for value in snapshot.input_endpoints
                    if str(value.get("item", "")) != target_item
                ],
            )
        adapter = SolidAssemblyCapabilityPlanner(
            mission,
            planner_stage,
            snapshot,
            catalog,
            self.planner,
        )
        generic_adapter = GenericProductionCapabilityPlanner(
            mission,
            planner_stage,
            snapshot,
            catalog,
            self.planner,
            catalog_payload,
        )
        registry = PlannerRegistry(
            (
                ObservationCapabilityPlanner(mission, planner_stage, snapshot),
                FishGatheringCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                MiningCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                UraniumProcessingCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                    self.planner,
                ),
                ResearchTriggerCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                SmeltingCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                FluidChemistryCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                SulfuricElectronicsCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                WaterFedAssemblyCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                AdvancedOilComponentsCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                RocketPropellantCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                RocketConstructionCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                ScienceLabCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                RocketLaunchCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                RailOutpostCapabilityPlanner(
                    mission,
                    planner_stage,
                    snapshot,
                    catalog,
                ),
                generic_adapter,
                adapter,
            )
        )
        candidates = registry.quote_candidates(
            sketch,
            capabilities,
            mission.envelope,
            mission,
        )
        if self.state_store:
            self.state_store.save_strategy_candidates(sketch.id, candidates)
        selected = _select_strategy_candidate(
            candidates,
            previous_candidate,
            reconsider=reconsider,
        )
        if selected is None:
            domain = str(stage.verification.get("domain", stage.kind))
            domain_prefix = f"domain {domain} "
            relevant = tuple(
                candidate
                for candidate in candidates
                if not any(
                    reason.startswith(domain_prefix) and " is not " in reason
                    for reason in candidate.reasons
                )
            )
            reasons = tuple(
                reason
                for candidate in (relevant or candidates)
                for reason in candidate.reasons
            )
            self._save_planning_failure(
                mission,
                stage,
                sketch,
                snapshot,
                capabilities,
                technologies,
                catalog_payload,
                reasons,
            )
            raise TopologyValidationError(
                (
                    ValidationIssue(
                        "unsupported_topology",
                        reason,
                        repair_options=(
                            "inspect_capabilities",
                            "inspect_material_sources",
                            "revise_topology",
                        ),
                    )
                    for reason in (
                        reasons
                        or (
                            "no capability planner supports stage domain "
                            f"{stage.verification.get('domain', stage.kind)}",
                        )
                    )
                )
            )
        plan = registry.compile(
            selected.planner_id,
            sketch,
            capabilities,
            mission.envelope,
            mission,
        )
        plan = _bind_explicit_power_connections(
            plan,
            catalog,
            snapshot.site_context or {},
        )
        catalog_window_ticks = int(
            sketch.strategy_preferences.get("catalog_window_ticks", 0)
        )
        if catalog_window_ticks > 0 and plan.verification is not None:
            warmup_ticks = max(0, int(plan.verification.warmup_ticks))
            plan = replace(
                plan,
                verification=replace(
                    plan.verification,
                    window_ticks=catalog_window_ticks,
                    deadline_ticks=max(
                        int(plan.verification.deadline_ticks),
                        warmup_ticks + catalog_window_ticks + 7200,
                    ),
                ),
            )
        catalog_target_ids = tuple(
            str(value)
            for value in sketch.strategy_preferences.get(
                "catalog_target_ids",
                (),
            )
        )
        if catalog_target_ids:
            namespace = "-".join(
                value.replace("_", "-").replace(" ", "-")
                for value in catalog_target_ids
            )
            plan = replace(
                plan,
                plan_id=f"{plan.plan_id}-{namespace}",
                actions=tuple(
                    replace(
                        action,
                        idempotency_key=(
                            f"{mission.spec.id}:{stage.id}:catalog:"
                            f"{namespace}:{action.id}"
                        ),
                    )
                    for action in plan.actions
                ),
            )
        mission_quote = {
            **plan.mission_quote,
            "strategy_id": selected.id,
            "capability_fingerprint": capabilities.fingerprint,
        }
        if "gathering" in mission.envelope.allowed_actions:
            natural_clearances = _planned_natural_clearances(
                plan,
                snapshot.site_context or {},
                catalog,
            )
            if natural_clearances:
                mission_quote["natural_clearances"] = list(
                    natural_clearances
                )
        if mission.envelope.envelope_schema >= 2:
            zone = next(
                (
                    value
                    for value in mission.envelope.expansion_zones
                    if str(value.get("id", ""))
                    == str((sketch.zones or ({},))[0].get("id", ""))
                ),
                mission.envelope.expansion_zones[0],
            )
            module_instances = FactoryArchitecturePlanner().place_modules(
                mission.spec.id,
                stage.id,
                mission.spec.architecture,
                sketch.blocks,
                zone,
                slot_offset=len(mission.module_instances),
            )
            mission_quote.update(
                {
                    "architecture": mission.spec.architecture.value,
                    "catalog_profile_hash": (mission.spec.catalog_profile_hash),
                    "stock_targets_hash": (mission.envelope.stock_targets_hash),
                    "module_instances": [
                        instance.to_dict() for instance in module_instances
                    ],
                }
            )
            catalog_targets = catalog_target_ids
            if catalog_targets:
                catalog_item = str(
                    sketch.strategy_preferences.get("catalog_item", "")
                )
                mission_quote["catalog_targets"] = list(catalog_targets)
                mission_quote["catalog_item"] = catalog_item
                mission_quote["catalog_amount"] = int(
                    sketch.strategy_preferences.get("catalog_amount", 0)
                )
                final_action_ids = {
                    action_id
                    for block in plan.production_blocks
                    if block.recipe == catalog_item
                    for action_id in block.action_ids
                }
                mission_quote["catalog_output_buffers"] = [
                    {
                        "entity": str(action.payload.get("entity", "")),
                        "position": dict(action.payload.get("position") or {}),
                    }
                    for action in plan.actions
                    if action.type == "build"
                    and action.payload.get("position")
                    and (
                        action.id in final_action_ids
                        or str(action.payload.get("block_id", "")).startswith(
                            f"smelting-{catalog_item}-buffer-"
                        )
                    )
                    and (
                        catalog.entities.get(
                            str(action.payload.get("entity", ""))
                        )
                        is not None
                    )
                    and catalog.entities[
                        str(action.payload.get("entity", ""))
                    ].type
                    in {
                        "container",
                        "logistic-container",
                        "linked-container",
                    }
                ]
                if not mission_quote["catalog_output_buffers"]:
                    raise MissionStrategyRequired(
                        f"catalog target {catalog_item} has no managed output buffer"
                    )
                behavior_check = str(
                    sketch.strategy_preferences.get(
                        "catalog_behavior_check",
                        "",
                    )
                )
                if behavior_check:
                    mission_quote["catalog_behavior_check"] = behavior_check
                    mission_quote["catalog_behavior_item"] = str(
                        sketch.strategy_preferences.get(
                            "catalog_behavior_item",
                            catalog_item,
                        )
                    )
            if str(stage.verification.get("domain", "")) == "rail-deliveries":
                rail_network = self._rail_network_for_plan(
                    mission,
                    stage,
                    snapshot,
                    plan,
                    catalog_payload,
                )
                mission_quote["rail_network"] = rail_network.to_dict()
        plan = replace(
            plan,
            mission_quote=mission_quote,
        )
        try:
            blueprint_ir = PlanBlueprintCompiler().compile(
                plan,
                catalog,
                capability_fingerprint=capabilities.fingerprint,
                available_entities=(
                    *capabilities.entities,
                    *capabilities.machines,
                ),
                available_recipes=capabilities.recipes,
            )
        except BlueprintIRError as exc:
            raise TopologyValidationError(
                (
                    ValidationIssue(
                        "blueprint_ir_validation_failed",
                        str(exc),
                        repair_options=(
                            "choose_another_zone",
                            "revise_logistics",
                            "reduce_rate",
                        ),
                    ),
                )
            ) from exc
        ir_bounds = blueprint_ir.bounds
        plan = replace(
            plan,
            mission_quote={
                **plan.mission_quote,
                "blueprint_ir": {
                    "schema": blueprint_ir.ir_schema,
                    "fingerprint": blueprint_ir.fingerprint,
                    "entity_count": len(blueprint_ir.entities),
                    "tile_count": len(blueprint_ir.tiles),
                    "bounds": (
                        ir_bounds.to_dict() if ir_bounds is not None else None
                    ),
                    "backend": "native",
                    "factorio_authoritative": True,
                },
            },
        )
        validation = self.bridge.validate_plan(plan)
        if validation.get("status") == "blocked":
            raise TopologyValidationError(
                ValidationIssue(
                    "factorio_validation_failed",
                    str(value),
                    repair_options=(
                        "choose_another_zone",
                        "reduce_rate",
                        "revise_logistics",
                    ),
                )
                for value in (
                    validation.get("errors")
                    or ("Factorio rejected the compiled plan.",)
                )
            )
        response = self.bridge.stage_plan(plan)
        if str(response.get("status", "")) != "approved":
            raise MissionEngineError(
                "the compiled subplan did not fit the approved mission envelope"
            )
        if self.state_store:
            self.state_store.save_plan(plan)
        self._say(
            (
                f"Mission stage {stage.id} compiled as {plan.plan_id} and was "
                "automatically granted because it fits the approved envelope."
            ),
            mission.spec.owner_player,
            f"mission:{mission.spec.id}:{stage.id}:compiled:{plan.revision_hash}",
        )
        return self._canonical_mission(mission.spec.id)

    def _catalog_source_snapshot(
        self,
        mission: MissionState,
    ) -> WorldSnapshot:
        snapshot_reader = getattr(self.bridge, "snapshot", None)
        snapshot = (
            snapshot_reader()
            if callable(snapshot_reader)
            else WorldSnapshot(
                tick=0,
                players=[],
                surfaces=list(mission.envelope.approved_surfaces),
            )
        )
        surface = mission.envelope.approved_surfaces[0]
        inputs_reader = getattr(self.bridge, "inputs", None)
        fluid_inputs_reader = getattr(self.bridge, "fluid_inputs", None)
        item_endpoints = (
            [
                {
                    **value.to_dict(),
                    "allocated_rate_per_minute": (
                        value.allocated_rate_per_minute
                    ),
                    "available_rate_per_minute": (
                        value.available_rate_per_minute
                    ),
                    "egress_available": value.egress_available,
                }
                for value in inputs_reader(
                    mission.spec.force,
                    surface,
                    mission.spec.owner_player,
                )
            ]
            if callable(inputs_reader)
            else snapshot.input_endpoints
        )
        fluid_endpoints = (
            [
                {
                    **value.to_dict(),
                    "allocated_rate_per_minute": (
                        value.allocated_rate_per_minute
                    ),
                    "available_rate_per_minute": (
                        value.available_rate_per_minute
                    ),
                }
                for value in fluid_inputs_reader(
                    mission.spec.force,
                    surface,
                    mission.spec.owner_player,
                )
            ]
            if callable(fluid_inputs_reader)
            else snapshot.fluid_endpoints
        )
        return replace(
            snapshot,
            input_endpoints=item_endpoints,
            fluid_endpoints=fluid_endpoints,
        )

    @staticmethod
    def _catalog_batch_throughput(
        catalog: PrototypeCatalog,
        target_item: str,
        desired_rate: float,
        batch_amount: int,
        item_endpoints: Iterable[dict[str, Any] | InputEndpoint],
        fluid_endpoints: Iterable[dict[str, Any] | FluidEndpoint],
    ) -> tuple[float, int]:
        items = tuple(
            value
            if isinstance(value, InputEndpoint)
            else InputEndpoint.from_dict(value)
            for value in item_endpoints
        )
        fluids = tuple(
            value
            if isinstance(value, FluidEndpoint)
            else FluidEndpoint.from_dict(value)
            for value in fluid_endpoints
        )
        item_terminals = {
            endpoint.item
            for endpoint in items
            if endpoint.item != target_item
        }
        fluid_terminals = {
            endpoint.fluid for endpoint in fluids
        }
        try:
            graph = GenericProductionCompiler(catalog, None).graph(
                target_item,
                1.0,
                "nauvis",
                item_terminals=item_terminals,
                fluid_terminals=fluid_terminals,
            )
        except ValueError as exc:
            raise MissionStrategyRequired(str(exc)) from exc
        limits = [float(desired_rate)]
        missing: list[str] = []
        for item, per_output_rate in graph.item_requirements.items():
            available = sum(
                endpoint.available_rate
                for endpoint in items
                if endpoint.item == item
            )
            if available <= 0:
                missing.append(f"item {item}")
            elif per_output_rate > 0:
                limits.append(available / per_output_rate)
        for fluid, per_output_rate in graph.fluid_requirements.items():
            available = sum(
                endpoint.available_rate
                for endpoint in fluids
                if endpoint.fluid == fluid
            )
            if available <= 0:
                missing.append(f"fluid {fluid}")
            elif per_output_rate > 0:
                limits.append(available / per_output_rate)
        if missing:
            raise MissionStrategyRequired(
                "catalog batch has no available registered source for "
                + ", ".join(sorted(missing))
            )
        target_rate = min(limits)
        if target_rate <= 1e-6:
            raise MissionStrategyRequired(
                f"catalog batch throughput for {target_item} is zero"
            )
        minimum_rate = target_rate * 0.9
        production_ticks = math.ceil(
            max(1, int(batch_amount))
            / minimum_rate
            * 3600
            * 1.05
        )
        return round(target_rate, 6), max(7200, production_ticks)

    @staticmethod
    def _rail_network_for_plan(
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        plan: PlanRevision,
        catalog: dict[str, Any],
    ):
        stack_sizes = {
            str(value.get("name", "")): max(
                1,
                int(value.get("stack_size", 1)),
            )
            for value in catalog.get("items", [])
            if value.get("name")
        }
        patches = {
            str(value.get("name", "")): dict(value)
            for value in (snapshot.site_context or {}).get(
                "resource_patches",
                [],
            )
            if value.get("name")
        }
        requests: list[RailServiceRequest] = []
        for item, rate in sorted(
            (stage.verification.get("output_rates") or {}).items()
        ):
            patch = patches.get(str(item), {})
            patch_position = Position.from_dict(
                patch.get("position") or patch.get("center")
            )
            route_distance = max(
                257.0,
                math.hypot(
                    patch_position.x - plan.anchor.x,
                    patch_position.y - plan.anchor.y,
                ),
            )
            round_trip_minutes = max(
                1.0,
                route_distance * 2 / 600.0 + 0.5,
            )
            requests.append(
                RailServiceRequest(
                    id=(f"{mission.spec.id}:{stage.id}:{str(item)}-service"),
                    material_kind=("fluid" if str(item) == "crude-oil" else "item"),
                    material_name=str(item),
                    source_id=f"resource:{item}",
                    target_id=f"factory:{item}",
                    target_rate_per_minute=float(rate),
                    route_distance_tiles=route_distance,
                    round_trip_minutes=round_trip_minutes,
                    stack_size=stack_sizes.get(str(item), 1),
                    force_rail=True,
                )
            )
        return RailNetworkPlanner().build_network(
            network_id=f"{mission.spec.id}:{stage.id}:network",
            mission_id=mission.spec.id,
            force=mission.spec.force,
            surface=plan.goal.surface,
            architecture=mission.spec.architecture,
            requests=requests,
        )

    def _save_planning_failure(
        self,
        mission: MissionState,
        stage: MissionStage,
        sketch: PlanSketch,
        snapshot: WorldSnapshot,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
        catalog: dict[str, Any],
        reasons: tuple[str, ...],
    ) -> None:
        if self.state_store is None:
            return
        self.state_store.save_observation(
            Observation(
                category="mission-planning-failure",
                tick=snapshot.tick,
                force=mission.spec.force,
                surface=mission.envelope.approved_surfaces[0],
                player_index=mission.spec.owner_player,
                data={
                    "mission_id": mission.spec.id,
                    "stage_id": stage.id,
                    "mission": mission.to_dict(),
                    "sketch": sketch.to_dict(),
                    "capabilities": capabilities.to_dict(),
                    "technologies": [
                        technology.to_dict() for technology in technologies
                    ],
                    "catalog": catalog,
                    "snapshot": {
                        "tick": snapshot.tick,
                        "players": [
                            {
                                "index": player.index,
                                "name": player.name,
                                "force": player.force,
                                "surface": player.surface,
                                "position": player.position.to_dict(),
                                "inventory": dict(player.inventory),
                                "pollution": player.pollution,
                                "nearby_entities": dict(player.nearby_entities),
                                "nearby_enemies": dict(player.nearby_enemies),
                            }
                            for player in snapshot.players
                        ],
                        "forces": dict(snapshot.forces),
                        "surfaces": list(snapshot.surfaces),
                        "planets": list(snapshot.planets),
                        "paused": snapshot.paused,
                        "tasks": list(snapshot.tasks),
                        "supply_chests": dict(snapshot.supply_chests),
                        "workers": dict(snapshot.workers),
                        "production": dict(snapshot.production),
                        "fluids": dict(snapshot.fluids),
                        "power": dict(snapshot.power),
                        "logistics": dict(snapshot.logistics),
                        "machine_status": dict(snapshot.machine_status),
                        "platforms": list(snapshot.platforms),
                        "input_endpoints": list(snapshot.input_endpoints),
                        "fluid_endpoints": list(snapshot.fluid_endpoints),
                        "site_context": dict(snapshot.site_context),
                    },
                    "reasons": list(reasons),
                },
            )
        )

    def _planning_snapshot(
        self,
        mission: MissionState,
        *,
        sketch: PlanSketch | None = None,
        catalog: PrototypeCatalog | None = None,
    ) -> WorldSnapshot:
        snapshot = self.bridge.snapshot()
        surface = mission.envelope.approved_surfaces[0]
        player = next(
            (
                value
                for value in snapshot.players
                if value.index == mission.spec.owner_player
            ),
            None,
        )
        survey_center = player.position if player is not None else Position(0, 0)
        survey_radius = 256
        explicit_center = mission.spec.constraints.get(
            "planning_center",
        )
        has_explicit_center = isinstance(explicit_center, dict)
        if has_explicit_center:
            survey_center = Position.from_dict(explicit_center)
        zone = next(
            (
                value
                for value in mission.envelope.expansion_zones
                if str(value.get("surface", surface)) == surface
            ),
            None,
        )
        zone_bounds: dict[str, Any] = {}
        if zone is not None and not has_explicit_center:
            bounds = dict(zone.get("area") or zone)
            zone_bounds = bounds
            try:
                left = float(bounds["left_top_x"])
                top = float(bounds["left_top_y"])
                right = float(bounds["right_bottom_x"])
                bottom = float(bounds["right_bottom_y"])
                if right <= left or bottom <= top:
                    raise ValueError("mission zone has non-positive area")
                survey_center = Position(
                    (left + right) / 2,
                    (top + bottom) / 2,
                )
                survey_radius = max(
                    16,
                    min(
                        256,
                        math.ceil(max(right - left, bottom - top) / 2),
                    ),
                )
            except (KeyError, TypeError, ValueError):
                pass
        elif zone is not None:
            zone_bounds = dict(zone.get("area") or zone)
        inputs_reader = getattr(self.bridge, "inputs", None)
        fluid_inputs_reader = getattr(self.bridge, "fluid_inputs", None)
        site_reader = getattr(self.bridge, "site_context", None)
        endpoints = (
            [
                {
                    **value.to_dict(),
                    "allocated_rate_per_minute": (value.allocated_rate_per_minute),
                    "available_rate_per_minute": (value.available_rate_per_minute),
                    "egress_available": value.egress_available,
                }
                for value in inputs_reader(
                    mission.spec.force,
                    surface,
                    mission.spec.owner_player,
                )
            ]
            if callable(inputs_reader)
            else snapshot.input_endpoints
        )
        fluid_endpoints = (
            [
                {
                    **value.to_dict(),
                    "allocated_rate_per_minute": (value.allocated_rate_per_minute),
                    "available_rate_per_minute": (value.available_rate_per_minute),
                }
                for value in fluid_inputs_reader(
                    mission.spec.force,
                    surface,
                    mission.spec.owner_player,
                )
            ]
            if callable(fluid_inputs_reader)
            else snapshot.fluid_endpoints
        )
        if sketch is not None and catalog is not None:
            sketch_domain = str(
                sketch.strategy_preferences.get("domain", "")
            )
            if (
                mission.spec.constraints.get("mission_kind")
                == "legacy_catalog_campaign"
                and sketch_domain
                in {
                    "resource-discovery",
                    "mining",
                    "rail-deliveries",
                    "smelting",
                }
            ):
                # Resource, rail, and smelting layouts can extend beyond the
                # outermost sampled entity. Survey their routing margin as well.
                survey_radius = max(survey_radius, 384)
            target = str(
                sketch.strategy_preferences.get("target_item", "")
            )
            target_rate = float(
                sketch.strategy_preferences.get(
                    "target_rate_per_minute",
                    sketch.acceptance_metrics.get(target, 60),
                )
            )
            terminals = {
                str(value.get("item", ""))
                for value in endpoints
                if value.get("item")
                and str(value.get("item", "")) != target
            }
            requirements_builder = getattr(
                self.planner,
                "_external_requirements",
                None,
            )
            try:
                requirements = (
                    requirements_builder(
                        catalog,
                        target,
                        target_rate,
                        terminal_items=terminals,
                    )
                    if target and callable(requirements_builder)
                    else {}
                )
            except ValueError:
                requirements = {}
            if (
                str(sketch.strategy_preferences.get("domain", ""))
                == "science-labs"
            ):
                requirements = {
                    str(item): 1.0
                    for item in sketch.strategy_preferences.get(
                        "science_items",
                        (),
                    )
                    if str(item)
                }
            relevant_sources = [
                Position.from_dict(value.get("position"))
                for value in endpoints
                if str(value.get("item", "")) in requirements
                and (
                    sketch_domain == "science-labs"
                    or float(
                        value.get("available_rate_per_minute", -1)
                    )
                    != 0
                )
            ]
            if relevant_sources:
                if (
                    mission.spec.constraints.get("mission_kind")
                    == "legacy_catalog_campaign"
                ):
                    survey_radius = max(survey_radius, 384)
                minimum_source_x = min(
                    value.x for value in relevant_sources
                )
                maximum_source_x = max(
                    value.x for value in relevant_sources
                )
                source_span = maximum_source_x - minimum_source_x
                required_radius = math.ceil(
                    ((source_span + 304) / 2) / 32
                ) * 32
                survey_radius = min(
                    384,
                    max(survey_radius, required_radius),
                )
                minimum_source_y = min(
                    value.y for value in relevant_sources
                )
                maximum_source_y = max(
                    value.y for value in relevant_sources
                )
                if survey_radius > 256:
                    source_center_x = (
                        minimum_source_x + survey_radius - 32
                    )
                    source_y = (
                        maximum_source_y - survey_radius + 32
                    )
                else:
                    source_center_x = (
                        minimum_source_x
                        + maximum_source_x
                        + 144
                    ) / 2
                    source_y = (
                        minimum_source_y + maximum_source_y
                    ) / 2
                survey_center = Position(
                    math.floor(source_center_x / 32) * 32,
                    math.floor((source_y + 16) / 32) * 32,
                )
                try:
                    left = float(zone_bounds["left_top_x"])
                    top = float(zone_bounds["left_top_y"])
                    right = float(zone_bounds["right_bottom_x"])
                    bottom = float(zone_bounds["right_bottom_y"])
                    survey_center = Position(
                        min(
                            right - survey_radius,
                            max(left + survey_radius, survey_center.x),
                        ),
                        min(
                            bottom - survey_radius,
                            max(top + survey_radius, survey_center.y),
                        ),
                    )
                except (KeyError, TypeError, ValueError):
                    pass
            if (
                mission.spec.constraints.get("mission_kind")
                == "legacy_catalog_campaign"
                and sketch_domain == "rail-deliveries"
                and has_explicit_center
            ):
                # The campaign's early mining stages consume the local survey
                # window. Shift the rail survey north while retaining the depot
                # and unloading district inside the same bounded snapshot.
                survey_center = Position(
                    survey_center.x,
                    survey_center.y - min(256, survey_radius),
                )
                try:
                    left = float(zone_bounds["left_top_x"])
                    top = float(zone_bounds["left_top_y"])
                    right = float(zone_bounds["right_bottom_x"])
                    bottom = float(zone_bounds["right_bottom_y"])
                    survey_center = Position(
                        min(
                            right - survey_radius,
                            max(left + survey_radius, survey_center.x),
                        ),
                        min(
                            bottom - survey_radius,
                            max(top + survey_radius, survey_center.y),
                        ),
                    )
                except (KeyError, TypeError, ValueError):
                    pass
        context = (
            site_reader(
                surface,
                mission.spec.force,
                survey_center.to_dict(),
                survey_radius,
            )
            if callable(site_reader)
            else snapshot.site_context
        )
        return replace(
            snapshot,
            input_endpoints=endpoints,
            fluid_endpoints=fluid_endpoints,
            site_context=context,
        )

    def _stage_mission(
        self,
        mission: MissionState,
        *,
        catalog_profile: CatalogProfile | None = None,
        module_templates: tuple[ModuleTemplate, ...] = (),
    ) -> dict[str, Any]:
        try:
            return self.bridge.stage_mission(
                mission,
                catalog_profile=catalog_profile,
                module_templates=module_templates,
            )
        except TypeError:
            # Compatibility for protocol-v1 test doubles and older adapters.
            return self.bridge.stage_mission(mission)

    def _campaign_profile(self, mission: MissionState) -> CatalogProfile:
        if self.state_store is not None:
            profile = self.state_store.load_catalog_profile(
                mission.spec.catalog_profile,
                mission.spec.catalog_profile_hash,
            )
            if profile is not None:
                return profile
        reader = getattr(self.bridge, "catalog_profile", None)
        if callable(reader):
            return reader(
                mission_id=mission.spec.id,
                profile_hash=mission.spec.catalog_profile_hash,
            )
        raise MissionEngineError(
            "the campaign catalog profile is unavailable for revision"
        )

    @staticmethod
    def _select_architecture_quote(
        quotes: Iterable[ArchitectureQuote],
        requested: FactoryArchitecture,
    ) -> FactoryArchitecture:
        feasible = tuple(quote for quote in quotes if quote.feasible)
        if requested != FactoryArchitecture.AUTO:
            if not any(quote.architecture == requested for quote in feasible):
                raise MissionEngineError(
                    f"{requested.value} is not feasible for this campaign"
                )
            return requested
        if not feasible:
            raise MissionEngineError(
                "no quoted architecture is feasible for this campaign"
            )
        tie_break = {
            FactoryArchitecture.HYBRID_RAIL: 0,
            FactoryArchitecture.RAIL_CITY_BLOCK: 1,
            FactoryArchitecture.MAIN_BUS: 2,
        }
        return min(
            feasible,
            key=lambda quote: (
                quote.transport_cost,
                quote.footprint_tiles,
                quote.material_cost,
                -quote.expansion_headroom,
                tie_break[quote.architecture],
            ),
        ).architecture

    def _canonical_mission(self, mission_id: str) -> MissionState:
        for mission in self.bridge.missions():
            if mission.spec.id == mission_id:
                return mission
        raise MissionEngineError(f"mission disappeared after update: {mission_id}")

    def _remember(
        self,
        mission: MissionState,
        summary: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        if self.state_store:
            self.state_store.set_mission_summary(
                mission.spec.id,
                mission.spec.owner_player,
                summary,
                {
                    "status": mission.status.value,
                    "stage_id": mission.current_stage_id,
                    "capability_fingerprint": mission.capability_fingerprint,
                    **(payload or {}),
                },
            )

    def _say(
        self,
        message: str,
        player_index: int,
        idempotency_key: str,
    ) -> None:
        try:
            self.bridge.say(
                message,
                player_index,
                idempotency_key=idempotency_key,
            )
        except TypeError:
            self.bridge.say(message, player_index)




def _construction_stage(
    mission_id: str,
    sequence: int,
    label: str,
    objective: str,
    domain: str,
    *,
    target_item: str = "",
    target_rate: float = 0.0,
) -> MissionStage:
    return MissionStage(
        id=f"stage-{sequence:03d}-{label}",
        mission_id=mission_id,
        sequence=sequence,
        kind="construction",
        objective=objective,
        verification={
            "domain": domain,
            "target_item": target_item,
            "target_rate_per_minute": float(target_rate),
        },
    )


def _normalize_target_item(value: str) -> str:
    normalized = value.strip().lower().replace("_", "-")
    aliases = {
        "red science": "automation-science-pack",
        "automation science": "automation-science-pack",
        "green science": "logistic-science-pack",
        "logistic science": "logistic-science-pack",
        "blue science": "chemical-science-pack",
        "chemical science": "chemical-science-pack",
        "purple science": "production-science-pack",
        "production science": "production-science-pack",
        "yellow science": "utility-science-pack",
        "utility science": "utility-science-pack",
    }
    for phrase, item in aliases.items():
        if phrase in normalized:
            return item
    if " " not in normalized and normalized:
        return normalized
    return ""
