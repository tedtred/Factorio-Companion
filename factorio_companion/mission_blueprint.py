from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

from factorio_companion.contracts.models.topology import (
    TopologyBlock,
    TopologyFlow,
)
from factorio_companion.domain.enums import (
    FactoryArchitecture,
    MissionStatus,
    RiskLevel,
)
from factorio_companion.domain.mission import (
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
)
from factorio_companion.domain.technology import (
    CapabilitySnapshot,
    TechnologySpec,
)

from .capabilities.legacy_campaign_stages import build_legacy_campaign_stages
from .capabilities.research import technology_progression_stages
from .capabilities.rocket_campaign_phases import (
    construction_stage as _construction_stage,
)
from .capabilities.rocket_campaign_phases import (
    rocket_campaign_stages,
)
from .capability_coverage import GENERIC_PRODUCTION_CAPABILITY
from .contracts.errors import MissionEngineError
from .factory_architecture import (
    ArchitecturePlanningError,
    FactoryArchitecturePlanner,
)
from .legacy_catalog import LegacyCatalog, LegacyCatalogError
from .models import BridgeEvent, Position, WorldSnapshot
from .planning.catalog import PrototypeCatalog
from .reasoners import ReasonerDecision
from .toolbox.operations import (
    AMMO_PER_TURRET,
    CRAFTING_MACHINE_TYPES,
    MAX_FORTIFY_TURRETS,
    MAX_TRANSFER_BELTS,
    ROBOTS_PER_ROBOPORT,
    AddMachinesOperation,
    ConnectPowerOperation,
    FortifyOperation,
    PlaceOperation,
    TransferOperation,
    parse_operations,
)
from .toolbox.steam import (
    BOILER_TYPE,
    ENGINE_TYPE,
    MAX_PIPE_RUN,
    PUMP_TYPE,
    STEAM_TYPES,
    steam_counts,
)

