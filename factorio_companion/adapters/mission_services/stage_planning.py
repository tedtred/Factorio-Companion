"""Compile a compatibility mission stage through capability adapters."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Protocol

from factorio_companion.capabilities.advanced_oil import (
    AdvancedOilComponentsCapabilityPlanner,
)
from factorio_companion.capabilities.composed_operations import (
    ComposedOperationsCapabilityPlanner,
)
from factorio_companion.capabilities.fish import FishGatheringCapabilityPlanner
from factorio_companion.capabilities.fluid_chemistry import (
    FluidChemistryCapabilityPlanner,
)
from factorio_companion.capabilities.generic_production_capability import (
    GenericProductionCapabilityPlanner,
)
from factorio_companion.capabilities.mining import MiningCapabilityPlanner
from factorio_companion.capabilities.observation import (
    ObservationCapabilityPlanner,
)
from factorio_companion.capabilities.research import (
    ResearchTriggerCapabilityPlanner,
)
from factorio_companion.capabilities.rocket_construction import (
    RocketConstructionCapabilityPlanner,
)
from factorio_companion.capabilities.rocket_launch import (
    RocketLaunchCapabilityPlanner,
)
from factorio_companion.capabilities.rocket_propellant import (
    RocketPropellantCapabilityPlanner,
)
from factorio_companion.capabilities.science_labs import (
    ScienceLabCapabilityPlanner,
)
from factorio_companion.capabilities.site_support import (
    bind_explicit_power_connections,
)
from factorio_companion.capabilities.smelting import SmeltingCapabilityPlanner
from factorio_companion.capabilities.solid_assembly import (
    SolidAssemblyCapabilityPlanner,
)
from factorio_companion.capabilities.sulfuric_electronics import (
    SulfuricElectronicsCapabilityPlanner,
)
from factorio_companion.capabilities.uranium import (
    UraniumProcessingCapabilityPlanner,
)
from factorio_companion.capabilities.water_assembly import (
    WaterFedAssemblyCapabilityPlanner,
)
from factorio_companion.contracts.errors import TopologyValidationError
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
    ValidationIssue,
)
from factorio_companion.domain.gameplay import Observation
from factorio_companion.domain.mission import MissionStage, MissionState
from factorio_companion.domain.planning import PlanRevision
from factorio_companion.domain.technology import (
    CapabilitySnapshot,
    TechnologySpec,
)
from factorio_companion.mission_planner import (
    PlannerRegistry,
    select_strategy_candidate,
)
from factorio_companion.models import WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.rail.planner import RailOutpostCapabilityPlanner

from .planning_snapshot import PreparePlanningSnapshot


class MissionPlanningWorld(Protocol):
    def prototype_catalog(self, force: str = "player") -> dict[str, Any]: ...


class PlanningArtifactPort(Protocol):
    def latest_plan_sketch(
        self,
        mission_id: str,
        stage_id: str,
    ) -> PlanSketch | None: ...

    def strategy_candidates(
        self,
        sketch_id: str,
    ) -> tuple[StrategyCandidate, ...] | list[StrategyCandidate]: ...

    def save_plan_sketch(self, sketch: PlanSketch) -> None: ...

    def save_strategy_candidates(
        self,
        sketch_id: str,
        candidates: tuple[StrategyCandidate, ...] | list[StrategyCandidate],
    ) -> None: ...

    def save_observation(self, observation: Observation) -> None: ...


@dataclass(frozen=True)
class CompiledMissionStage:
    plan: PlanRevision
    selected: StrategyCandidate
    snapshot: WorldSnapshot
    catalog: PrototypeCatalog
    catalog_payload: dict[str, Any]


class CompileMissionStage:
    def __init__(
        self,
        world: MissionPlanningWorld,
        planner: ProceduralPlanner,
        artifacts: PlanningArtifactPort | None = None,
    ) -> None:
        self._world = world
        self._planner = planner
        self._artifacts = artifacts

    def execute(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
        sketch: PlanSketch,
        *,
        reconsider: bool = False,
    ) -> CompiledMissionStage:
        previous_candidate = self._previous_candidate(mission, stage)
        if self._artifacts:
            self._artifacts.save_plan_sketch(sketch)
        catalog_payload = self._world.prototype_catalog(mission.spec.force)
        catalog = PrototypeCatalog.from_dict(catalog_payload)
        planner_stage = self._planner_stage(stage, sketch)
        snapshot = PreparePlanningSnapshot(
            self._world,
            self._planner,
        ).execute(
            mission,
            sketch=sketch,
            catalog=catalog,
        )
        if stage.kind == "catalog":
            target_item = str(sketch.strategy_preferences.get("catalog_item", ""))
            snapshot = replace(
                snapshot,
                input_endpoints=[
                    value
                    for value in snapshot.input_endpoints
                    if str(value.get("item", "")) != target_item
                ],
            )
        registry = self._registry(
            mission,
            planner_stage,
            snapshot,
            catalog,
            catalog_payload,
        )
        candidates = registry.quote_candidates(
            sketch,
            capabilities,
            mission.envelope,
            mission,
        )
        if self._artifacts:
            self._artifacts.save_strategy_candidates(sketch.id, candidates)
        selected = select_strategy_candidate(
            candidates,
            previous_candidate,
            reconsider=reconsider,
        )
        if selected is None:
            reasons = self._unsupported_reasons(stage, candidates)
            self._record_failure(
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
        plan = bind_explicit_power_connections(
            plan,
            catalog,
            snapshot.site_context or {},
        )
        plan = self._apply_catalog_contract(plan, mission, stage, sketch)
        return CompiledMissionStage(
            plan,
            selected,
            snapshot,
            catalog,
            catalog_payload,
        )

    def _previous_candidate(
        self,
        mission: MissionState,
        stage: MissionStage,
    ) -> StrategyCandidate | None:
        if self._artifacts is None:
            return None
        previous_sketch = self._artifacts.latest_plan_sketch(
            mission.spec.id,
            stage.id,
        )
        if previous_sketch is None:
            return None
        candidates = self._artifacts.strategy_candidates(previous_sketch.id)
        return next(
            (
                value
                for value in candidates
                if value.id == stage.strategy_id and value.supported
            ),
            next((value for value in candidates if value.supported), None),
        )

    @staticmethod
    def _planner_stage(
        stage: MissionStage,
        sketch: PlanSketch,
    ) -> MissionStage:
        if stage.kind != "catalog":
            return stage
        target_item = str(sketch.strategy_preferences.get("catalog_item", ""))
        target_rate = float(
            sketch.strategy_preferences.get("target_rate_per_minute", 0)
        )
        return replace(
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

    def _registry(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        catalog_payload: dict[str, Any],
    ) -> PlannerRegistry:
        solid = SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            snapshot,
            catalog,
            self._planner,
        )
        generic = GenericProductionCapabilityPlanner(
            mission,
            stage,
            snapshot,
            catalog,
            self._planner,
            catalog_payload,
        )
        return PlannerRegistry(
            (
                ObservationCapabilityPlanner(mission, stage, snapshot),
                ComposedOperationsCapabilityPlanner(mission, stage, snapshot, catalog),
                FishGatheringCapabilityPlanner(mission, stage, snapshot, catalog),
                MiningCapabilityPlanner(mission, stage, snapshot, catalog),
                UraniumProcessingCapabilityPlanner(
                    mission, stage, snapshot, catalog, self._planner
                ),
                ResearchTriggerCapabilityPlanner(mission, stage, snapshot, catalog),
                SmeltingCapabilityPlanner(mission, stage, snapshot, catalog),
                FluidChemistryCapabilityPlanner(mission, stage, snapshot, catalog),
                SulfuricElectronicsCapabilityPlanner(mission, stage, snapshot, catalog),
                WaterFedAssemblyCapabilityPlanner(mission, stage, snapshot, catalog),
                AdvancedOilComponentsCapabilityPlanner(
                    mission, stage, snapshot, catalog
                ),
                RocketPropellantCapabilityPlanner(mission, stage, snapshot, catalog),
                RocketConstructionCapabilityPlanner(mission, stage, snapshot, catalog),
                ScienceLabCapabilityPlanner(mission, stage, snapshot, catalog),
                RocketLaunchCapabilityPlanner(mission, stage, snapshot, catalog),
                RailOutpostCapabilityPlanner(mission, stage, snapshot, catalog),
                generic,
                solid,
            )
        )

    @staticmethod
    def _unsupported_reasons(
        stage: MissionStage,
        candidates: tuple[StrategyCandidate, ...] | list[StrategyCandidate],
    ) -> tuple[str, ...]:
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
        return tuple(
            reason
            for candidate in (relevant or candidates)
            for reason in candidate.reasons
        )

    @staticmethod
    def _apply_catalog_contract(
        plan: PlanRevision,
        mission: MissionState,
        stage: MissionStage,
        sketch: PlanSketch,
    ) -> PlanRevision:
        window_ticks = int(sketch.strategy_preferences.get("catalog_window_ticks", 0))
        if window_ticks > 0 and plan.verification is not None:
            warmup_ticks = max(0, int(plan.verification.warmup_ticks))
            plan = replace(
                plan,
                verification=replace(
                    plan.verification,
                    window_ticks=window_ticks,
                    deadline_ticks=max(
                        int(plan.verification.deadline_ticks),
                        warmup_ticks + window_ticks + 7200,
                    ),
                ),
            )
        target_ids = tuple(
            str(value)
            for value in sketch.strategy_preferences.get(
                "catalog_target_ids",
                (),
            )
        )
        if not target_ids:
            return plan
        namespace = "-".join(
            value.replace("_", "-").replace(" ", "-") for value in target_ids
        )
        return replace(
            plan,
            plan_id=f"{plan.plan_id}-{namespace}",
            actions=tuple(
                replace(
                    action,
                    idempotency_key=(
                        f"{mission.spec.id}:{stage.id}:catalog:{namespace}:{action.id}"
                    ),
                )
                for action in plan.actions
            ),
        )

    def _record_failure(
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
        if self._artifacts is None:
            return
        self._artifacts.save_observation(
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
                    "snapshot": self._snapshot_data(snapshot),
                    "reasons": list(reasons),
                },
            )
        )

    @staticmethod
    def _snapshot_data(snapshot: WorldSnapshot) -> dict[str, Any]:
        return {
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
        }
