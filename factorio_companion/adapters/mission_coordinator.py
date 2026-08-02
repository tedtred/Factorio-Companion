from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, Protocol

from factorio_companion.contracts.models.enums import (
    FactoryArchitecture,
    MissionStatus,
)
from factorio_companion.contracts.models.factory import (
    ArchitectureQuote,
    CatalogProfile,
    ModuleTemplate,
)
from factorio_companion.contracts.models.mission import (
    MissionStage,
    MissionState,
)
from factorio_companion.contracts.models.planning import (
    PlanRevision,
)
from factorio_companion.contracts.models.technology import (
    CapabilitySnapshot,
    ResearchPlan,
    TechnologySpec,
)
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
    TopologyBlock,
    ValidationIssue,
)
from factorio_companion.contracts.models.world import (
    FluidEndpoint,
    InputEndpoint,
    Observation,
)

from ..blueprint_ir import BlueprintIRError, PlanBlueprintCompiler
from ..capabilities.advanced_oil import AdvancedOilComponentsCapabilityPlanner
from ..capabilities.fish import FishGatheringCapabilityPlanner
from ..capabilities.fluid_chemistry import FluidChemistryCapabilityPlanner
from ..capabilities.generic_production_capability import (
    GenericProductionCapabilityPlanner,
)
from ..capabilities.mining import MiningCapabilityPlanner
from ..capabilities.observation import ObservationCapabilityPlanner
from ..capabilities.research import ResearchTriggerCapabilityPlanner
from ..capabilities.rocket_construction import RocketConstructionCapabilityPlanner
from ..capabilities.rocket_launch import RocketLaunchCapabilityPlanner
from ..capabilities.rocket_propellant import RocketPropellantCapabilityPlanner
from ..capabilities.science_labs import ScienceLabCapabilityPlanner
from ..capabilities.site_support import (
    bind_explicit_power_connections as _bind_explicit_power_connections,
)
from ..capabilities.site_support import (
    planned_natural_clearances as _planned_natural_clearances,
)
from ..capabilities.smelting import SmeltingCapabilityPlanner
from ..capabilities.solid_assembly import SolidAssemblyCapabilityPlanner
from ..capabilities.sulfuric_electronics import SulfuricElectronicsCapabilityPlanner
from ..capabilities.uranium import UraniumProcessingCapabilityPlanner
from ..capabilities.water_assembly import WaterFedAssemblyCapabilityPlanner
from ..contracts.errors import (
    MissionEngineError,
    MissionStrategyRequired,
    TopologyValidationError,
)
from ..factory_architecture import FactoryArchitecturePlanner, default_module_templates
from ..generic_production import GenericProductionCompiler
from ..legacy_catalog import LegacyCatalog
from ..mission_blueprint import MissionBlueprintCompiler
from ..mission_planner import PlannerRegistry, ResearchPlanError
from ..mission_planner import select_strategy_candidate as _select_strategy_candidate
from ..mission_strategy import MissionStrategist, RuleBasedMissionStrategist
from ..models import BridgeEvent, Position, WorldSnapshot
from ..planning.catalog import PrototypeCatalog
from ..planning.kernel import ProceduralPlanner
from ..planning.types import MissingInputError
from ..rail.planner import RailOutpostCapabilityPlanner
from ..rail_network import RailNetworkPlanner, RailServiceRequest
from ..reasoners import ReasonerDecision
from ..state_store import CompanionStateStore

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


@dataclass
class MissionCoordinator:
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
                    "Compiled work, monitoring, status, and cancellation remain "
                    "available."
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
                        "executions": list(snapshot.executions),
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
        return self.bridge.stage_mission(
            mission,
            catalog_profile=catalog_profile,
            module_templates=module_templates,
        )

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