RAIL_OUTPOST_TECHNOLOGIES = (
    "railway",
    "automated-rail-transportation",
    "fast-inserter",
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
            for item, amount in decision.extra_targets:
                completion_metrics[item] = completion_metrics.get(item, 0.0) + amount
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
        # "gathering" lets a build clear the trees and rocks standing on its
        # own footprint. Without it nothing can be sited on natural ground.
        allowed_actions = ["construction", "configuration", "gathering"]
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
        stages = self._stages(
            decision,
            mission_id,
            technologies,
            catalog=catalog,
            snapshot=snapshot,
        )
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
        science_demands = self._legacy_science_demands(catalog)
        return build_legacy_campaign_stages(
            mission_id,
            military_mission_id,
            technologies,
            research_order,
            launches_for_research,
            profile_hash,
            catalog,
            science_demands,
            self._rocket_stages(mission_id, technologies),
        )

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
        elif decision.mission_kind == "composed_operations":
            # Only what the steps name, plus whichever electric poles exist in
            # this game (found by prototype type, so modded poles count).
            source = {
                str(entity.get("item") or entity.get("name", "")): 400
                for entity in catalog.get("entities", [])
                if str(entity.get("type", "")) == "electric-pole"
            }
            items_by_entity = {
                str(entity.get("name", "")): str(
                    entity.get("item") or entity.get("name", "")
                )
                for entity in catalog.get("entities", [])
            }
            types_by_entity = {
                str(entity.get("name", "")): str(entity.get("type", ""))
                for entity in catalog.get("entities", [])
            }
            steam: dict[str, int] = {}
            operations = parse_operations(list(decision.operations))
            for operation in operations:
                if isinstance(operation, ConnectPowerOperation):
                    continue  # poles only, and those are budgeted above
                if isinstance(operation, AddMachinesOperation) and not operation.entity:
                    # The machine is whichever one already runs the recipe,
                    # which only the planner sees. Allow the count of any.
                    for entity in catalog.get("entities", []):
                        if str(entity.get("type", "")) in CRAFTING_MACHINE_TYPES:
                            item = items_by_entity[str(entity.get("name", ""))]
                            source[item] = source.get(item, 0) + operation.count
                    continue
                if isinstance(operation, FortifyOperation):
                    for entity, count in operation.material_budget().items():
                        item = items_by_entity.get(entity, entity)
                        source[item] = source.get(item, 0) + count
                    continue
                if isinstance(operation, TransferOperation):
                    # One chest, plus whichever belt and inserter the planner
                    # finds in the depot, found by prototype type.
                    item = items_by_entity.get(operation.entity, operation.entity)
                    source[item] = source.get(item, 0) + 1
                    allowance = {"transport-belt": MAX_TRANSFER_BELTS, "inserter": 2}
                    for entity in catalog.get("entities", []):
                        count = allowance.get(str(entity.get("type", "")), 0)
                        item = str(entity.get("item") or entity.get("name", ""))
                        if count and item:
                            source[item] = source.get(item, 0) + count
                    continue
                item = items_by_entity.get(operation.entity, operation.entity)
                source[item] = source.get(item, 0) + operation.count
                kind = types_by_entity.get(operation.entity, "")
                if kind in STEAM_TYPES:
                    steam[kind] = steam.get(kind, 0) + operation.count
            if steam:
                # A steam block is one machine: the planner adds whichever of
                # boilers, engines, pump and water pipe the steps left out.
                engines, boilers = steam_counts(steam)
                allowance = {
                    ENGINE_TYPE: engines,
                    BOILER_TYPE: boilers,
                    PUMP_TYPE: 1,
                    "pipe": MAX_PIPE_RUN,
                }
                for entity in catalog.get("entities", []):
                    count = allowance.get(str(entity.get("type", "")), 0)
                    item = str(entity.get("item") or entity.get("name", ""))
                    if count and item:
                        source[item] = max(source.get(item, 0), count)
            if any(isinstance(value, FortifyOperation) for value in operations):
                # Turrets are loaded with whichever ammunition this game has.
                for item in catalog.get("items", []):
                    if item.get("ammo_category") and item.get("name"):
                        source[str(item["name"])] = (
                            MAX_FORTIFY_TURRETS * AMMO_PER_TURRET
                        )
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
            if decision.mission_kind == "stock_campaign":
                items_by_entity = {
                    str(entity.get("name", "")): str(
                        entity.get("item") or entity.get("name", "")
                    )
                    for entity in catalog.get("entities", [])
                }
                for target in decision.stock_targets:
                    chest = str(target.get("output_chest", ""))
                    if chest:
                        item = items_by_entity.get(chest, chest)
                        source[item] = source.get(item, 0) + 8
            if decision.mission_kind == "stock_campaign" and decision.operations:
                operations = parse_operations(list(decision.operations))
                for entity in catalog.get("entities", []):
                    item = str(entity.get("item") or entity.get("name", ""))
                    kind = str(entity.get("type", ""))
                    if kind == "electric-pole":
                        source.setdefault(item, 400)
                    elif kind in ROBOTS_PER_ROBOPORT:
                        # A new roboport is loaded with the depot's robots.
                        source[item] = ROBOTS_PER_ROBOPORT[kind] * len(operations)
                for operation in operations:
                    item = items_by_entity.get(operation.entity, operation.entity)
                    source[item] = source.get(item, 0) + operation.count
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
        if decision.mission_kind == "technology_progression":
            return [resolve_technology_target(decision.completion_target, technologies)]
        normalized = decision.completion_target.replace(" ", "-")
        return [normalized] if normalized in known else []

    def _stages(
        self,
        decision: ReasonerDecision,
        mission_id: str,
        technologies: Iterable[TechnologySpec],
        *,
        catalog: dict[str, Any] | None = None,
        snapshot: WorldSnapshot | None = None,
    ) -> tuple[MissionStage, ...]:
        if decision.mission_kind == "rocket_launch":
            return self._rocket_stages(mission_id, technologies)
        if decision.mission_kind == "technology_progression":
            known = tuple(technologies)
            target = resolve_technology_target(decision.completion_target, known)
            return technology_progression_stages(mission_id, target, known)
        if decision.mission_kind == "rail_outpost":
            return self._rail_outpost_stages(mission_id, technologies)
        if decision.mission_kind == "composed_operations":
            operations = parse_operations(list(decision.operations))
            listing = ", ".join(operation.describe() for operation in operations)
            stage = _construction_stage(
                mission_id,
                10,
                "placement",
                f"Build {listing}."
                if any(not isinstance(value, PlaceOperation) for value in operations)
                else f"Place {listing}.",
                "composed-operations",
            )
            return (
                replace(
                    stage,
                    verification={
                        **stage.verification,
                        "operations": [
                            operation.to_dict() for operation in operations
                        ],
                    },
                ),
            )
        if decision.mission_kind == "stock_campaign":
            return self._stock_stages(decision, mission_id)
        target = _normalize_target_item(
            decision.completion_target or decision.mission_objective
        )
        if not target:
            raise MissionEngineError(
                "a production mission needs a measurable target item"
            )
        rate = max(1.0, decision.completion_amount or 60.0)
        stages = [
            _construction_stage(
                mission_id,
                10,
                "production",
                f"Produce {target} at {rate:g} per minute.",
                self._production_domain(target, catalog, snapshot),
                target_item=target,
                target_rate=rate,
            )
        ]
        # More lines asked for in the same message. Each is a stage of its
        # own, planned once the line before it stands, so they never compete
        # for the same ground.
        for number, (item, amount) in enumerate(decision.extra_targets, start=2):
            extra = _normalize_target_item(item)
            if not extra:
                raise MissionEngineError(
                    "a production mission needs a measurable target item"
                )
            extra_rate = max(1.0, float(amount) or 60.0)
            stages.append(
                _construction_stage(
                    mission_id,
                    number * 10,
                    f"production-{extra}",
                    f"Produce {extra} at {extra_rate:g} per minute.",
                    self._production_domain(extra, catalog, snapshot),
                    target_item=extra,
                    target_rate=extra_rate,
                )
            )
        if len(stages) == 1:
            return (stages[0],)
        return self._chain_stages(stages)

    @staticmethod
    def _stock_stages(
        decision: ReasonerDecision,
        mission_id: str,
    ) -> tuple[MissionStage, ...]:
        """One stage per thing the player was promised.

        Each stocked item is a production line whose output chest is depot
        supply and which is verified by the stock it reaches. The roboports
        come last, because they stand beside the output chests the lines
        register. They are a stage of their own, so the mission cannot
        complete without them.
        """
        stages: list[MissionStage] = []
        for index, target in enumerate(decision.stock_targets, start=1):
            item = str(target.get("item", ""))
            count = int(target.get("count", 0))
            rate = float(target.get("rate", 0))
            if not item or count < 1 or rate <= 0:
                raise MissionEngineError(
                    "a stock mission needs an item, a stock level and a rate"
                )
            production = _construction_stage(
                mission_id,
                index * 10,
                f"stock-{item}",
                f"Keep {count} {item} in the depot, made at {rate:g} per minute.",
                "solid-assembly",
                target_item=item,
                target_rate=rate,
            )
            stages.append(
                replace(
                    production,
                    verification={
                        **production.verification,
                        "register_supply": True,
                        "minimum_supply_count": count,
                        **(
                            {"output_chest": str(target["output_chest"])}
                            if target.get("output_chest")
                            else {}
                        ),
                    },
                )
            )
        if decision.operations:
            operations = parse_operations(list(decision.operations))
            totals: dict[str, int] = {}
            for operation in operations:
                totals[operation.entity] = (
                    totals.get(operation.entity, 0) + operation.count
                )
            listing = ", ".join(
                f"{count} x {entity}" for entity, count in totals.items()
            )
            placement = _construction_stage(
                mission_id,
                (len(stages) + 1) * 10,
                "mall-placement",
                f"Place up to {listing} and load the depot's robots."
                if decision.stock_robots
                else f"Place {listing}.",
                "composed-operations",
            )
            stages.append(
                replace(
                    placement,
                    verification={
                        **placement.verification,
                        "operations": [
                            operation.to_dict() for operation in operations
                        ],
                        "load_robots": bool(decision.stock_robots),
                    },
                )
            )
        if not stages:
            raise MissionEngineError("a stock mission needs something to build")
        return MissionBlueprintCompiler._chain_stages(stages)

    @staticmethod
    def _production_domain(
        target: str,
        catalog: dict[str, Any] | None,
        snapshot: WorldSnapshot | None,
    ) -> str:
        """Pick the planner family for one production target.

        A recipe tree made only of items goes to the solid assembly planner.
        As soon as any recipe on the way down takes a fluid, the mixed
        item-and-fluid planner takes the whole tree, because only it pipes a
        registered fluid supply into the machines. Items the player already
        registered as inputs are not expanded further.
        """
        if not catalog or not catalog.get("recipes"):
            return "solid-assembly"
        prototypes = PrototypeCatalog.from_dict(catalog)
        registered = {
            str(endpoint.get("item", ""))
            for endpoint in (snapshot.input_endpoints if snapshot else ())
            if endpoint.get("item")
        } - {target}
        pending = [target]
        seen: set[str] = set()
        while pending:
            item = pending.pop()
            if item in seen or item in registered:
                continue
            seen.add(item)
            recipe = prototypes.recipe_for_product(item)
            if recipe is None:
                continue
            for ingredient in recipe.ingredients:
                if ingredient.type == "fluid":
                    return GENERIC_PRODUCTION_CAPABILITY
                pending.append(ingredient.name)
        return "solid-assembly"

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
        return rocket_campaign_stages(mission_id, technologies)



def resolve_technology_target(
    value: str,
    technologies: Iterable[TechnologySpec],
) -> str:
    """The live technology a research target means, or a refusal.

    A model often names the thing it wants (``nuclear-reactor``) rather than
    the technology that unlocks it (``nuclear-power``). The technology list
    read from the game is the only authority: a name it lacks is mapped through
    recipe unlocks when exactly one technology fits, and refused otherwise.
    """

    target = value.strip().lower().replace(" ", "-").replace("_", "-")
    if not target:
        raise MissionEngineError(
            "a technology-progression mission needs a completion target"
        )
    known = tuple(technologies)
    if not known:
        return target
    if any(technology.name == target for technology in known):
        return _queueable_research(target, known)
    unlocking = sorted(
        technology.name
        for technology in known
        if technology.enabled
        and any(
            str(effect.get("type", "")) == "unlock-recipe"
            and str(effect.get("recipe", "")) == target
            for effect in technology.effects
        )
    )
    if len(unlocking) == 1:
        return _queueable_research(unlocking[0], known)
    if unlocking:
        raise MissionEngineError(
            f"{target} is not a technology; it is unlocked by any of "
            f"{', '.join(unlocking)}, so name the research to aim for"
        )
    raise MissionEngineError(
        f"there is no technology named {target} to research in this game"
    )


def _queueable_research(target: str, technologies: tuple[TechnologySpec, ...]) -> str:
    """Refuse a research target now if its path can never be queued.

    A prerequisite that is disabled, or a world trigger no planner can
    satisfy, would otherwise leave an approved mission paused with nothing
    the player can do about it. A trigger the companion can satisfy itself
    becomes a stage of its own instead.
    """

    from .mission_planner import ResearchPlanError

    try:
        technology_progression_stages("draft", target, technologies)
    except ResearchPlanError as exc:
        raise MissionEngineError(f"research toward {target} cannot start: {exc}") from exc
    return target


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

