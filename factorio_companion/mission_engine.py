from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, replace
from itertools import permutations
from typing import Any, Iterable, Protocol

from .copilot_models import (
    CapabilitySnapshot,
    FluidEndpoint,
    GoalSpec,
    InputAllocation,
    InputEndpoint,
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
    MissionStatus,
    MaterialFlow,
    Observation,
    PlanAction,
    PlanRevision,
    PlanSketch,
    ProductionBlock,
    ResearchPlan,
    RiskAssessment,
    RiskLevel,
    StrategyCandidate,
    TechnologySpec,
    ValidationIssue,
    VerificationSpec,
    VerificationTarget,
)
from .generic_production import (
    GenericProductionCompiler,
    validate_generic_topology,
)
from .mission_planner import (
    PlannerRegistry,
    ResearchPlanError,
    TechnologyGraph,
    should_replan,
)
from .models import BridgeEvent, Direction, Position, WorldSnapshot
from .procedural_planner import (
    FluidRouteRequest,
    BeltRouteStep,
    MissingInputError,
    ProceduralPlanner,
    PrototypeCatalog,
    _bounded_path,
    _bounded_path_with_underground,
    _bounded_path_to_any,
    _bounded_wire_path,
    _direction_between,
    _make_work_packages,
    _maximum_route_tiles,
    _straight_pole_chain,
    _underground_tunnel_occupancy,
    compile_fluid_pipe_routes,
    emit_belt_route_steps,
    fluid_connection_points,
)
from .rail_planner import RailOutpostCapabilityPlanner
from .reasoners import ReasonerDecision
from .state_store import CompanionStateStore


MISSION_EVENT_TYPES = {
    "mission_approved",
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


class MissionEngineError(RuntimeError):
    pass


class MissionStrategyRequired(MissionEngineError):
    pass


class TopologyValidationError(MissionEngineError):
    def __init__(self, issues: Iterable[ValidationIssue]):
        self.issues = tuple(issues)
        super().__init__(
            "; ".join(issue.message for issue in self.issues)
            or "the proposed topology could not be validated"
        )


class MissionBridge(Protocol):
    def capabilities(self, force: str = "player") -> CapabilitySnapshot:
        ...

    def technologies(
        self,
        force: str = "player",
        page_size: int = 100,
    ) -> list[TechnologySpec]:
        ...

    def missions(
        self,
        *,
        player_index: int | None = None,
        force: str = "",
        status: str = "",
    ) -> list[MissionState]:
        ...

    def stage_mission(
        self,
        mission: MissionState,
        research_plans: tuple[ResearchPlan, ...] | list[ResearchPlan] = (),
    ) -> dict[str, Any]:
        ...

    def mission_step(self, mission_id: str) -> dict[str, Any]:
        ...

    def queue_research(
        self,
        mission_id: str,
        stage_id: str,
        plan: ResearchPlan,
        capability_fingerprint: str,
    ) -> dict[str, Any]:
        ...

    def snapshot(self) -> WorldSnapshot:
        ...

    def prototype_catalog(self, force: str = "player") -> dict[str, Any]:
        ...

    def validate_plan(self, plan: PlanRevision) -> dict[str, Any]:
        ...

    def stage_plan(self, plan: PlanRevision) -> dict[str, Any]:
        ...

    def say(
        self,
        message: str,
        player_index: int | None = None,
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        ...


class MissionStrategist(Protocol):
    def plan_sketch(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> PlanSketch:
        ...

    def research_plan(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> ResearchPlan:
        ...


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
            if domain in {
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
                    "zone_id": str(
                        mission.envelope.expansion_zones[0].get("id", "")
                    ),
                }
            )
        blocks = (block,)
        acceptance_metrics = (
            {target_item: target_rate}
            if target_item and target_rate > 0
            else {}
        )
        if domain == "rail-deliveries":
            output_rates = {
                str(item): float(rate)
                for item, rate in (
                    stage.verification.get("output_rates") or {}
                ).items()
            }
            blocks = tuple(
                {
                    "id": f"{stage.id}-{item}-service",
                    "capability": RailOutpostCapabilityPlanner.id,
                    "objective": (
                        f"Mine and deliver dedicated {item} cargo."
                    ),
                    "target_item": item,
                    "target_rate_per_minute": rate,
                    "zone_id": str(
                        mission.envelope.expansion_zones[0].get("id", "")
                    ),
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
                item: rate * 0.8
                for item, rate in output_rates.items()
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
            raise MissionEngineError("a connected player is required to stage a mission")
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
            power_budget_kw=150_000 if decision.mission_kind == "rocket_launch" else 25_000,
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
                "cargo-wagon": 4,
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
            item: count
            for item, count in source.items()
            if item in available_items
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
            return [
                name
                for name in RAIL_OUTPOST_TECHNOLOGIES
                if name in known
            ]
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
            if name in technology_by_name
            and not technology_by_name[name].researched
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
                    "Research the legal prerequisites for dedicated ore "
                    "rail service."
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
                        "iron-ore": 600.0,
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
                        "iron-plate": 600.0,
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
                add(
                    replace(
                        _construction_stage(
                            mission_id,
                            sequence + 1,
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
                        id="stage-072-research-chemical-science-pack",
                        mission_id=mission_id,
                        sequence=sequence + 2,
                        kind="research",
                        objective=(
                            "Research the remaining legal path to "
                            "chemical-science-pack."
                        ),
                        required_capabilities=(technology_name,),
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
                                "iron-ore": 1230.0,
                                "copper-ore": 1080.0,
                                "coal": 600.0,
                                "stone": 300.0,
                            },
                        },
                    )
                )
                expanded_plates = _construction_stage(
                    mission_id,
                    sequence + 4,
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
                                "iron-plate": 600.0,
                                "copper-plate": 600.0,
                            },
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
                add(
                    _construction_stage(
                        mission_id,
                        sequence + 9,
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
                    sequence + 10,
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
                        sequence + 11,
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
                        sequence + 12,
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
            add(
                replace(
                    _construction_stage(
                        mission_id,
                        sequence + 15,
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


class SolidAssemblyCapabilityPlanner:
    id = "nauvis-solid-v3"

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        planner: ProceduralPlanner,
    ):
        self.mission = mission
        self.stage = stage
        self.snapshot = snapshot
        self.catalog = catalog
        self.planner = planner
        self._compiled: dict[str, PlanRevision] = {}

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        target = self._target(sketch)
        reasons: list[str] = []
        if domain not in {"solid-assembly", "advanced-assembly"}:
            reasons.append(
                f"domain {domain or 'unspecified'} is not supported assembly"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current solid compiler supports Nauvis only")
        if not target:
            reasons.append("a target item is required")
        elif target not in capabilities.recipes:
            reasons.append(f"recipe {target} is not currently unlocked")
        else:
            target_rate = float(
                sketch.strategy_preferences.get(
                    "target_rate_per_minute",
                    sketch.acceptance_metrics.get(target, 60),
                )
            )
            terminals = {
                str(value.get("item", ""))
                for value in self.snapshot.input_endpoints
                if value.get("item")
            }
            graph_builder = getattr(self.planner, "_production_graph", None)
            if callable(graph_builder):
                try:
                    graph_builder(
                        self.catalog,
                        target,
                        target_rate,
                        "nauvis",
                        terminal_items=terminals,
                    )
                except ValueError as exc:
                    reasons.append(str(exc))
        return not reasons, tuple(reasons)

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._plan(sketch, capabilities)
        power_kw = float(plan.expected_metrics.get("estimated_power_kw", 0))
        area_tiles = _preview_area(plan)
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=power_kw,
            area_tiles=area_tiles,
            throughput_headroom=1.0,
            risk=plan.risk,
            score=1000.0 - len(plan.actions) / 1000.0,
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
        measured = observation.get("measured_rates") or {}
        targets = plan.verification.targets if plan.verification else ()
        deficient = [
            target.item
            for target in targets
            if float(measured.get(target.item, 0))
            < target.minimum_rate_per_minute
        ]
        return {"ok": not deficient, "deficient_items": deficient}

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        target = self._target(sketch)
        target_rate = float(
            sketch.strategy_preferences.get(
                "target_rate_per_minute",
                sketch.acceptance_metrics.get(target, 60),
            )
        )
        zone = self.mission.envelope.expansion_zones[0]
        context = self.snapshot.site_context or {}
        if context.get("blockers_truncated"):
            raise MissionStrategyRequired(
                "the bounded site context is truncated; inspect a smaller "
                "construction zone before compiling"
            )
        player = next(
            (
                value
                for value in self.snapshot.players
                if value.index == self.mission.spec.owner_player
            ),
            None,
        )
        player_x = player.position.x if player else 0.0
        player_y = player.position.y if player else 0.0
        bounds = dict(zone.get("area") or zone)
        left = float(bounds.get("left_top_x", player_x - 128))
        top = float(bounds.get("left_top_y", player_y - 128))
        right = float(bounds.get("right_bottom_x", player_x + 384))
        bottom = float(bounds.get("right_bottom_y", player_y + 128))
        endpoints = tuple(
            InputEndpoint.from_dict(value)
            for value in self.snapshot.input_endpoints
            if str(value.get("force", "")) == self.mission.spec.force
            and str(value.get("surface", "")) == sketch.surfaces[0]
        )
        terminals = {endpoint.item for endpoint in endpoints}
        requirements_builder = getattr(
            self.planner,
            "_external_requirements",
            None,
        )
        requirements = (
            requirements_builder(
                self.catalog,
                target,
                target_rate,
                terminal_items=terminals,
            )
            if callable(requirements_builder)
            else {item: 1.0 for item in terminals}
        )
        relevant_endpoints = tuple(
            endpoint
            for endpoint in endpoints
            if endpoint.item in requirements
        )
        if not relevant_endpoints:
            relevant_endpoints = endpoints
        source_x = max(
            (endpoint.position.x for endpoint in relevant_endpoints),
            default=player_x - 32,
        )
        source_y = (
            sum(endpoint.position.y for endpoint in relevant_endpoints)
            / len(relevant_endpoints)
            if relevant_endpoints
            else player_y
        )
        desired_x = min(
            right - 160,
            max(left + 48, source_x + 48),
        )
        zone_center_y = (top + bottom) / 2
        if abs(source_y - zone_center_y) > 48:
            source_y += -48 if source_y > zone_center_y else 48
        desired_y = min(
            bottom - 96,
            max(top + 96, source_y),
        )
        water_blockers = [
            {
                "name": "water",
                "type": "tile",
                "position": {
                    "x": tile_x + 0.5,
                    "y": tile_y + 0.5,
                },
            }
            for tile_x, tile_y in sorted(_site_water_tiles(context))
        ]
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
            target_item=target,
            target_rate=target_rate,
            constraints={
                "preserve_existing": True,
                "allow_deconstruction": False,
                "cross_surface": False,
                "require_input_endpoints": True,
                "site_blockers": list(
                    (
                        *context.get("blockers", []),
                        *context.get("power_poles", []),
                        *water_blockers,
                    )
                ),
                "construction_bounds": {
                    "left_top_x": left,
                    "left_top_y": top,
                    "right_bottom_x": right,
                    "right_bottom_y": bottom,
                },
                "anchor_offset_x": desired_x - player_x - 16,
                "anchor_offset_y": desired_y - player_y,
            },
        )
        base = self._compile_goal(goal)
        base = self._register_output_contracts(base, target, target_rate)
        power_kw = float(base.expected_metrics.get("estimated_power_kw", 0))
        quote = {
            "materials": dict(base.required_items),
            "power_kw": power_kw,
            "area_tiles": _preview_area(base),
        }
        plan = replace(
            base,
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision_schema=max(3, base.revision_schema),
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _compile_goal(self, goal: GoalSpec) -> PlanRevision:
        return self.planner.plan(
            goal,
            self.snapshot,
            catalog=self.catalog,
        )

    @staticmethod
    def _target(sketch: PlanSketch) -> str:
        explicit = str(
            sketch.strategy_preferences.get("target_item", "")
        )
        if explicit:
            return explicit
        source_blocks = {
            flow.source_id
            for flow in sketch.topology_flows
            if flow.source_id
        }
        candidates = [
            block
            for block in sketch.topology_blocks
            if block.id not in source_blocks
            and (block.target_item or block.recipe)
        ]
        if not candidates:
            candidates = [
                block
                for block in sketch.topology_blocks
                if block.target_item or block.recipe
            ]
        candidates.sort(key=lambda block: block.id)
        if len(candidates) == 1:
            return candidates[0].target_item or candidates[0].recipe
        return ""

    def _register_output_contracts(
        self,
        plan: PlanRevision,
        target_item: str,
        target_rate: float,
    ) -> PlanRevision:
        final_blocks = [
            block for block in plan.production_blocks if block.recipe == target_item
        ]
        if not final_blocks:
            return plan
        final_action_ids = {
            action_id for block in final_blocks for action_id in block.action_ids
        }
        chest_actions = [
            action
            for action in plan.actions
            if action.id in final_action_ids
            and action.type == "build"
            and (
                self.catalog.entities.get(str(action.payload.get("entity", "")))
                is not None
            )
            and self.catalog.entities[
                str(action.payload.get("entity", ""))
            ].type
            in {"container", "logistic-container", "linked-container"}
        ]
        if not chest_actions:
            raise MissionStrategyRequired(
                f"the {target_item} compiler produced no registerable output buffers"
            )
        per_chest_rate = target_rate / len(chest_actions)
        actions = list(plan.actions)
        contracts: list[dict[str, Any]] = []
        batch_production = bool(
            self.stage.verification.get("batch_production", False)
        )
        for index, chest_action in enumerate(
            sorted(
                chest_actions,
                key=lambda action: (
                    float(action.payload["position"]["y"]),
                    float(action.payload["position"]["x"]),
                    action.id,
                ),
            ),
            start=1,
        ):
            endpoint_id = (
                f"fc-mission-input-{self.mission.spec.id}-"
                f"{self.stage.id}-{target_item}-{index:02d}"
            )
            action_id = f"register-{target_item}-{index:02d}"
            position = dict(chest_action.payload["position"])
            supply_dependency = chest_action.id
            if not batch_production:
                actions.append(
                    PlanAction(
                        action_id,
                        "register_input",
                        f"Register {target_item} production output.",
                        {
                            "endpoint_id": endpoint_id,
                            "entity": str(chest_action.payload["entity"]),
                            "item": target_item,
                            "rate_per_minute": per_chest_rate,
                            "position": position,
                            "owner_player": self.mission.spec.owner_player,
                            "block_id": str(
                                chest_action.payload.get("block_id", "")
                            ),
                        },
                        depends_on=(chest_action.id,),
                        idempotency_key=(
                            f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                        ),
                    )
                )
                supply_dependency = action_id
            if (
                target_item == "rocket-silo"
                or bool(
                    self.stage.verification.get(
                        "register_supply",
                        False,
                    )
                )
            ):
                supply_action_id = f"register-supply-{target_item}-{index:02d}"
                actions.append(
                    PlanAction(
                        supply_action_id,
                        "register_supply",
                        f"Register the manufactured {target_item} buffer as "
                        "construction supply.",
                        {
                            "entity": str(chest_action.payload["entity"]),
                            "position": position,
                            "owner_player": self.mission.spec.owner_player,
                            "block_id": str(
                                chest_action.payload.get("block_id", "")
                            ),
                        },
                        depends_on=(supply_dependency,),
                        idempotency_key=(
                            f"{self.mission.spec.id}:{self.stage.id}:"
                            f"{supply_action_id}"
                        ),
                    )
                )
            if not batch_production:
                contracts.append(
                    {
                        "endpoint_id": endpoint_id,
                        "item": target_item,
                        "rate_per_minute": per_chest_rate,
                        "position": position,
                    }
                )
        verification = plan.verification or VerificationSpec(
            target_item,
            target_rate,
            target_rate * 0.9,
        )
        verification = replace(
            verification,
            domain="production-outputs",
            contracts={
                **verification.contracts,
                "endpoints": contracts,
                "pause_and_release_inputs_on_complete": batch_production,
            },
        )
        return replace(
            plan,
            actions=tuple(actions),
            work_packages=tuple(
                _make_work_packages(
                    actions,
                    self.catalog,
                    plan.anchor,
                    package_count=2,
                )
            ),
            verification=verification,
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
        action_id = "launch-rocket-0001"
        action = PlanAction(
            action_id,
            "launch_rocket",
            "Launch one rocket from the approved silo.",
            {
                "entity": "rocket-silo",
                "unit_number": int(silo.get("unit_number", 0)),
                "position": position.to_dict(),
                "owner_player": self.mission.spec.owner_player,
                "block_id": "rocket-launch",
                "role": "mission-launch",
            },
            risk=RiskLevel.MEDIUM,
            preconditions=(
                "approved_revision",
                "approved_mission_grant",
                "approved_silo_identity",
            ),
            idempotency_key=(
                f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
            ),
        )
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
                "One physical companion worker will order exactly one launch "
                "from the approved live rocket silo."
            ),
            actions=(action,),
            required_items={},
            acceptance_criteria=(
                "The approved silo accepts one launch order.",
                "The force rocket-launch statistic increases by at least one.",
            ),
            risk=RiskAssessment(
                RiskLevel.MEDIUM,
                ("Consumes one completed rocket.",),
            ),
            anchor=position,
            planner_version=self.id,
            work_packages=tuple(
                _make_work_packages(
                    [action],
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
                    "minimum_launches": 1,
                },
            ),
            revision_schema=3,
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


class GenericProductionCapabilityPlanner(
    SolidAssemblyCapabilityPlanner
):
    id = GenericProductionCompiler.id

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        planner: ProceduralPlanner,
        catalog_payload: dict[str, Any],
    ):
        super().__init__(
            mission,
            stage,
            snapshot,
            catalog,
            planner,
        )
        self.catalog_payload = catalog_payload
        self.compiler = GenericProductionCompiler(catalog, planner)

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        reasons: list[str] = []
        domain = str(
            sketch.strategy_preferences.get("domain", "")
        )
        if domain not in {
            "generic-production",
            GenericProductionCompiler.id,
        }:
            reasons.append(
                f"domain {domain or 'unspecified'} is not generic production"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append(
                "the first generic production compiler supports Nauvis only"
            )
        target = self._target(sketch)
        if not target:
            reasons.append(
                "generic production requires one final topology output"
            )
        elif target not in capabilities.recipes:
            reasons.append(
                f"recipe {target} is not currently unlocked"
            )

        source_ids = {
            str(value.get("id", ""))
            for value in (
                *self.snapshot.input_endpoints,
                *self.snapshot.fluid_endpoints,
            )
            if value.get("id")
        }
        reasons.extend(
            issue.message
            for issue in validate_generic_topology(
                sketch,
                capabilities,
                self.catalog_payload,
                material_source_ids=source_ids,
            )
            if issue.severity == "error"
        )
        if target and target in capabilities.recipes:
            target_rate = float(
                sketch.strategy_preferences.get(
                    "target_rate_per_minute",
                    sketch.acceptance_metrics.get(target, 0),
                )
            )
            if target_rate <= 0:
                target_rate = self._default_target_rate(target)
            try:
                self.compiler.graph(
                    target,
                    target_rate,
                    "nauvis",
                    item_terminals={
                        str(value.get("item", ""))
                        for value in self.snapshot.input_endpoints
                        if value.get("item")
                    },
                    fluid_terminals={
                        str(value.get("fluid", ""))
                        for value in self.snapshot.fluid_endpoints
                        if value.get("fluid")
                    },
                )
            except ValueError as exc:
                reasons.append(str(exc))
        return not reasons, tuple(dict.fromkeys(reasons))

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        target = self._target(sketch)
        target_rate = float(
            sketch.strategy_preferences.get(
                "target_rate_per_minute",
                sketch.acceptance_metrics.get(target, 0),
            )
        )
        if target_rate > 0:
            return super()._plan(sketch, capabilities)
        updated = replace(
            sketch,
            strategy_preferences={
                **sketch.strategy_preferences,
                "target_item": target,
                "target_rate_per_minute": self._default_target_rate(
                    target
                ),
            },
        )
        return super()._plan(updated, capabilities)

    def _compile_goal(self, goal: GoalSpec) -> PlanRevision:
        return self.compiler.compile(goal, self.snapshot)

    def _default_target_rate(self, target: str) -> float:
        recipe = self.catalog.recipe_for_product(target)
        if recipe is None:
            raise MissionStrategyRequired(
                f"no enabled recipe produces {target}"
            )
        machine = self.catalog.machine_for_category(
            recipe.category,
            "nauvis",
        )
        product = next(
            (
                value
                for value in recipe.products
                if value.name == target
            ),
            recipe.products[0],
        )
        return (
            60
            * machine.crafting_speed
            / recipe.energy
            * product.amount
        )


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
            reasons = [
                f"bounded survey has not found {name}" for name in missing
            ]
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
                reasons.append("no existing electric pole anchors are in the mission zone")
            if not producers:
                reasons.append("no existing electrical producer is in the mission zone")
            return not reasons, tuple(reasons)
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
            revision_schema=3,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote={
                "materials": {},
                "power_kw": 0,
                "area_tiles": 0,
            },
        )

    def verify(
        self,
        plan: PlanRevision,
        observation: dict[str, Any],
    ) -> dict[str, Any]:
        del plan
        return {"ok": bool(observation.get("contract_satisfied", False))}


class MiningCapabilityPlanner:
    id = "nauvis-mining-v1"
    rate_per_drill = 30.0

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
        reasons: list[str] = []
        if domain != "mining":
            reasons.append(f"domain {domain or 'unspecified'} is not mining")
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current mining compiler supports Nauvis only")
        if "electric-mining-drill" not in capabilities.entities:
            reasons.append("electric-mining-drill is not currently placeable")
        if not self._chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not self._pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        samples = (self.snapshot.site_context or {}).get(
            "resource_samples_by_name",
            {},
        )
        for item, rate in sorted(self._output_rates().items()):
            needed = math.ceil(rate / self._rate_per_drill(item))
            if len(samples.get(item, [])) < needed:
                reasons.append(
                    f"bounded survey has only {len(samples.get(item, []))} "
                    f"{item} samples for {needed} drills"
                )
        if not (self.snapshot.site_context or {}).get("power_poles"):
            reasons.append("mining stage has no existing power anchor")
        return not reasons, tuple(reasons)

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._plan(sketch, capabilities)
        drill_count = plan.required_items.get("electric-mining-drill", 0)
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=drill_count * 90.0,
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=900.0 - len(plan.actions) / 1000.0,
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
        contracts = plan.verification.contracts if plan.verification else {}
        registered = {
            str(value.get("id", "")) for value in observation.get("inputs", [])
        }
        expected = {
            str(value.get("endpoint_id", ""))
            for value in contracts.get("endpoints", [])
        }
        return {
            "ok": expected.issubset(registered),
            "missing_endpoints": sorted(expected - registered),
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        chest_name = self._chest_name(capabilities)
        pole_name = self._pole_name(capabilities)
        if not chest_name or not pole_name:
            raise MissionStrategyRequired(
                "mining requires a currently placeable chest and electric pole"
        )
        context = self.snapshot.site_context or {}
        samples_by_name = context.get("resource_samples_by_name", {})
        blocked = _site_blocked_tiles(context)
        drill_clearance = _site_blocked_tiles(context, padding=1)
        occupied: set[tuple[int, int]] = set()
        egress_tiles: set[tuple[int, int]] = set()
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        endpoint_contracts: list[dict[str, Any]] = []
        drill_positions: list[Position] = []

        def reserve_footprint(position: Position, radius: int) -> None:
            center_x, center_y = _position_tile(position)
            occupied.update(
                (x, y)
                for x in range(center_x - radius, center_x + radius + 1)
                for y in range(center_y - radius, center_y + radius + 1)
            )

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            depends_on: tuple[str, ...] = (),
        ) -> str:
            action_id = f"build-{len(actions):04d}-{entity}"
            payload = {
                "entity": entity,
                "item": entity,
                "position": position.to_dict(),
                "direction": direction,
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
            }
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    depends_on=depends_on,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": direction,
                    "role": role,
                    "block_id": block_id,
                }
            )
            required[entity] += 1
            return action_id

        for item, target_rate in sorted(self._output_rates().items()):
            rate_per_drill = self._rate_per_drill(item)
            count = math.ceil(target_rate / rate_per_drill)
            samples = [
                Position.from_dict(value.get("position"))
                for value in samples_by_name.get(item, [])
            ]
            selected: list[tuple[Position, Position, int]] = []
            for sample in sorted(samples, key=lambda value: (value.y, value.x)):
                center = Position(
                    math.floor(sample.x) + 0.5,
                    math.floor(sample.y) + 0.5,
                )
                if any(
                    max(abs(center.x - prior[0].x), abs(center.y - prior[0].y))
                    < 4
                    for prior in selected
                ):
                    continue
                drill_tiles = {
                    (x, y)
                    for x in range(
                        _position_tile(center)[0] - 1,
                        _position_tile(center)[0] + 2,
                    )
                    for y in range(
                        _position_tile(center)[1] - 1,
                        _position_tile(center)[1] + 2,
                    )
                }
                if drill_tiles & (
                    drill_clearance | occupied | egress_tiles
                ):
                    continue
                output_choice = None
                for direction, offset in (
                    (Direction.EAST, (2, 0)),
                    (Direction.WEST, (-2, 0)),
                    (Direction.SOUTH, (0, 2)),
                    (Direction.NORTH, (0, -2)),
                ):
                    chest = center.offset(*offset)
                    tile = _position_tile(chest)
                    direction_offset = {
                        Direction.EAST: (1, 0),
                        Direction.WEST: (-1, 0),
                        Direction.SOUTH: (0, 1),
                        Direction.NORTH: (0, -1),
                    }[direction]
                    candidate_egress = {
                        _position_tile(chest.offset(*direction_offset)),
                        _position_tile(
                            chest.offset(
                                direction_offset[0] * 2,
                                direction_offset[1] * 2,
                            )
                        ),
                    }
                    if (
                        tile not in blocked
                        and tile not in occupied
                        and tile not in drill_tiles
                        and tile not in egress_tiles
                        and candidate_egress.isdisjoint(
                            blocked | occupied | drill_tiles | egress_tiles
                        )
                    ):
                        output_choice = (
                            chest,
                            direction,
                            candidate_egress,
                        )
                        break
                if output_choice is None:
                    continue
                selected.append((center, output_choice[0], output_choice[1]))
                reserve_footprint(center, 1)
                occupied.add(_position_tile(output_choice[0]))
                egress_tiles.update(output_choice[2])
                if len(selected) >= count:
                    break
            if len(selected) < count:
                raise MissionStrategyRequired(
                    f"could not place {count} non-overlapping {item} drills "
                    "inside the surveyed resource patch"
                )
            for index, (drill, chest, direction) in enumerate(selected, start=1):
                block_id = f"mining-{item}-{index:02d}"
                direction_offset = {
                    Direction.EAST: (1, 0),
                    Direction.WEST: (-1, 0),
                    Direction.SOUTH: (0, 1),
                    Direction.NORTH: (0, -1),
                }[direction]
                egress_inserter_position = chest.offset(*direction_offset)
                egress_belt_position = chest.offset(
                    direction_offset[0] * 2,
                    direction_offset[1] * 2,
                )
                drill_action = add_build(
                    "electric-mining-drill",
                    drill,
                    direction,
                    f"mine:{item}",
                    block_id,
                )
                chest_action = add_build(
                    chest_name,
                    chest,
                    Direction.NORTH,
                    f"buffer:{item}",
                    block_id,
                    (drill_action,),
                )
                endpoint_id = (
                    f"fc-mission-input-{self.mission.spec.id}-"
                    f"{self.stage.id}-{item}-{index:02d}"
                )
                register_id = f"register-{item}-{index:02d}"
                actions.append(
                    PlanAction(
                        register_id,
                        "register_input",
                        f"Register {item} mining buffer.",
                        {
                            "endpoint_id": endpoint_id,
                            "entity": chest_name,
                            "item": item,
                            "rate_per_minute": rate_per_drill,
                            "position": chest.to_dict(),
                            "owner_player": self.mission.spec.owner_player,
                            "block_id": block_id,
                            "egress_direction": direction,
                            "egress_inserter_position": (
                                egress_inserter_position.to_dict()
                            ),
                            "egress_belt_position": (
                                egress_belt_position.to_dict()
                            ),
                        },
                        depends_on=(chest_action,),
                        idempotency_key=(
                            f"{self.mission.spec.id}:{self.stage.id}:{register_id}"
                        ),
                    )
                )
                endpoint_contracts.append(
                    {
                        "endpoint_id": endpoint_id,
                        "item": item,
                        "rate_per_minute": rate_per_drill,
                        "position": chest.to_dict(),
                        "egress_direction": direction,
                        "egress_inserter_position": (
                            egress_inserter_position.to_dict()
                        ),
                        "egress_belt_position": egress_belt_position.to_dict(),
                    }
                )
                drill_positions.append(drill)

        pole_spec = self.catalog.entities.get(pole_name)
        wire_distance = (
            max(4.0, pole_spec.max_wire_distance - 0.5)
            if pole_spec
            else 6.0
        )
        pole_records = tuple(context.get("power_poles", []))
        anchor_record = min(
            pole_records,
            key=lambda value: min(
                _distance_squared(
                    Position.from_dict(value.get("position")),
                    drill,
                )
                for drill in drill_positions
            ),
        )
        power_anchor = Position.from_dict(anchor_record.get("position"))
        anchor_network_id = int(
            anchor_record.get("electric_network_id", 0) or 0
        )
        powered_poles = tuple(
            Position.from_dict(value.get("position"))
            for value in pole_records
            if (
                anchor_network_id == 0
                or int(value.get("electric_network_id", 0) or 0)
                == anchor_network_id
            )
        )
        supply_radius = (
            max(1.0, pole_spec.supply_area_distance + 1.0)
            if pole_spec
            else 3.0
        )

        def pole_covers_drill(pole: Position, drill: Position) -> bool:
            return (
                abs(pole.x - drill.x) <= supply_radius
                and abs(pole.y - drill.y) <= supply_radius
            )

        pole_targets: list[Position] = []
        for drill in drill_positions:
            if any(
                pole_covers_drill(pole, drill)
                for pole in (*powered_poles, *pole_targets)
            ):
                continue
            target = None
            for offset_x, offset_y in ((0, 3), (3, 0), (0, -3), (-3, 0)):
                candidate = drill.offset(offset_x, offset_y)
                tile = _position_tile(candidate)
                if (
                    tile not in occupied
                    and tile not in blocked
                    and tile not in egress_tiles
                ):
                    target = candidate
                    break
            if target is None:
                raise MissionStrategyRequired(
                    f"no collision-free pole position covers mining drill at "
                    f"{drill.x:g},{drill.y:g}"
                )
            pole_targets.append(target)
            occupied.add(_position_tile(target))

        existing_poles = {
            _position_tile(position) for position in powered_poles
        }
        planned_poles: dict[tuple[int, int], str] = {}
        network_points = list(powered_poles) or [power_anchor]
        for target in sorted(
            pole_targets,
            key=lambda value: (value.y, value.x),
        ):
            connection = min(
                network_points,
                key=lambda value: (
                    _distance_squared(value, target),
                    value.y,
                    value.x,
                ),
            )
            previous_action = planned_poles.get(
                _position_tile(connection),
                "",
            )
            for point in _straight_pole_chain(
                connection,
                target,
                wire_distance,
            ):
                snapped = Position(
                    math.floor(point.x) + 0.5,
                    math.floor(point.y) + 0.5,
                )
                chosen = None
                for offset_x, offset_y in (
                    (0, 0),
                    (1, 0),
                    (-1, 0),
                    (0, 1),
                    (0, -1),
                    (1, 1),
                    (-1, -1),
                ):
                    candidate = snapped.offset(offset_x, offset_y)
                    tile = _position_tile(candidate)
                    if tile in existing_poles:
                        chosen = None
                        break
                    if tile not in blocked and (
                        tile not in occupied or tile == _position_tile(target)
                    ) and tile not in egress_tiles:
                        chosen = candidate
                        break
                if chosen is None:
                    continue
                tile = _position_tile(chosen)
                action_id = planned_poles.get(tile)
                if action_id is None:
                    dependencies = (previous_action,) if previous_action else ()
                    action_id = add_build(
                        pole_name,
                        chosen,
                        Direction.NORTH,
                        "mining-power",
                        "mining-power",
                        dependencies,
                    )
                    planned_poles[tile] = action_id
                    occupied.add(tile)
                previous_action = action_id
                if not any(
                    _position_tile(value) == tile
                    for value in network_points
                ):
                    network_points.append(chosen)

        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        mining_targets = tuple(
            VerificationTarget(
                item,
                rate,
                rate * 0.9,
                "final",
            )
            for item, rate in sorted(self._output_rates().items())
        )
        verification = VerificationSpec(
            mining_targets[0].item,
            mining_targets[0].target_rate_per_minute,
            mining_targets[0].minimum_rate_per_minute,
            targets=mining_targets,
            domain="mining-outputs",
            contracts={"endpoints": endpoint_contracts},
        )
        quote = {
            "materials": dict(required),
            "power_kw": required["electric-mining-drill"] * 90.0,
            "area_tiles": _area_for_previews(previews),
        }
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Capability-aware electric mining cells with physical output "
                "buffers and registered stage contracts."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every approved mining drill and output chest exists and is powered.",
                "Every output chest is registered at its deterministic ore rate.",
                "Both physical workers commit construction actions.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=power_anchor,
            expected_metrics=self._output_rates(),
            planner_version=self.id,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=3,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _output_rates(self) -> dict[str, float]:
        return {
            str(item): float(rate)
            for item, rate in (
                self.stage.verification.get("output_rates") or {}
            ).items()
        }

    def _rate_per_drill(self, item: str) -> float:
        drill = self.catalog.entities.get("electric-mining-drill")
        mining_speed = (
            drill.mining_speed
            if drill is not None and drill.mining_speed > 0
            else 0.5
        )
        resource = self.catalog.resources.get(item)
        if resource is None:
            return self.rate_per_drill
        output = sum(
            product.amount * product.probability
            for product in resource.products
            if product.type == "item" and product.name == item
        )
        if output <= 0:
            output = 1.0
        return mining_speed / resource.mining_time * output * 60

    @staticmethod
    def _chest_name(capabilities: CapabilitySnapshot) -> str:
        return next(
            (
                name
                for name in ("steel-chest", "iron-chest", "wooden-chest")
                if name in capabilities.entities
            ),
            "",
        )

    @staticmethod
    def _pole_name(capabilities: CapabilitySnapshot) -> str:
        return next(
            (
                name
                for name in (
                    "substation",
                    "medium-electric-pole",
                    "small-electric-pole",
                )
                if name in capabilities.entities
            ),
            "",
        )


class SmeltingCapabilityPlanner:
    id = "nauvis-smelting-v1"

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
        reasons: list[str] = []
        if domain != "smelting":
            reasons.append(f"domain {domain or 'unspecified'} is not smelting")
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current smelting compiler supports Nauvis only")
        furnace = self._furnace_name(capabilities)
        chest = MiningCapabilityPlanner._chest_name(capabilities)
        pole = MiningCapabilityPlanner._pole_name(capabilities)
        for entity in ("transport-belt", "inserter"):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if not furnace:
            reasons.append("no currently placeable furnace is available")
        if not chest:
            reasons.append("no currently placeable output chest is available")
        if not pole:
            reasons.append("no currently placeable electric pole is available")
        endpoints = self._endpoints()
        try:
            requirements = self._input_requirements(furnace)
        except MissionStrategyRequired as exc:
            reasons.append(str(exc))
            requirements = {}
        for item, required_rate in sorted(requirements.items()):
            available_rate = sum(
                endpoint.rate_per_minute
                for endpoint in endpoints
                if endpoint.item == item
            )
            if available_rate + 1e-6 < required_rate:
                reasons.append(
                    f"{item} inputs provide {available_rate:g}/min; "
                    f"smelting requires {required_rate:g}/min"
                )
        if not (self.snapshot.site_context or {}).get("power_poles"):
            reasons.append("smelting stage has no existing power anchor")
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
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=850.0 - len(plan.actions) / 1000.0,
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
        measured = observation.get("measured_rates") or {}
        targets = plan.verification.targets if plan.verification else ()
        deficient = {
            target.item: float(measured.get(target.item, 0))
            for target in targets
            if float(measured.get(target.item, 0))
            < target.minimum_rate_per_minute
        }
        return {"ok": not deficient, "deficient": deficient}

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
        *,
        rejected_layout_rows: tuple[float, ...] = (),
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        furnace_name = self._furnace_name(capabilities)
        chest_name = MiningCapabilityPlanner._chest_name(capabilities)
        pole_name = MiningCapabilityPlanner._pole_name(capabilities)
        if not furnace_name or not chest_name or not pole_name:
            raise MissionStrategyRequired(
                "smelting requires a currently placeable furnace, chest, and pole"
            )
        context = self.snapshot.site_context or {}
        endpoints = self._endpoints()
        outputs = self._output_rates()
        row_inputs = {
            output_item: self._smelting_input(output_item)
            for output_item in outputs
        }
        if len(set(row_inputs.values())) != len(row_inputs):
            raise MissionStrategyRequired(
                "the current smelting compiler requires one dedicated input "
                "item per output row"
            )
        furnace_rates = {
            item: self._furnace_rate(furnace_name, item)
            for item in outputs
        }
        furnace_spec = self.catalog.machines.get(furnace_name)
        even_furnace = bool(
            furnace_spec
            and (
                furnace_spec.width % 2 == 0
                or furnace_spec.height % 2 == 0
            )
        )
        counts = {
            item: math.ceil(rate / furnace_rates[item])
            for item, rate in outputs.items()
        }
        zone = self.mission.envelope.expansion_zones[0]
        bounds = dict(zone.get("area") or zone)
        required_input_items = {*row_inputs.values(), "coal"}
        relevant_endpoints = [
            endpoint
            for endpoint in endpoints
            if endpoint.item in required_input_items
        ]
        available_relevant_endpoints = [
            endpoint
            for endpoint in relevant_endpoints
            if endpoint.available_rate > 1e-6
        ]

        def placement_sources(item: str) -> list[InputEndpoint]:
            available = [
                endpoint
                for endpoint in available_relevant_endpoints
                if endpoint.item == item
            ]
            return available or [
                endpoint
                for endpoint in relevant_endpoints
                if endpoint.item == item
            ]

        source_x_by_item = {
            item: sum(
                endpoint.position.x for endpoint in placement_sources(item)
            )
            / len(placement_sources(item))
            for item in row_inputs.values()
        }
        source_y_by_item = {
            item: sum(
                endpoint.position.y for endpoint in placement_sources(item)
            )
            / len(placement_sources(item))
            for item in row_inputs.values()
        }
        ordered_outputs = tuple(
            sorted(
                outputs,
                key=lambda item: (
                    source_x_by_item[row_inputs[item]],
                    source_y_by_item[row_inputs[item]],
                    item,
                ),
            )
        )
        lane_spacing = 6
        row_spacing = 12
        output_chest_counts = {
            item: max(1, math.ceil(rate / 45.0))
            for item, rate in outputs.items()
        }
        right_extent = max(
            (counts[item] - 1) * lane_spacing
            + 3
            + (output_chest_counts[item] - 1) * 4
            + 2
            for item in ordered_outputs
        )
        source_min_x = min(
            endpoint.position.x
            for endpoint in (
                available_relevant_endpoints or relevant_endpoints
            )
        )
        anchor_x = min(
            float(bounds["right_bottom_x"]) - right_extent - 8,
            max(float(bounds["left_top_x"]) + 8, source_min_x + 24),
        )
        if anchor_x < float(bounds["left_top_x"]) + 8:
            raise MissionStrategyRequired(
                "the approved zone is not wide enough for starter smelting"
            )
        zone_center_y = (
            float(bounds["left_top_y"]) + float(bounds["right_bottom_y"])
        ) / 2
        source_ys = sorted(
            endpoint.position.y
            for endpoint in (
                available_relevant_endpoints or relevant_endpoints
            )
        )
        source_center_y = source_ys[len(source_ys) // 2]
        if abs(source_center_y - zone_center_y) > 64:
            center_y = source_center_y + (
                -48 if source_center_y > zone_center_y else 48
            )
        else:
            center_y = zone_center_y
        center_y = min(
            float(bounds["right_bottom_y"]) - 8,
            max(float(bounds["left_top_y"]) + 8, center_y),
        )
        blocked_world = _site_blocked_tiles(context)

        def fixed_layout_tiles(candidate_y: float) -> set[tuple[int, int]]:
            fixed: set[tuple[int, int]] = set()
            candidate_x = math.floor(anchor_x) + 0.5
            output_inserter_offset = 1 if even_furnace else 2
            output_belt_offset = output_inserter_offset + 1
            for row_index, output_item in enumerate(ordered_outputs):
                row_center_y = candidate_y + row_index * row_spacing
                input_y = row_center_y - 3
                output_y = row_center_y + output_belt_offset
                last_lane_x = (
                    candidate_x
                    + (counts[output_item] - 1) * lane_spacing
                )
                for index in range(counts[output_item]):
                    lane = Position(
                        candidate_x + index * lane_spacing,
                        row_center_y,
                    )
                    center = (
                        lane.offset(-0.5, -0.5)
                        if even_furnace
                        else lane
                    )
                    center_x, center_tile_y = _position_tile(center)
                    machine_left = center_x - furnace_spec.width // 2
                    machine_top = center_tile_y - furnace_spec.height // 2
                    fixed.update(
                        (x, y)
                        for x in range(
                            machine_left,
                            machine_left + furnace_spec.width,
                        )
                        for y in range(
                            machine_top,
                            machine_top + furnace_spec.height,
                        )
                    )
                    fixed.add(_position_tile(lane.offset(0, -2)))
                    fixed.add(
                        _position_tile(
                            lane.offset(0, output_inserter_offset)
                        )
                    )
                for tile_x in range(
                    math.floor(candidate_x - 4),
                    math.floor(last_lane_x) + 1,
                ):
                    fixed.add((tile_x, math.floor(input_y)))
                last_collector_x = (
                    last_lane_x
                    + 3
                    + (output_chest_counts[output_item] - 1) * 4
                )
                for tile_x in range(
                    math.floor(candidate_x),
                    math.floor(last_collector_x) + 1,
                ):
                    fixed.add((tile_x, math.floor(output_y)))
                for collector_index in range(
                    output_chest_counts[output_item]
                ):
                    collector_x = last_lane_x + 3 + collector_index * 4
                    collector = Position(collector_x, output_y)
                    chest = collector.offset(0, 2)
                    fixed.add(_position_tile(collector.offset(0, 1)))
                    fixed.add(_position_tile(chest))
                    fixed.add(_position_tile(chest.offset(0, 1)))
                    fixed.add(_position_tile(chest.offset(0, 2)))
            return fixed

        for rejected_y in rejected_layout_rows:
            blocked_world.update(fixed_layout_tiles(rejected_y))

        layout_height = (len(ordered_outputs) - 1) * row_spacing
        preferred_row_y = (
            math.floor(center_y - layout_height / 2) + 0.5
        )
        row_y = None
        minimum_row_y = (
            math.floor(float(bounds["left_top_y"]) + 4) + 0.5
        )
        maximum_row_y = (
            math.floor(
                float(bounds["right_bottom_y"])
                - layout_height
                - 8
            )
            + 0.5
        )
        nearby_offsets = (
            0,
            -1,
            1,
            -2,
            2,
            -3,
            3,
            -4,
            4,
            -6,
            6,
            -8,
            8,
            -12,
            12,
            -16,
            16,
        )
        candidate_rows = {
            preferred_row_y + offset
            for offset in nearby_offsets
        }
        candidate_rows.update(
            minimum_row_y + offset
            for offset in range(
                0,
                max(0, math.floor(maximum_row_y - minimum_row_y)) + 1,
                8,
            )
        )
        for candidate_y in sorted(
            candidate_rows,
            key=lambda value: (
                abs(value - preferred_row_y),
                value,
            ),
        ):
            if any(
                abs(candidate_y - rejected_y) <= layout_height + 4
                for rejected_y in rejected_layout_rows
            ):
                continue
            if (
                candidate_y - 4 < float(bounds["left_top_y"])
                or candidate_y + layout_height + 8
                > float(bounds["right_bottom_y"])
            ):
                continue
            if fixed_layout_tiles(candidate_y).isdisjoint(blocked_world):
                row_y = candidate_y
                break
        if row_y is None:
            raise MissionStrategyRequired(
                "no collision-free compact smelting row is available"
            )

        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        belt_items: dict[tuple[int, int], str] = {}
        egress_tiles: set[tuple[int, int]] = set()
        protected_endpoint_egress: set[tuple[int, int]] = set()
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        underground_types: dict[tuple[int, int], str] = {}
        underground_tunnels = {
            (tile[0], tile[1], axis)
            for value in context.get("blockers", [])
            if str(value.get("name", "")) == "underground-belt"
            for tile in (
                _position_tile(Position.from_dict(value.get("position"))),
            )
            for axis in (0, 1)
        }
        output_contracts: list[dict[str, Any]] = []

        def reserve_machine(position: Position) -> None:
            tile_x, tile_y = _position_tile(position)
            machine_left = tile_x - furnace_spec.width // 2
            machine_top = tile_y - furnace_spec.height // 2
            occupied.update(
                (x, y)
                for x in range(
                    machine_left,
                    machine_left + furnace_spec.width,
                )
                for y in range(
                    machine_top,
                    machine_top + furnace_spec.height,
                )
            )

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            recipe: str = "",
            depends_on: tuple[str, ...] = (),
            belt_to_ground_type: str = "",
        ) -> str:
            tile = _position_tile(position)
            belt_item = (
                role.split(":", 1)[1]
                if entity in {"transport-belt", "underground-belt"}
                and ":" in role
                else ""
            )
            if tile in egress_tiles:
                raise MissionStrategyRequired(
                    "smelting layout occupies reserved output egress at "
                    f"{tile[0]},{tile[1]}"
                )
            existing = entity_at.get(tile)
            if existing is not None:
                if existing[0] != entity:
                    raise MissionStrategyRequired(
                        f"smelting layout collision at {tile[0]},{tile[1]}: "
                        f"{existing[0]} conflicts with {entity}"
                    )
                if (
                    entity in {"transport-belt", "underground-belt"}
                    and belt_items.get(tile, belt_item) != belt_item
                ):
                    raise MissionStrategyRequired(
                        "smelting material belts collide at "
                        f"{tile[0]},{tile[1]}"
                    )
                if (
                    entity == "underground-belt"
                    and underground_types.get(tile, belt_to_ground_type)
                    != belt_to_ground_type
                ):
                    raise MissionStrategyRequired(
                        "smelting underground endpoints collide at "
                        f"{tile[0]},{tile[1]}"
                    )
                return existing[1]
            if tile in blocked_world:
                raise MissionStrategyRequired(
                    f"existing structure blocks smelting at {tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            payload: dict[str, Any] = {
                "entity": entity,
                "item": entity,
                "position": position.to_dict(),
                "direction": direction,
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
            }
            if recipe:
                payload["recipe"] = recipe
            if belt_to_ground_type:
                payload["belt_to_ground_type"] = belt_to_ground_type
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    depends_on=depends_on,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": direction,
                    "role": role,
                    "block_id": block_id,
                    **(
                        {"belt_to_ground_type": belt_to_ground_type}
                        if belt_to_ground_type
                        else {}
                    ),
                }
            )
            required[entity] += 1
            entity_at[tile] = (entity, action_id)
            if entity in {"transport-belt", "underground-belt"}:
                belt_tiles.add(tile)
                belt_items[tile] = belt_item
                if belt_to_ground_type:
                    underground_types[tile] = belt_to_ground_type
            else:
                occupied.add(tile)
            return action_id

        row_starts: dict[str, Position] = {}
        base_x = math.floor(anchor_x) + 0.5
        output_inserter_offset = 1 if even_furnace else 2
        output_belt_offset = output_inserter_offset + 1
        row_centers = {
            output_item: row_y + row_index * row_spacing
            for row_index, output_item in enumerate(ordered_outputs)
        }
        coal_row_targets: dict[str, Position] = {}

        for output_item in ordered_outputs:
            input_item = row_inputs[output_item]
            row_center_y = row_centers[output_item]
            input_y = row_center_y - 3
            output_y = row_center_y + output_belt_offset
            mixed_item = "+".join(sorted((input_item, "coal")))
            last_lane_x = (
                base_x + (counts[output_item] - 1) * lane_spacing
            )
            row_starts[output_item] = Position(base_x - 4, input_y)
            coal_row_targets[output_item] = Position(base_x - 2, input_y)
            input_belts: dict[int, str] = {}
            for tile_x in range(
                math.floor(row_starts[output_item].x),
                math.floor(last_lane_x) + 1,
            ):
                input_belts[tile_x] = add_build(
                    "transport-belt",
                    Position(tile_x + 0.5, input_y),
                    Direction.EAST,
                    f"mixed-input:{mixed_item}",
                    f"smelting-{input_item}",
                )

            last_collector_x = (
                last_lane_x
                + 3
                + (output_chest_counts[output_item] - 1) * 4
            )
            output_belts: dict[int, str] = {}
            for tile_x in range(
                math.floor(base_x),
                math.floor(last_collector_x) + 1,
            ):
                output_belts[tile_x] = add_build(
                    "transport-belt",
                    Position(tile_x + 0.5, output_y),
                    Direction.EAST,
                    f"output-belt:{output_item}",
                    f"smelting-output-{output_item}",
                )

            for index in range(counts[output_item]):
                lane = Position(
                    base_x + index * lane_spacing,
                    row_center_y,
                )
                center = (
                    lane.offset(-0.5, -0.5)
                    if even_furnace
                    else lane
                )
                block_id = f"smelting-{output_item}-{index + 1:02d}"
                reserve_machine(center)
                furnace = add_build(
                    furnace_name,
                    center,
                    Direction.NORTH,
                    f"furnace:{output_item}",
                    block_id,
                    recipe=output_item,
                )
                feed_belt = input_belts[math.floor(lane.x)]
                add_build(
                    "inserter",
                    lane.offset(0, -2),
                    Direction.NORTH,
                    f"feed:{mixed_item}",
                    block_id,
                    depends_on=(furnace, feed_belt),
                )
                output_belt = output_belts[math.floor(lane.x)]
                add_build(
                    "inserter",
                    lane.offset(0, output_inserter_offset),
                    Direction.NORTH,
                    f"output:{output_item}",
                    block_id,
                    depends_on=(furnace, output_belt),
                )

            per_chest_rate = (
                outputs[output_item] / output_chest_counts[output_item]
            )
            for collector_index in range(
                output_chest_counts[output_item]
            ):
                collector_x = (
                    last_lane_x + 3 + collector_index * 4
                )
                block_id = (
                    f"smelting-{output_item}-buffer-"
                    f"{collector_index + 1:02d}"
                )
                collector_inserter = add_build(
                    "inserter",
                    Position(collector_x, output_y + 1),
                    Direction.NORTH,
                    f"collect:{output_item}",
                    block_id,
                    depends_on=(
                        output_belts[math.floor(collector_x)],
                    ),
                )
                output_chest_position = Position(
                    collector_x,
                    output_y + 2,
                )
                output_chest = add_build(
                    chest_name,
                    output_chest_position,
                    Direction.NORTH,
                    f"buffer:{output_item}",
                    block_id,
                    depends_on=(collector_inserter,),
                )
                egress_inserter_position = output_chest_position.offset(0, 1)
                egress_belt_position = output_chest_position.offset(0, 2)
                egress_tiles.update(
                    {
                        _position_tile(egress_inserter_position),
                        _position_tile(egress_belt_position),
                    }
                )
                endpoint_id = (
                    f"fc-mission-input-{self.mission.spec.id}-"
                    f"{self.stage.id}-{output_item}-"
                    f"{collector_index + 1:02d}"
                )
                register_id = (
                    f"register-{output_item}-{collector_index + 1:02d}"
                )
                actions.append(
                    PlanAction(
                        register_id,
                        "register_input",
                        f"Register {output_item} smelting buffer.",
                        {
                            "endpoint_id": endpoint_id,
                            "entity": chest_name,
                            "item": output_item,
                            "rate_per_minute": per_chest_rate,
                            "position": output_chest_position.to_dict(),
                            "owner_player": self.mission.spec.owner_player,
                            "block_id": block_id,
                            "egress_direction": Direction.SOUTH,
                            "egress_inserter_position": (
                                egress_inserter_position.to_dict()
                            ),
                            "egress_belt_position": (
                                egress_belt_position.to_dict()
                            ),
                        },
                        depends_on=(output_chest,),
                        idempotency_key=(
                            f"{self.mission.spec.id}:{self.stage.id}:"
                            f"{register_id}"
                        ),
                    )
                )
                output_contracts.append(
                    {
                        "endpoint_id": endpoint_id,
                        "item": output_item,
                        "rate_per_minute": per_chest_rate,
                        "position": output_chest_position.to_dict(),
                        "egress_direction": Direction.SOUTH,
                        "egress_inserter_position": (
                            egress_inserter_position.to_dict()
                        ),
                        "egress_belt_position": egress_belt_position.to_dict(),
                    }
                )

        used_inputs: list[InputEndpoint] = []
        requirements = self._input_requirements(furnace_name)
        allocations = list(ProceduralPlanner._allocate_inputs(
            endpoints,
            {
                item: rate
                for item, rate in requirements.items()
                if item != "coal"
            },
        ))
        coal_endpoints = [
            endpoint for endpoint in endpoints if endpoint.item == "coal"
        ]
        coal_remaining_capacity = {
            endpoint.id: endpoint.available_rate
            for endpoint in coal_endpoints
        }
        coal_allocated: Counter[str] = Counter()
        coal_routes_by_output: dict[str, list[InputEndpoint]] = {}
        endpoint_uses: Counter[str] = Counter()
        coal_per_furnace = 90 * 60 / 4_000
        for output_item in ordered_outputs:
            remaining = counts[output_item] * coal_per_furnace
            routed: list[InputEndpoint] = []
            for _ in range(4):
                for endpoint in sorted(
                    coal_endpoints,
                    key=lambda value: (
                        value.allocated_rate_per_minute > 1e-6,
                        endpoint_uses[value.id],
                        value.position.y,
                        value.position.x,
                        value.id,
                    ),
                ):
                    available = coal_remaining_capacity[endpoint.id]
                    take = min(45.0, available, remaining)
                    if take <= 1e-6:
                        continue
                    routed.append(endpoint)
                    endpoint_uses[endpoint.id] += 1
                    coal_allocated[endpoint.id] += take
                    coal_remaining_capacity[endpoint.id] -= take
                    remaining -= take
                    if remaining <= 1e-6:
                        break
                if remaining <= 1e-6:
                    break
            if remaining > 1e-6:
                raise MissionStrategyRequired(
                    f"coal endpoints cannot provide enough independent "
                    f"extraction capacity for {output_item}; missing "
                    f"{remaining:g}/min"
                )
            coal_routes_by_output[output_item] = routed
        allocations.extend(
            InputAllocation(
                endpoint.id,
                "coal",
                endpoint.rate_per_minute,
                endpoint.available_rate,
                coal_allocated[endpoint.id],
            )
            for endpoint in coal_endpoints
        )
        allocations = tuple(allocations)
        allocated_by_endpoint = {
            allocation.endpoint_id: allocation.allocated_rate_per_minute
            for allocation in allocations
        }

        def route_inputs(
            item: str,
            item_endpoints: list[InputEndpoint],
            target: Position,
            belt_material: str,
        ) -> None:
            def outside_corridor_path(
                start: Position,
                goal: Position,
                blocked: set[tuple[int, int]],
                limit: int,
            ) -> list[Position]:
                start_tile = _position_tile(start)
                goal_tile = _position_tile(goal)
                for offset in (12, 20, 28):
                    corridor_x = min(start_tile[0], goal_tile[0]) - offset
                    first_goal = Position(corridor_x, start_tile[1])
                    second_goal = Position(corridor_x, goal_tile[1])
                    first = _bounded_path(start, first_goal, blocked, limit)
                    if not first:
                        continue
                    first_tiles = {
                        _position_tile(position)
                        for position in first[:-1]
                    }
                    second = _bounded_path(
                        first_goal,
                        second_goal,
                        blocked | first_tiles,
                        limit,
                    )
                    if not second:
                        continue
                    second_tiles = {
                        _position_tile(position)
                        for position in second[:-1]
                    }
                    third = _bounded_path(
                        second_goal,
                        goal,
                        blocked | first_tiles | second_tiles,
                        limit,
                    )
                    if not third:
                        continue
                    path = first + second[1:] + third[1:]
                    if len(path) <= limit:
                        return path
                return []

            network_targets = [target]
            collector_active = False
            collector_note = "not-attempted"
            endpoint_escape_tiles: dict[str, set[tuple[int, int]]] = {}
            for endpoint in endpoints:
                if (
                    endpoint.egress_inserter_position is not None
                    and endpoint.egress_belt_position is not None
                ):
                    direction = (
                        endpoint.egress_direction
                        if endpoint.egress_direction is not None
                        else endpoint.direction
                    )
                    dx, dy = {
                        Direction.NORTH: (0, -1),
                        Direction.EAST: (1, 0),
                        Direction.SOUTH: (0, 1),
                        Direction.WEST: (-1, 0),
                    }.get(direction, (1, 0))
                    escape_lane = {
                        _position_tile(
                            endpoint.position.offset(
                                dx * distance,
                                dy * distance,
                            )
                        )
                        for distance in range(1, 5)
                    }
                    endpoint_escape_tiles[endpoint.id] = {
                        (tile[0] + offset_x, tile[1] + offset_y)
                        for tile in escape_lane
                        for offset_x, offset_y in (
                            (0, 0),
                            (1, 0),
                            (-1, 0),
                            (0, 1),
                            (0, -1),
                        )
                    }
                else:
                    endpoint_escape_tiles[endpoint.id] = {
                        _position_tile(endpoint.position.offset(dx, dy))
                        for axis_x, axis_y in (
                            (1, 0),
                            (-1, 0),
                            (0, 1),
                            (0, -1),
                        )
                        for distance in (1, 2)
                        for dx, dy in (
                            (axis_x * distance, axis_y * distance),
                        )
                    }
            all_endpoint_escapes = {
                tile
                for tiles in endpoint_escape_tiles.values()
                for tile in tiles
            }
            protected_endpoint_egress.update(all_endpoint_escapes)
            collector_foreign_halo = {
                neighbor
                for tile, existing_material in belt_items.items()
                if existing_material != belt_material
                for neighbor in (
                    tile,
                    (tile[0] + 1, tile[1]),
                    (tile[0] - 1, tile[1]),
                    (tile[0], tile[1] + 1),
                    (tile[0], tile[1] - 1),
                )
            }
            if len(item_endpoints) >= 3:
                collector_note = "no-clear-line"
                source_tiles = [
                    _position_tile(endpoint.position)
                    for endpoint in item_endpoints
                ]
                minimum_x = min(tile[0] for tile in source_tiles)
                maximum_x = max(tile[0] for tile in source_tiles)
                minimum_y = min(tile[1] for tile in source_tiles)
                maximum_y = max(tile[1] for tile in source_tiles)
                horizontal_bank = (
                    maximum_x - minimum_x >= maximum_y - minimum_y
                )
                collector_positions: list[Position] = []
                for offset in (4, 6, 8, 10):
                    if horizontal_bank:
                        collector_y = (
                            minimum_y - offset
                            if target.y <= (minimum_y + maximum_y) / 2
                            else maximum_y + offset
                        )
                        collector_start = Position(minimum_x, collector_y)
                        collector_end = Position(maximum_x + 2, collector_y)
                    else:
                        collector_x = (
                            maximum_x + offset
                            if target.x >= (minimum_x + maximum_x) / 2
                            else minimum_x - offset
                        )
                        collector_start = Position(collector_x, minimum_y)
                        collector_end = Position(collector_x, maximum_y + 2)
                    collector_blocked = (
                        blocked_world
                        | occupied
                        | belt_tiles
                        | collector_foreign_halo
                        | egress_tiles
                        | all_endpoint_escapes
                    )
                    collector_limit = _maximum_route_tiles(
                        collector_start,
                        collector_end,
                    )
                    if (
                        _position_tile(collector_start) in collector_blocked
                        or _position_tile(collector_end) in collector_blocked
                    ):
                        continue
                    candidate_path = _bounded_path(
                        collector_start,
                        collector_end,
                        collector_blocked,
                        collector_limit,
                    )
                    if not candidate_path:
                        continue
                    collector_positions = [
                        Position(
                            math.floor(position.x) + 0.5,
                            math.floor(position.y) + 0.5,
                        )
                        for position in candidate_path
                    ]
                    break
                if collector_positions:
                    exit_position = min(
                        (
                            collector_positions[0],
                            collector_positions[-1],
                        ),
                        key=lambda position: (
                            _distance_squared(position, target),
                            position.y,
                            position.x,
                        ),
                    )
                    collector_tiles = {
                        _position_tile(position)
                        for position in collector_positions
                    }
                    collector_route_blocked = (
                        blocked_world
                        | occupied
                        | belt_tiles
                        | collector_foreign_halo
                        | egress_tiles
                        | all_endpoint_escapes
                        | (collector_tiles - {_position_tile(exit_position)})
                    ) - {_position_tile(target)}
                    collector_limit = _maximum_route_tiles(
                        exit_position,
                        target,
                    )
                    collector_route = _bounded_path(
                        exit_position,
                        target,
                        collector_route_blocked,
                        collector_limit,
                    )
                    if collector_route:
                        collector_note = (
                            f"{_position_tile(exit_position)}->"
                            f"{_position_tile(target)}"
                        )
                        previous = ""
                        for path_index, point in enumerate(
                            collector_route[:-1]
                        ):
                            following = collector_route[path_index + 1]
                            normalized = Position(
                                math.floor(point.x) + 0.5,
                                math.floor(point.y) + 0.5,
                            )
                            previous = add_build(
                                "transport-belt",
                                normalized,
                                _direction_between(
                                    _position_tile(point),
                                    _position_tile(following),
                                ),
                                f"collector-route:{belt_material}",
                                f"collector-{item}",
                                depends_on=((previous,) if previous else ()),
                            )
                        exit_tile = _position_tile(exit_position)
                        exit_index = (
                            0
                            if exit_position == collector_positions[0]
                            else len(collector_positions) - 1
                        )
                        for collector_index, position in enumerate(
                            collector_positions
                        ):
                            tile = _position_tile(position)
                            if tile == exit_tile:
                                continue
                            next_position = collector_positions[
                                collector_index - 1
                                if exit_index == 0
                                else collector_index + 1
                            ]
                            direction = _direction_between(
                                tile,
                                _position_tile(next_position),
                            )
                            add_build(
                                "transport-belt",
                                position,
                                direction,
                                f"collector:{belt_material}",
                                f"collector-{item}",
                            )
                        network_targets = list(collector_positions)
                        network_targets.extend(collector_route[:-1])
                        collector_active = True
                    else:
                        collector_note = (
                            f"no-route-from-{_position_tile(exit_position)}"
                        )
            for endpoint in sorted(
                item_endpoints,
                key=lambda value: (
                    _distance_squared(value.position, target),
                    value.position.y,
                    value.position.x,
                    value.id,
                ),
            ):
                selected_route = None
                foreign_belt_halo = {
                    neighbor
                    for tile, belt_item in belt_items.items()
                    if belt_item != belt_material
                    for neighbor in (
                        tile,
                        (tile[0] + 1, tile[1]),
                        (tile[0] - 1, tile[1]),
                        (tile[0], tile[1] + 1),
                        (tile[0], tile[1] - 1),
                    )
                }
                source_specs = (
                    (
                        endpoint.position.offset(1, 0),
                        endpoint.position.offset(2, 0),
                        Direction.WEST,
                    ),
                    (
                        endpoint.position.offset(-1, 0),
                        endpoint.position.offset(-2, 0),
                        Direction.EAST,
                    ),
                    (
                        endpoint.position.offset(0, 1),
                        endpoint.position.offset(0, 2),
                        Direction.NORTH,
                    ),
                    (
                        endpoint.position.offset(0, -1),
                        endpoint.position.offset(0, -2),
                        Direction.SOUTH,
                    ),
                )
                if (
                    endpoint.egress_inserter_position is not None
                    and endpoint.egress_belt_position is not None
                ):
                    outward_direction = (
                        endpoint.egress_direction
                        if endpoint.egress_direction is not None
                        else endpoint.direction
                    )
                    source_specs = (
                        (
                            endpoint.egress_inserter_position,
                            endpoint.egress_belt_position,
                            {
                                Direction.NORTH: Direction.SOUTH,
                                Direction.EAST: Direction.WEST,
                                Direction.SOUTH: Direction.NORTH,
                                Direction.WEST: Direction.EAST,
                            }.get(outward_direction, Direction.WEST),
                        ),
                    )
                source_choices = tuple(
                    spec
                    for spec in source_specs
                    if (
                        _position_tile(spec[0])
                        not in (
                            blocked_world
                            | occupied
                            | belt_tiles
                            | foreign_belt_halo
                            | egress_tiles
                        )
                        and _position_tile(spec[1])
                        not in (
                            blocked_world
                            | occupied
                            | belt_tiles
                            | foreign_belt_halo
                            | egress_tiles
                        )
                    )
                )
                for inserter_position, start, direction in source_choices:
                    candidates = sorted(
                        network_targets,
                        key=lambda value: (
                            _distance_squared(start, value),
                            value.y,
                            value.x,
                        ),
                    )
                    for merge_target in candidates:
                        route_blocked = (
                            blocked_world
                            | occupied
                            | belt_tiles
                            | foreign_belt_halo
                            | egress_tiles
                            | (
                                all_endpoint_escapes
                                - endpoint_escape_tiles[endpoint.id]
                            )
                            | {_position_tile(inserter_position)}
                        ) - {_position_tile(merge_target)}
                        route_limit = _maximum_route_tiles(
                            start,
                            merge_target,
                        )
                        candidate_path = (
                            outside_corridor_path(
                                start,
                                merge_target,
                                route_blocked,
                                route_limit,
                            )
                            if item == "coal" and len(network_targets) == 1
                            else []
                        )
                        if not candidate_path:
                            candidate_path = _bounded_path(
                                start,
                                merge_target,
                                route_blocked,
                                route_limit,
                            )
                        route_steps = (
                            tuple(
                                BeltRouteStep(position)
                                for position in candidate_path
                            )
                            if candidate_path
                            else ()
                        )
                        if (
                            not route_steps
                            and "underground-belt" in capabilities.entities
                            and self.catalog.entities.get(
                                "underground-belt"
                            ) is not None
                        ):
                            underground_route = (
                                _bounded_path_with_underground(
                                    start,
                                    merge_target,
                                    route_blocked,
                                    route_limit,
                                    tunnel_occupancy=underground_tunnels,
                                )
                            )
                            route_steps = (
                                underground_route.steps
                                if underground_route is not None
                                else ()
                            )
                        if route_steps and len(route_steps) <= route_limit:
                            selected_route = (
                                inserter_position,
                                direction,
                                route_steps,
                            )
                            break
                    if selected_route is not None:
                        break
                if not source_choices:
                    raise MissionStrategyRequired(
                        f"no extraction side is open on endpoint {endpoint.id}"
                    )
                if selected_route is None:
                    raise MissionStrategyRequired(
                        "no crossing-free merge route connects endpoint "
                        f"{endpoint.id} at {_position_tile(endpoint.position)} "
                        f"to {_position_tile(target)}; collector="
                        f"{collector_active}:{collector_note}; "
                        f"network_tiles={len(network_targets)}; "
                        f"source_choices={len(source_choices)}"
                    )
                inserter_position, direction, route_steps = selected_route
                underground_tunnels.update(
                    _underground_tunnel_occupancy(route_steps)
                )
                source_action = add_build(
                    "inserter",
                    inserter_position,
                    direction,
                    f"source:{item}",
                    f"source-{endpoint.id}",
                )
                previous = source_action
                added_points: list[Position] = []
                for path_index, route_step in enumerate(route_steps[:-1]):
                    following = route_steps[path_index + 1]
                    point = route_step.position
                    normalized = Position(
                        math.floor(point.x) + 0.5,
                        math.floor(point.y) + 0.5,
                    )
                    belt_direction = (
                        route_step.direction
                        if route_step.direction is not None
                        else _direction_between(
                            _position_tile(point),
                            _position_tile(following.position),
                        )
                    )
                    belt_action = add_build(
                        route_step.entity,
                        normalized,
                        belt_direction,
                        f"route:{belt_material}",
                        f"route-{endpoint.id}",
                        depends_on=(previous,),
                        belt_to_ground_type=(
                            route_step.belt_to_ground_type
                        ),
                    )
                    previous = belt_action
                    if route_step.entity == "transport-belt":
                        added_points.append(normalized)
                network_targets.extend(added_points)
                used_inputs.append(endpoint)

        try:
            for output_item in ordered_outputs:
                item = row_inputs[output_item]
                belt_material = "+".join(sorted((item, "coal")))
                needed_rate = requirements[item]
                selected: list[InputEndpoint] = []
                supplied = 0.0
                for endpoint in sorted(
                    (
                        value
                        for value in endpoints
                        if value.item == item
                        and allocated_by_endpoint.get(value.id, 0) > 0
                    ),
                    key=lambda value: (
                        value.position.y,
                        value.position.x,
                        value.id,
                    ),
                ):
                    selected.append(endpoint)
                    supplied += allocated_by_endpoint[endpoint.id]
                    if supplied + 1e-6 >= needed_rate:
                        break
                route_inputs(
                    item,
                    selected,
                    row_starts[output_item],
                    belt_material,
                )
                route_inputs(
                    "coal",
                    coal_routes_by_output[output_item],
                    coal_row_targets[output_item],
                    belt_material,
                )
        except MissionStrategyRequired as exc:
            if (
                "no crossing-free" in str(exc)
                and len(rejected_layout_rows) < 8
            ):
                return self._plan(
                    sketch,
                    capabilities,
                    rejected_layout_rows=(
                        *rejected_layout_rows,
                        row_y,
                    ),
                )
            raise

        pole_spec = self.catalog.entities.get(pole_name)
        wire_distance = (
            max(4.0, pole_spec.max_wire_distance - 0.5)
            if pole_spec
            else 6.0
        )
        supply_range = max(
            2.0,
            pole_spec.supply_area_distance if pole_spec else 2.5,
        )
        pole_records = tuple(context.get("power_poles", []))
        anchor_record = min(
            pole_records,
            key=lambda value: _distance_squared(
                Position.from_dict(value.get("position")),
                Position(anchor_x, row_y),
            ),
        )
        power_anchor = Position.from_dict(anchor_record.get("position"))
        anchor_network_id = int(
            anchor_record.get("electric_network_id", 0) or 0
        )
        powered_poles = tuple(
            Position.from_dict(value.get("position"))
            for value in pole_records
            if (
                anchor_network_id == 0
                or int(value.get("electric_network_id", 0) or 0)
                == anchor_network_id
            )
        )
        pole_targets = sorted(
            (
                Position.from_dict(action.payload["position"])
                for action in actions
                if action.type == "build"
                and self.catalog.entities.get(
                    str(action.payload.get("entity", ""))
                )
                and self.catalog.entities[
                    str(action.payload.get("entity", ""))
                ].type
                == "inserter"
            ),
            key=lambda position: (position.y, position.x),
        )
        power_network: list[tuple[Position, str]] = [
            (position, "") for position in powered_poles
        ] or [(power_anchor, "")]
        forbidden = set(
            blocked_world
            | occupied
            | belt_tiles
            | egress_tiles
            | protected_endpoint_egress
        )
        coverage_radius = math.floor(supply_range)
        for target in pole_targets:
            if any(
                abs(position.x - target.x) <= supply_range
                and abs(position.y - target.y) <= supply_range
                for position, _ in power_network
            ):
                continue
            destinations = sorted(
                (
                    target.offset(offset_x, offset_y)
                    for offset_x in range(
                        -coverage_radius,
                        coverage_radius + 1,
                    )
                    for offset_y in range(
                        -coverage_radius,
                        coverage_radius + 1,
                    )
                    if _position_tile(
                        target.offset(offset_x, offset_y)
                    )
                    not in forbidden
                ),
                key=lambda destination: (
                    min(
                        _distance_squared(source, destination)
                        for source, _ in power_network
                    ),
                    _distance_squared(destination, target),
                    destination.y,
                    destination.x,
                ),
            )
            selected: tuple[tuple[Position, ...], str] | None = None
            for destination in destinations:
                for source, previous_action in sorted(
                    power_network,
                    key=lambda value: (
                        _distance_squared(value[0], destination),
                        value[0].y,
                        value[0].x,
                    ),
                ):
                    points = _wire_chain_points(
                        source,
                        destination,
                        forbidden,
                        wire_distance,
                    )
                    if points:
                        selected = (points, previous_action)
                        break
                if selected is not None:
                    break
            if selected is None:
                raise MissionStrategyRequired(
                    "could not route a connected smelting power pole to "
                    f"{target.x:g},{target.y:g}"
                )
            points, previous_action = selected
            for point in points:
                pole_action = add_build(
                    pole_name,
                    point,
                    Direction.NORTH,
                    "smelting-power",
                    "smelting-power",
                    depends_on=(
                        (previous_action,)
                        if previous_action
                        else ()
                    ),
                )
                forbidden.add(_position_tile(point))
                power_network.append((point, pole_action))
                previous_action = pole_action

        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        targets = tuple(
            VerificationTarget(
                item,
                rate,
                rate * 0.9,
                "final",
            )
            for item, rate in outputs.items()
        )
        primary_output = ordered_outputs[0]
        verification = VerificationSpec(
            primary_output,
            outputs[primary_output],
            outputs[primary_output] * 0.9,
            targets=targets,
            domain="smelting-outputs",
            contracts={"endpoints": output_contracts},
        )
        quote = {
            "materials": dict(required),
            "power_kw": required["inserter"] * 13.0,
            "area_tiles": _area_for_previews(previews),
        }
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Burner-furnace smelting rows use bounded mixed feed belts, "
                "separate collection belts, and routable output buffers."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every furnace receives its approved ingredient and coal from a capacity-bounded feed belt.",
                "Every product leaves on a separate collection belt.",
                "Every smelting output buffer is registered for downstream stages.",
                "Measured smelting production reaches the approved rates.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=Position(anchor_x, row_y),
            expected_metrics=outputs,
            planner_version=self.id,
            input_endpoints=tuple(
                {
                    endpoint.id: endpoint
                    for endpoint in used_inputs
                }.values()
            ),
            input_allocations=allocations,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=3,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _endpoints(self) -> tuple[InputEndpoint, ...]:
        return tuple(
            sorted(
                (
                    InputEndpoint.from_dict(value)
                    for value in self.snapshot.input_endpoints
                    if str(value.get("force", "")) == self.mission.spec.force
                    and str(value.get("surface", ""))
                    in self.mission.envelope.approved_surfaces
                ),
                key=lambda value: (
                    value.item,
                    value.position.y,
                    value.position.x,
                    value.id,
                ),
            )
        )

    def _furnace_name(self, capabilities: CapabilitySnapshot) -> str:
        return next(
            (
                name
                for name in ("steel-furnace", "stone-furnace")
                if name in capabilities.entities
            ),
            "",
        )

    def _furnace_rate(self, furnace_name: str, output_item: str) -> float:
        recipe = self.catalog.recipe_for_product(output_item)
        machine = self.catalog.machines.get(furnace_name)
        if recipe is None or machine is None:
            return 18.75
        output = sum(
            product.amount * product.probability
            for product in recipe.products
            if product.name == output_item
        )
        return 60 * machine.crafting_speed / recipe.energy * max(output, 1)

    def _output_rates(self) -> dict[str, float]:
        configured = self.stage.verification.get("output_rates") or {}
        if configured:
            return {
                str(item): float(rate)
                for item, rate in sorted(configured.items())
                if float(rate) > 0
            }
        return {"iron-plate": 330.0, "copper-plate": 90.0}

    def _smelting_input(self, output_item: str) -> str:
        recipe = self.catalog.recipe_for_product(output_item)
        if recipe is None or recipe.category != "smelting":
            raise MissionStrategyRequired(
                f"no enabled smelting recipe produces {output_item}"
            )
        ingredients = [
            ingredient
            for ingredient in recipe.ingredients
            if ingredient.type == "item"
        ]
        if len(ingredients) != 1 or len(recipe.ingredients) != 1:
            raise MissionStrategyRequired(
                f"{recipe.name} is not a deterministic one-input smelting recipe"
            )
        return ingredients[0].name

    def _input_requirements(self, furnace_name: str) -> dict[str, float]:
        requirements: dict[str, float] = {}
        furnace_count = 0
        for output_item, output_rate in self._output_rates().items():
            recipe = self.catalog.recipe_for_product(output_item)
            input_item = self._smelting_input(output_item)
            output_amount = sum(
                product.amount * product.probability
                for product in recipe.products
                if product.name == output_item
            )
            ingredient = next(
                value
                for value in recipe.ingredients
                if value.name == input_item
            )
            requirements[input_item] = (
                requirements.get(input_item, 0.0)
                + output_rate * ingredient.amount / output_amount
            )
            furnace_count += math.ceil(
                output_rate / self._furnace_rate(furnace_name, output_item)
            )
        coal_rate = furnace_count * 90 * 60 / 4_000
        requirements["coal"] = requirements.get("coal", 0.0) + coal_rate
        return requirements


class ResearchTriggerCapabilityPlanner:
    id = "nauvis-research-trigger-v1"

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
        technology = str(self.stage.verification.get("technology", ""))
        trigger = dict(self.stage.verification.get("trigger") or {})
        reasons: list[str] = []
        if domain != "research-trigger":
            reasons.append(
                f"domain {domain or 'unspecified'} is not a research trigger"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current research-trigger compiler supports Nauvis only")
        if technology != "oil-processing" or trigger.get("type") != "mine-entity":
            reasons.append("the current trigger compiler supports oil-processing only")
        if trigger.get("entity") != "crude-oil":
            reasons.append("the oil-processing trigger must bind surveyed crude-oil")
        if "pumpjack" not in capabilities.entities:
            reasons.append("pumpjack is not currently placeable")
        pole_name = MiningCapabilityPlanner._pole_name(capabilities)
        if not pole_name:
            reasons.append("no currently placeable electric pole is available")
        context = self.snapshot.site_context or {}
        if not context.get("power_poles"):
            reasons.append("the trigger stage has no existing power anchor")
        if not context.get("resource_samples_by_name", {}).get("crude-oil"):
            reasons.append("the trigger stage has no surveyed crude-oil well")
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
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=950.0 - len(plan.actions) / 1000.0,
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
            "ok": bool(observation.get("researched", False)),
            "technology": str(observation.get("technology", "")),
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        context = self.snapshot.site_context or {}
        pole_name = MiningCapabilityPlanner._pole_name(capabilities)
        if not pole_name:
            raise MissionStrategyRequired(
                "research trigger requires a currently placeable electric pole"
            )
        pole_spec = self.catalog.entities.get(pole_name)
        wire_distance = max(
            4.0,
            (pole_spec.max_wire_distance if pole_spec else 7.5) - 0.5,
        )
        supply_range = max(
            2.0,
            pole_spec.supply_area_distance if pole_spec else 2.5,
        )
        wells = tuple(
            Position.from_dict(value.get("position"))
            for value in context.get("resource_samples_by_name", {}).get(
                "crude-oil",
                [],
            )
        )
        power_poles = tuple(
            Position.from_dict(value.get("position"))
            for value in context.get("power_poles", [])
        )
        if not wells or not power_poles:
            raise MissionStrategyRequired(
                "research trigger requires surveyed crude oil and live power"
            )
        zone = self.mission.envelope.expansion_zones[0]
        bounds_data = dict(zone.get("area") or zone)
        bounds = (
            math.ceil(float(bounds_data["left_top_x"])),
            math.ceil(float(bounds_data["left_top_y"])),
            math.floor(float(bounds_data["right_bottom_x"])),
            math.floor(float(bounds_data["right_bottom_y"])),
        )
        existing_pole_tiles = {
            _position_tile(position) for position in power_poles
        }
        resource_tiles = {
            _position_tile(
                Position.from_dict(value.get("position"))
            )
            for values in context.get("resource_samples_by_name", {}).values()
            for value in values
        }
        blocked = (
            _site_blocked_tiles(context)
            | _site_water_tiles(context)
            | resource_tiles
        )
        blocked.difference_update(existing_pole_tiles)

        selected: tuple[
            Position,
            Position,
            tuple[Position, ...],
        ] | None = None
        for well in sorted(
            wells,
            key=lambda value: (
                min(_distance_squared(value, pole) for pole in power_poles),
                value.y,
                value.x,
            ),
        ):
            radius = max(2, math.ceil(supply_range))
            destinations = sorted(
                (
                    well.offset(offset_x, offset_y)
                    for offset_x in range(-radius, radius + 1)
                    for offset_y in range(-radius, radius + 1)
                    if max(abs(offset_x), abs(offset_y)) <= supply_range
                    and max(abs(offset_x), abs(offset_y)) >= 2
                ),
                key=lambda value: (
                    min(
                        _distance_squared(value, pole)
                        for pole in power_poles
                    ),
                    _distance_squared(value, well),
                    value.y,
                    value.x,
                ),
            )
            for destination in destinations:
                destination_tile = _position_tile(destination)
                if destination_tile in blocked:
                    continue
                for power_anchor in sorted(
                    power_poles,
                    key=lambda value: (
                        _distance_squared(value, destination),
                        value.y,
                        value.x,
                    ),
                ):
                    route_blocked = set(blocked)
                    route_blocked.discard(_position_tile(power_anchor))
                    route_blocked.discard(destination_tile)
                    path = _bounded_wire_path(
                        power_anchor,
                        destination,
                        route_blocked,
                        wire_distance,
                        bounds,
                    )
                    if path:
                        selected = (well, power_anchor, tuple(path))
                        break
                if selected is not None:
                    break
            if selected is not None:
                break
        if selected is None:
            raise MissionStrategyRequired(
                "no powered pumpjack placement can satisfy the oil trigger"
            )
        well, _, pole_path = selected
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()

        def add_build(
            entity: str,
            position: Position,
            role: str,
            *,
            depends_on: tuple[str, ...] = (),
        ) -> str:
            action_id = f"build-{len(actions):04d}-{entity}"
            entity_spec = self.catalog.entities.get(entity)
            item = entity_spec.item if entity_spec is not None else entity
            payload = {
                "entity": entity,
                "item": item,
                "position": position.to_dict(),
                "direction": Direction.NORTH,
                "owner_player": self.mission.spec.owner_player,
                "block_id": "oil-processing-trigger",
                "role": role,
            }
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    depends_on=depends_on,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": Direction.NORTH,
                    "role": role,
                    "block_id": "oil-processing-trigger",
                }
            )
            required[item] += 1
            return action_id

        previous_action = ""
        for position in pole_path[1:]:
            if _position_tile(position) in existing_pole_tiles:
                continue
            previous_action = add_build(
                pole_name,
                Position(
                    math.floor(position.x) + 0.5,
                    math.floor(position.y) + 0.5,
                ),
                "oil-trigger-power",
                depends_on=((previous_action,) if previous_action else ()),
            )
        pumpjack_action = add_build(
            "pumpjack",
            well,
            "oil-processing-trigger",
            depends_on=((previous_action,) if previous_action else ()),
        )
        packages = _make_work_packages(
            actions,
            self.catalog,
            power_poles[0],
            package_count=2,
        )
        verification = VerificationSpec(
            "",
            0,
            0,
            warmup_ticks=0,
            window_ticks=0,
            deadline_ticks=3600,
            domain="research-trigger",
            contracts={
                "technology": "oil-processing",
                "trigger": {
                    "type": "mine-entity",
                    "entity": "crude-oil",
                },
                "entity": "pumpjack",
                "position": well.to_dict(),
                "action_id": pumpjack_action,
            },
        )
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        quote = {
            "materials": dict(required),
            "power_kw": 90.0,
            "area_tiles": _area_for_previews(previews),
        }
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "A powered pumpjack satisfies the exported oil-processing "
                "mine-entity research trigger."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "The pumpjack is built on the approved surveyed crude-oil well.",
                "The pumpjack is connected to live power.",
                "Factorio marks oil-processing researched from its world trigger.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=well,
            planner_version=self.id,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=3,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan


class FluidChemistryCapabilityPlanner:
    id = "nauvis-fluid-chemistry-v1"
    conservative_crude_per_pumpjack = 600.0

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
        reasons: list[str] = []
        if domain != "fluids-chemistry":
            reasons.append(f"domain {domain or 'unspecified'} is not fluid chemistry")
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current fluid compiler supports Nauvis only")
        required_recipes = {
            "basic-oil-processing",
            *(
                self._recipe_for_output(item).name
                for item in self._output_rates()
                if self._recipe_for_output(item) is not None
            ),
        }
        for recipe_name in sorted(required_recipes):
            recipe = self.catalog.recipes.get(recipe_name)
            if recipe is None or not recipe.enabled or recipe_name not in capabilities.recipes:
                reasons.append(f"recipe {recipe_name} is not currently unlocked")
        for entity in (
            "pumpjack",
            "oil-refinery",
            "chemical-plant",
            "offshore-pump",
            "pipe",
            "transport-belt",
        ):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if not any(
            entity in capabilities.entities
            for entity in ("fast-inserter", "inserter")
        ):
            reasons.append("no currently placeable solid-item inserter is available")
        if not MiningCapabilityPlanner._chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not MiningCapabilityPlanner._pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        context = self.snapshot.site_context or {}
        if not context.get("power_poles"):
            reasons.append("fluid stage has no existing power anchor")
        if not context.get("offshore_pump_placements"):
            reasons.append("bounded survey has no validated offshore-pump placement")
        try:
            sizing = self._sizing()
        except MissionStrategyRequired as exc:
            reasons.append(str(exc))
            return False, tuple(dict.fromkeys(reasons))
        crude_samples = context.get("resource_samples_by_name", {}).get(
            "crude-oil",
            [],
        )
        if len(crude_samples) < sizing["pumpjack_count"]:
            reasons.append(
                f"bounded survey has {len(crude_samples)} crude-oil wells; "
                f"the conservative quote needs {sizing['pumpjack_count']}"
            )
        available_coal = sum(
            endpoint.available_rate
            for endpoint in self._endpoints("coal")
        )
        if available_coal + 1e-6 < sizing["item_inputs"].get("coal", 0):
            reasons.append(
                f"registered coal provides {available_coal:g}/min; "
                f"fluid chemistry requires "
                f"{sizing['item_inputs'].get('coal', 0):g}/min"
            )
        return not reasons, tuple(dict.fromkeys(reasons))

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
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=825.0 - len(plan.actions) / 1000.0,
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
        measured = observation.get("measured_rates") or {}
        targets = plan.verification.targets if plan.verification else ()
        deficient = {
            target.item: float(measured.get(target.item, 0))
            for target in targets
            if float(measured.get(target.item, 0))
            < target.minimum_rate_per_minute
        }
        return {"ok": not deficient, "deficient": deficient}

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        sizing = self._sizing()
        allocations = ProceduralPlanner._allocate_inputs(
            self._endpoints(),
            sizing["item_inputs"],
        )
        context = self.snapshot.site_context or {}
        chest_name = MiningCapabilityPlanner._chest_name(capabilities)
        pole_name = MiningCapabilityPlanner._pole_name(capabilities)
        inserter_name = (
            "fast-inserter"
            if "fast-inserter" in capabilities.entities
            else "inserter"
        )
        if not chest_name or not pole_name:
            raise MissionStrategyRequired(
                "fluid chemistry requires a currently placeable chest and pole"
            )

        blocked_world = _site_blocked_tiles(context)
        water_blocked = _site_water_tiles(context)
        water_anchor_blocked = set(water_blocked)
        if "water_rows" not in context:
            water_step = max(1, int(context.get("water_sample_step", 4)))
            water_margin = max(1, math.ceil(water_step / 2))
            for value in context.get("water_samples", []):
                tile_x = math.floor(float(value.get("x", 0)))
                tile_y = math.floor(float(value.get("y", 0)))
                water_anchor_blocked.update(
                    (x, y)
                    for x in range(
                        tile_x - water_margin,
                        tile_x + water_margin + 1,
                    )
                    for y in range(
                        tile_y - water_margin,
                        tile_y + water_margin + 1,
                    )
                )
        endpoint_tiles = {
            _position_tile(endpoint.position)
            for endpoint in self._endpoints()
        }
        crude_points = [
            Position.from_dict(value.get("position"))
            for value in context.get("resource_samples_by_name", {}).get(
                "crude-oil",
                [],
            )
        ]
        resource_tiles = {
            _position_tile(position)
            for position in crude_points
        }
        preferred_points = [
            *crude_points,
            *(endpoint.position for endpoint in self._endpoints("coal")),
            *(
                Position.from_dict(value.get("position"))
                for value in context.get("offshore_pump_placements", [])
            ),
        ]
        preferred_anchor = (
            Position(
                sum(value.x for value in preferred_points)
                / len(preferred_points),
                sum(value.y for value in preferred_points)
                / len(preferred_points),
            )
            if preferred_points
            else None
        )
        anchor = self._select_anchor(
            sizing,
            blocked_world
            | endpoint_tiles
            | water_anchor_blocked
            | resource_tiles,
            preferred_anchor,
        )
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        underground_types: dict[tuple[int, int], str] = {}
        underground_tunnels = {
            (tile[0], tile[1], axis)
            for value in context.get("blockers", [])
            if str(value.get("name", "")) == "underground-belt"
            for tile in (
                _position_tile(Position.from_dict(value.get("position"))),
            )
            for axis in (0, 1)
        }
        output_contracts: list[dict[str, Any]] = []

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            recipe: str = "",
            depends_on: tuple[str, ...] = (),
            belt_to_ground_type: str = "",
        ) -> str:
            tile = _position_tile(position)
            existing = entity_at.get(tile)
            if existing is not None:
                if existing[0] != entity:
                    raise MissionStrategyRequired(
                        f"fluid layout collision at {tile[0]},{tile[1]}"
                    )
                if (
                    entity == "underground-belt"
                    and underground_types.get(tile, belt_to_ground_type)
                    != belt_to_ground_type
                ):
                    raise MissionStrategyRequired(
                        "fluid layout tried to reuse an underground belt "
                        f"with another endpoint type at {tile[0]},{tile[1]}"
                    )
                return existing[1]
            if tile in blocked_world or tile in occupied:
                raise MissionStrategyRequired(
                    f"existing structure blocks fluid layout at {tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            payload: dict[str, Any] = {
                "entity": entity,
                "item": entity,
                "position": position.to_dict(),
                "direction": int(direction),
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
            }
            if recipe:
                payload["recipe"] = recipe
            if belt_to_ground_type:
                payload["belt_to_ground_type"] = belt_to_ground_type
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    depends_on=depends_on,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": int(direction),
                    "role": role,
                    "block_id": block_id,
                    **(
                        {
                            "belt_to_ground_type":
                                belt_to_ground_type
                        }
                        if belt_to_ground_type
                        else {}
                    ),
                }
            )
            required[entity] += 1
            entity_at[tile] = (entity, action_id)
            if entity in {"transport-belt", "underground-belt"}:
                belt_tiles.add(tile)
                if belt_to_ground_type:
                    underground_types[tile] = belt_to_ground_type
            else:
                occupied.add(tile)
            return action_id

        def reserve_footprint(position: Position, radius: int) -> None:
            tile_x, tile_y = _position_tile(position)
            occupied.update(
                (x, y)
                for x in range(tile_x - radius, tile_x + radius + 1)
                for y in range(tile_y - radius, tile_y + radius + 1)
            )

        refinery_machine = self._machine("oil-refinery")
        chemical_machine = self._machine("chemical-plant")
        refinery_recipe = self.catalog.recipes["basic-oil-processing"]
        refinery_positions: list[Position] = []
        refinery_actions: list[str] = []
        refinery_input_ports: list[Position] = []
        refinery_input_directions: list[int] = []
        refinery_output_ports: list[Position] = []
        refinery_output_directions: list[int] = []
        chemical_machine_count = sum(sizing["machine_counts"].values())
        crude_center = Position(
            sum(position.x for position in crude_points) / len(crude_points),
            sum(position.y for position in crude_points) / len(crude_points),
        )
        layout_center = anchor.offset(24, 20)
        source_vector = Position(
            crude_center.x - layout_center.x,
            crude_center.y - layout_center.y,
        )
        refinery_direction = self._refinery_direction(
            refinery_machine,
            refinery_recipe,
            source_vector,
        )
        horizontal_flow = abs(source_vector.x) >= abs(source_vector.y)
        if horizontal_flow:
            source_is_west = source_vector.x <= 0
            refinery_origin = Position(
                anchor.x if source_is_west else anchor.x + 24,
                anchor.y,
            )
            refinery_step = (0, 10)
            chemical_origin = Position(
                refinery_origin.x + (12 if source_is_west else -12),
                anchor.y + 4,
            )
            chemical_step = (0, 8)
            input_preference = "west" if source_is_west else "east"
            output_preference = "east" if source_is_west else "west"
        else:
            source_is_north = source_vector.y <= 0
            refinery_origin = Position(
                anchor.x,
                (
                    anchor.y
                    if source_is_north
                    else anchor.y + chemical_machine_count * 8 + 10
                ),
            )
            refinery_step = (10, 0)
            chemical_origin = Position(
                anchor.x + 4,
                anchor.y + (12 if source_is_north else 0),
            )
            chemical_step = (0, 8)
            input_preference = "north" if source_is_north else "south"
            output_preference = "south" if source_is_north else "north"
        for index in range(sizing["refinery_count"]):
            position = refinery_origin.offset(
                refinery_step[0] * index,
                refinery_step[1] * index,
            )
            block_id = f"oil-refining-{index + 1:02d}"
            action_id = add_build(
                "oil-refinery",
                position,
                refinery_direction,
                "basic-oil-processing",
                block_id,
                recipe="basic-oil-processing",
            )
            reserve_footprint(position, 2)
            refinery_positions.append(position)
            refinery_actions.append(action_id)
            input_port, input_direction = self._recipe_fluid_connection(
                refinery_machine,
                refinery_recipe,
                "crude-oil",
                position,
                production_type="input",
                prefer=input_preference,
                direction=refinery_direction,
            )
            refinery_input_ports.append(input_port)
            refinery_input_directions.append(input_direction)
            output_port, output_direction = self._recipe_fluid_connection(
                refinery_machine,
                refinery_recipe,
                "petroleum-gas",
                position,
                production_type="output",
                prefer=output_preference,
                direction=refinery_direction,
            )
            refinery_output_ports.append(output_port)
            refinery_output_directions.append(output_direction)

        chemical_positions: dict[str, list[Position]] = {}
        chemical_actions: dict[str, list[str]] = {}
        chemical_input_ports: dict[tuple[str, str], list[Position]] = {}
        chemical_input_directions: dict[tuple[str, str], list[int]] = {}
        chemical_index = 0
        for output_item in sorted(sizing["outputs"]):
            recipe = self._recipe_for_output(output_item)
            if recipe is None:
                raise MissionStrategyRequired(
                    f"no enabled deterministic recipe produces {output_item}"
                )
            machine_count = sizing["machine_counts"][output_item]
            chemical_positions[output_item] = []
            chemical_actions[output_item] = []
            for index in range(machine_count):
                position = chemical_origin.offset(
                    chemical_step[0] * chemical_index,
                    chemical_step[1] * chemical_index,
                )
                chemical_index += 1
                block_id = f"chemistry-{output_item}-{index + 1:02d}"
                machine_action = add_build(
                    "chemical-plant",
                    position,
                    Direction.NORTH,
                    f"recipe:{recipe.name}",
                    block_id,
                    recipe=recipe.name,
                )
                reserve_footprint(position, 1)
                chemical_positions[output_item].append(position)
                chemical_actions[output_item].append(machine_action)
                for ingredient in recipe.ingredients:
                    if ingredient.type != "fluid":
                        continue
                    preference = (
                        "south"
                        if ingredient.name == "water"
                        else "north"
                    )
                    port, port_direction = self._recipe_fluid_connection(
                        chemical_machine,
                        recipe,
                        ingredient.name,
                        position,
                        production_type="input",
                        prefer=preference,
                    )
                    chemical_input_ports.setdefault(
                        (output_item, ingredient.name),
                        [],
                    ).append(port)
                    chemical_input_directions.setdefault(
                        (output_item, ingredient.name),
                        [],
                    ).append(port_direction)

                output_inserter = add_build(
                    inserter_name,
                    position.offset(2, 0),
                    Direction.WEST,
                    f"output:{output_item}",
                    block_id,
                    depends_on=(machine_action,),
                )
                chest_position = position.offset(3, 0)
                output_chest = add_build(
                    chest_name,
                    chest_position,
                    Direction.NORTH,
                    f"buffer:{output_item}",
                    block_id,
                    depends_on=(output_inserter,),
                )
                endpoint_id = (
                    f"fc-mission-input-{self.mission.spec.id}-"
                    f"{self.stage.id}-{output_item}-{index + 1:02d}"
                )
                register_id = f"register-{output_item}-{index + 1:02d}"
                per_machine_rate = (
                    sizing["outputs"][output_item] / machine_count
                )
                actions.append(
                    PlanAction(
                        register_id,
                        "register_input",
                        f"Register {output_item} chemistry output.",
                        {
                            "endpoint_id": endpoint_id,
                            "entity": chest_name,
                            "item": output_item,
                            "rate_per_minute": per_machine_rate,
                            "position": chest_position.to_dict(),
                            "owner_player": self.mission.spec.owner_player,
                            "block_id": block_id,
                        },
                        depends_on=(output_inserter, output_chest),
                        idempotency_key=(
                            f"{self.mission.spec.id}:{self.stage.id}:"
                            f"{register_id}"
                        ),
                    )
                )
                output_contracts.append(
                    {
                        "endpoint_id": endpoint_id,
                        "item": output_item,
                        "rate_per_minute": per_machine_rate,
                        "position": chest_position.to_dict(),
                    }
                )

        self._route_solid_inputs(
            sizing["item_inputs"],
            chemical_positions,
            chemical_actions,
            blocked_world | water_blocked,
            occupied,
            belt_tiles,
            add_build,
            inserter_name,
            route_sources=False,
        )

        pumpjack_positions = self._select_crude_wells(
            crude_points,
            sizing["pumpjack_count"],
            blocked_world | occupied | belt_tiles,
            reference=anchor,
        )
        pumpjack_spec = self.catalog.entities["pumpjack"]
        pumpjack_ports: list[Position] = []
        pumpjack_port_directions: list[int] = []
        pumpjack_actions: list[str] = []
        for index, position in enumerate(pumpjack_positions, start=1):
            block_id = f"crude-oil-{index:02d}"
            action_id = add_build(
                "pumpjack",
                position,
                Direction.NORTH,
                "extract:crude-oil",
                block_id,
            )
            reserve_footprint(position, 1)
            pumpjack_actions.append(action_id)
            port, port_direction = self._entity_fluid_connection(
                pumpjack_spec,
                position,
                Direction.NORTH,
                "output",
                "north",
            )
            pumpjack_ports.append(port)
            pumpjack_port_directions.append(port_direction)

        offshore_spec = self.catalog.entities["offshore-pump"]
        water_destinations = [
            port
            for (output_item, fluid), ports in sorted(
                chemical_input_ports.items()
            )
            if fluid == "water"
            for port in ports
        ]

        def offshore_score(value: dict[str, Any]) -> tuple[Any, ...]:
            position = Position.from_dict(value.get("position"))
            direction = int(value.get("direction", Direction.NORTH))
            port, _ = self._entity_fluid_connection(
                offshore_spec,
                position,
                direction,
                "output",
                "nearest",
            )
            return (
                min(
                    _distance_squared(port, target)
                    for target in water_destinations
                ),
                position.y,
                position.x,
                direction,
            )

        placement = min(
            context.get("offshore_pump_placements", []),
            key=offshore_score,
        )
        offshore_position = Position.from_dict(placement.get("position"))
        offshore_direction = int(placement.get("direction", Direction.NORTH))
        offshore_action = add_build(
            "offshore-pump",
            offshore_position,
            offshore_direction,
            "extract:water",
            "water-intake",
        )
        water_source_port, water_source_direction = (
            self._entity_fluid_connection(
            offshore_spec,
            offshore_position,
            offshore_direction,
            "output",
            "nearest",
            )
        )

        fluid_requests: list[FluidRouteRequest] = []
        for index, (port, action_id) in enumerate(
            zip(pumpjack_ports, pumpjack_actions),
            start=1,
        ):
            refinery_index = min(
                range(len(refinery_input_ports)),
                key=lambda value: (
                    _distance_squared(port, refinery_input_ports[value]),
                    value,
                ),
            )
            fluid_requests.append(
                FluidRouteRequest(
                    f"crude-source-{index:02d}",
                    "crude-oil",
                    port,
                    refinery_input_ports[refinery_index],
                    source_dependency=action_id,
                    target_dependency=refinery_actions[refinery_index],
                    block_id=f"crude-oil-{index:02d}",
                    source_clearance=self._port_clearance(
                        port,
                        pumpjack_port_directions[index - 1],
                    ),
                    target_clearance=self._port_clearance(
                        refinery_input_ports[refinery_index],
                        refinery_input_directions[refinery_index],
                    ),
                )
            )
        for index in range(1, len(refinery_input_ports)):
            fluid_requests.append(
                FluidRouteRequest(
                    f"crude-trunk-{index:02d}",
                    "crude-oil",
                    refinery_input_ports[index - 1],
                    refinery_input_ports[index],
                    source_dependency=refinery_actions[index - 1],
                    target_dependency=refinery_actions[index],
                    block_id="crude-trunk",
                    source_clearance=self._port_clearance(
                        refinery_input_ports[index - 1],
                        refinery_input_directions[index - 1],
                    ),
                    target_clearance=self._port_clearance(
                        refinery_input_ports[index],
                        refinery_input_directions[index],
                    ),
                )
            )

        petroleum_targets = [
            port
            for (output_item, fluid), ports in sorted(
                chemical_input_ports.items()
            )
            if fluid == "petroleum-gas"
            for port in ports
        ]
        petroleum_target_actions = [
            action_id
            for output_item in sorted(chemical_actions)
            if (
                output_item,
                "petroleum-gas",
            )
            in chemical_input_ports
            for action_id in chemical_actions[output_item]
        ]
        petroleum_target_directions = [
            direction
            for output_item in sorted(chemical_actions)
            if (
                output_item,
                "petroleum-gas",
            )
            in chemical_input_directions
            for direction in chemical_input_directions[
                (output_item, "petroleum-gas")
            ]
        ]
        petroleum_target_centers = [
            position
            for output_item in sorted(chemical_positions)
            if (
                output_item,
                "petroleum-gas",
            )
            in chemical_input_ports
            for position in chemical_positions[output_item]
        ]
        petroleum_hub = refinery_output_ports[0]
        for index in range(1, len(refinery_output_ports)):
            fluid_requests.append(
                FluidRouteRequest(
                    f"petroleum-source-{index + 1:02d}",
                    "petroleum-gas",
                    refinery_output_ports[index],
                    petroleum_hub,
                    source_dependency=refinery_actions[index],
                    target_dependency=refinery_actions[0],
                    block_id="petroleum-trunk",
                    source_clearance=self._port_clearance(
                        refinery_output_ports[index],
                        refinery_output_directions[index],
                    ),
                    target_clearance=self._port_clearance(
                        petroleum_hub,
                        refinery_output_directions[0],
                    ),
                )
            )
        for index, (
            port,
            target_action,
            target_center,
            target_direction,
        ) in enumerate(
            zip(
                petroleum_targets,
                petroleum_target_actions,
                petroleum_target_centers,
                petroleum_target_directions,
            ),
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    f"petroleum-consumer-{index:02d}",
                    "petroleum-gas",
                    petroleum_hub,
                    port,
                    source_dependency=refinery_actions[0],
                    target_dependency=target_action,
                    block_id="petroleum-trunk",
                    source_clearance=self._port_clearance(
                        petroleum_hub,
                        refinery_output_directions[0],
                    ),
                    target_clearance=self._port_clearance(
                        port,
                        target_direction,
                    ),
                )
            )

        water_targets = [
            port
            for (output_item, fluid), ports in sorted(
                chemical_input_ports.items()
            )
            if fluid == "water"
            for port in ports
        ]
        water_target_actions = [
            action_id
            for output_item in sorted(chemical_actions)
            if (output_item, "water") in chemical_input_ports
            for action_id in chemical_actions[output_item]
        ]
        water_target_directions = [
            direction
            for output_item in sorted(chemical_actions)
            if (output_item, "water") in chemical_input_directions
            for direction in chemical_input_directions[
                (output_item, "water")
            ]
        ]
        water_target_centers = [
            position
            for output_item in sorted(chemical_positions)
            if (output_item, "water") in chemical_input_ports
            for position in chemical_positions[output_item]
        ]
        for index, (
            port,
            target_action,
            target_center,
            target_direction,
        ) in enumerate(
            zip(
                water_targets,
                water_target_actions,
                water_target_centers,
                water_target_directions,
            ),
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    f"water-consumer-{index:02d}",
                    "water",
                    water_source_port,
                    port,
                    source_dependency=offshore_action,
                    target_dependency=target_action,
                    block_id="water-trunk",
                    source_clearance=self._port_clearance(
                        water_source_port,
                        water_source_direction,
                    ),
                    target_clearance=self._port_clearance(
                        port,
                        target_direction,
                    ),
                )
            )

        reserved_manifold_tiles: set[tuple[int, int]] = set()
        for request in fluid_requests:
            reserved_manifold_tiles.update(
                _position_tile(position)
                for position in (
                    request.source,
                    request.target,
                    *request.source_clearance,
                    *request.target_clearance,
                )
            )
            if not (
                request.id.startswith("crude-trunk-")
                or request.id.startswith("petroleum-source-")
            ):
                continue
            start = _position_tile(
                request.source_clearance[-1]
                if request.source_clearance
                else request.source
            )
            target = _position_tile(
                request.target_clearance[-1]
                if request.target_clearance
                else request.target
            )
            if start[0] == target[0]:
                reserved_manifold_tiles.update(
                    (start[0], y)
                    for y in range(
                        min(start[1], target[1]),
                        max(start[1], target[1]) + 1,
                    )
                )
            elif start[1] == target[1]:
                reserved_manifold_tiles.update(
                    (x, start[1])
                    for x in range(
                        min(start[0], target[0]),
                        max(start[0], target[0]) + 1,
                    )
                )

        used_inputs = self._route_solid_inputs(
            sizing["item_inputs"],
            chemical_positions,
            chemical_actions,
            blocked_world | water_blocked,
            occupied | reserved_manifold_tiles,
            belt_tiles,
            add_build,
            inserter_name,
            route_sources=True,
            input_allocations=allocations,
            underground_tunnels=underground_tunnels,
        )

        inserter_power_targets = [
            Position.from_dict(action.payload["position"])
            for action in actions
            if action.type == "build"
            and str(action.payload.get("entity", "")).endswith("inserter")
        ]
        power_target_by_tile: dict[
            tuple[int, int],
            tuple[Position, float],
        ] = {}
        for position, footprint_allowance in (
            *((position, 2.0) for position in refinery_positions),
            *(
                (position, 1.0)
                for positions in chemical_positions.values()
                for position in positions
            ),
            *((position, 1.0) for position in pumpjack_positions),
            (offshore_position, 0.5),
            *((position, 0.0) for position in inserter_power_targets),
        ):
            tile = _position_tile(position)
            previous = power_target_by_tile.get(tile)
            if previous is None or footprint_allowance > previous[1]:
                power_target_by_tile[tile] = (
                    position,
                    footprint_allowance,
                )
        power_targets = list(power_target_by_tile.values())
        power_anchor = min(
            (
                Position.from_dict(value.get("position"))
                for value in context.get("power_poles", [])
            ),
            key=lambda value: (
                min(
                    _distance_squared(value, target)
                    for target, _ in power_targets
                ),
                value.y,
                value.x,
            ),
        )
        water_escape = {
            (
                _position_tile(water_source_port)[0] + offset_x,
                _position_tile(water_source_port)[1] + offset_y,
            )
            for offset_x, offset_y in (
                (0, 0),
                (1, 0),
                (-1, 0),
                (0, 1),
                (0, -1),
            )
        }
        pipe_candidates = []
        pipe_errors: list[str] = []
        fluids = tuple(
            sorted({request.fluid for request in fluid_requests})
        )
        for fluid_priority in ((), *permutations(fluids)):
            try:
                candidate_actions, candidate_routes = (
                    compile_fluid_pipe_routes(
                        fluid_requests,
                        blocked_tiles=(
                            blocked_world
                            | occupied
                            | belt_tiles
                            | (water_blocked - water_escape)
                        ),
                        underground_crossing_tiles=(
                            belt_tiles
                            if "pipe-to-ground" in capabilities.entities
                            else ()
                        ),
                        owner_player=self.mission.spec.owner_player,
                        idempotency_prefix=(
                            f"{self.mission.spec.id}:{self.stage.id}"
                        ),
                        fluid_priority=fluid_priority,
                    )
                )
                pipe_candidates.append(
                    (
                        len(candidate_actions),
                        fluid_priority,
                        candidate_actions,
                        candidate_routes,
                    )
                )
            except ValueError as exc:
                pipe_errors.append(
                    f"{','.join(fluid_priority)}: {exc}"
                )
        if not pipe_candidates:
            request_summary = [
                (
                    request.id,
                    request.fluid,
                    _position_tile(request.source),
                    _position_tile(request.target),
                )
                for request in fluid_requests
            ]
            raise MissionStrategyRequired(
                "all bounded fluid route orders failed: "
                + " | ".join(pipe_errors)
                + f"; requests={request_summary}"
            )
        _, _, pipe_actions, route_action_ids = min(
            pipe_candidates,
            key=lambda value: (value[0], value[1]),
        )
        actions.extend(pipe_actions)
        for action in pipe_actions:
            position = Position.from_dict(action.payload["position"])
            tile = _position_tile(position)
            occupied.add(tile)
            entity_name = str(action.payload["entity"])
            required[entity_name] += 1
            previews.append(
                {
                    "name": entity_name,
                    "position": position.to_dict(),
                    "direction": int(action.payload["direction"]),
                    "role": f"fluid:{action.payload['fluid']}",
                    "block_id": str(action.payload.get("block_id", "")),
                }
            )

        self._add_power_network(
            power_targets,
            power_anchor,
            pole_name,
            blocked_world | water_blocked,
            occupied,
            belt_tiles,
            add_build,
        )

        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        outputs = sizing["outputs"]
        targets = tuple(
            VerificationTarget(
                item,
                rate,
                rate * 0.9,
                "final",
            )
            for item, rate in sorted(outputs.items())
        )
        fluid_contracts = [
            {
                "id": request.id,
                "fluid": request.fluid,
                "action_ids": list(route_action_ids.get(request.id, ())),
            }
            for request in sorted(fluid_requests, key=lambda value: value.id)
        ]
        verification = VerificationSpec(
            target_item=targets[0].item,
            target_rate_per_minute=targets[0].target_rate_per_minute,
            minimum_rate_per_minute=targets[0].minimum_rate_per_minute,
            targets=targets,
            domain="fluid-chemistry-outputs",
            contracts={
                "endpoints": output_contracts,
                "fluid_routes": fluid_contracts,
            },
        )
        power_kw = (
            sizing["refinery_count"] * refinery_machine.energy_usage_kw
            + sum(sizing["machine_counts"].values())
            * chemical_machine.energy_usage_kw
            + sizing["pumpjack_count"] * 90
            + 30
        )
        quote = {
            "materials": dict(required),
            "power_kw": power_kw,
            "area_tiles": _area_for_previews(previews),
        }
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Deterministic basic-oil and chemical production with dedicated "
                "crude, petroleum, and water networks."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every fluid route remains dedicated to one approved fluid.",
                "Basic-oil refineries and chemical plants use live unlocked recipes.",
                "Plastic and sulfur buffers remain registered for later stages.",
                "Measured output reaches at least 90 percent of the approved rates.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            expected_metrics={
                **outputs,
                "petroleum-gas": sizing["fluid_inputs"]["petroleum-gas"],
                "crude-oil": sizing["crude_rate"],
                "estimated_power_kw": power_kw,
            },
            planner_version=self.id,
            input_endpoints=tuple(used_inputs),
            input_allocations=allocations,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=3,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _sizing(self) -> dict[str, Any]:
        outputs = self._output_rates()
        if not outputs:
            raise MissionStrategyRequired(
                "fluid chemistry stage has no requested output rates"
            )
        machine_counts: dict[str, int] = {}
        fluid_inputs: Counter[str] = Counter()
        item_inputs: Counter[str] = Counter()
        for output_item, output_rate in sorted(outputs.items()):
            recipe = self._recipe_for_output(output_item)
            if recipe is None or not recipe.enabled:
                raise MissionStrategyRequired(
                    f"no enabled deterministic chemistry recipe produces "
                    f"{output_item}"
                )
            products = [
                product
                for product in recipe.products
                if product.name == output_item
                and product.type == "item"
                and product.probability == 1
            ]
            if len(products) != 1 or products[0].amount <= 0:
                raise MissionStrategyRequired(
                    f"chemistry output {output_item} is probabilistic or ambiguous"
                )
            machine = self._machine("chemical-plant")
            crafts_per_minute = output_rate / products[0].amount
            capacity = machine.crafting_speed * 60 / recipe.energy
            machine_counts[output_item] = math.ceil(
                crafts_per_minute / capacity
            )
            for ingredient in recipe.ingredients:
                demand = crafts_per_minute * ingredient.amount
                if ingredient.type == "fluid":
                    fluid_inputs[ingredient.name] += demand
                else:
                    item_inputs[ingredient.name] += demand

        petroleum_rate = fluid_inputs.get("petroleum-gas", 0.0)
        if petroleum_rate <= 0:
            raise MissionStrategyRequired(
                "fluid chemistry quote has no petroleum-gas demand"
            )
        refinery_recipe = self.catalog.recipes.get("basic-oil-processing")
        if refinery_recipe is None or not refinery_recipe.enabled:
            raise MissionStrategyRequired(
                "basic-oil-processing is not currently available"
            )
        petroleum_products = [
            product
            for product in refinery_recipe.products
            if product.name == "petroleum-gas"
            and product.type == "fluid"
            and product.probability == 1
        ]
        crude_ingredients = [
            ingredient
            for ingredient in refinery_recipe.ingredients
            if ingredient.name == "crude-oil" and ingredient.type == "fluid"
        ]
        if len(petroleum_products) != 1 or len(crude_ingredients) != 1:
            raise MissionStrategyRequired(
                "basic-oil-processing has unsupported products or inputs"
            )
        refinery = self._machine("oil-refinery")
        petroleum_per_refinery = (
            petroleum_products[0].amount
            * refinery.crafting_speed
            * 60
            / refinery_recipe.energy
        )
        refinery_count = math.ceil(petroleum_rate / petroleum_per_refinery)
        crude_rate = (
            petroleum_rate
            * crude_ingredients[0].amount
            / petroleum_products[0].amount
        )
        pumpjack_count = math.ceil(
            crude_rate / self.conservative_crude_per_pumpjack
        )
        return {
            "outputs": outputs,
            "machine_counts": machine_counts,
            "fluid_inputs": dict(fluid_inputs),
            "item_inputs": dict(item_inputs),
            "refinery_count": refinery_count,
            "pumpjack_count": pumpjack_count,
            "crude_rate": crude_rate,
        }

    def _output_rates(self) -> dict[str, float]:
        configured = self.stage.verification.get("output_rates") or {}
        if configured:
            return {
                str(item): float(rate)
                for item, rate in configured.items()
                if float(rate) > 0
            }
        return {"plastic-bar": 180.0, "sulfur": 30.0}

    def _recipe_for_output(self, item: str):
        chemical_plant = self.catalog.machines.get("chemical-plant")
        categories = set(
            chemical_plant.categories if chemical_plant is not None else ()
        )
        candidates = [
            recipe
            for recipe in self.catalog.recipes.values()
            if recipe.enabled
            and recipe.category in categories
            and any(
                product.name == item and product.type == "item"
                for product in recipe.products
            )
        ]
        candidates.sort(
            key=lambda recipe: (recipe.name != item, recipe.energy, recipe.name)
        )
        return candidates[0] if candidates else None

    def _machine(self, name: str):
        machine = self.catalog.machines.get(name)
        if machine is None or not machine.available:
            raise MissionStrategyRequired(
                f"{name} is not a currently available crafting machine"
            )
        return machine

    def _endpoints(self, item: str = "") -> tuple[InputEndpoint, ...]:
        return tuple(
            sorted(
                (
                    InputEndpoint.from_dict(value)
                    for value in self.snapshot.input_endpoints
                    if str(value.get("force", "")) == self.mission.spec.force
                    and str(value.get("surface", ""))
                    in self.mission.envelope.approved_surfaces
                    and (
                        not item
                        or str(value.get("item", "")) == item
                    )
                ),
                key=lambda endpoint: (
                    endpoint.item,
                    endpoint.position.y,
                    endpoint.position.x,
                    endpoint.id,
                ),
            )
        )

    def _select_anchor(
        self,
        sizing: dict[str, Any],
        blocked: set[tuple[int, int]],
        preferred: Position | None = None,
    ) -> Position:
        zone = self.mission.envelope.expansion_zones[0]
        bounds = dict(zone.get("area") or zone)
        left = math.floor(float(bounds["left_top_x"])) + 8
        top = math.floor(float(bounds["left_top_y"])) + 8
        right = math.ceil(float(bounds["right_bottom_x"])) - 8
        bottom = math.ceil(float(bounds["right_bottom_y"])) - 8
        width = max(1, sizing["refinery_count"] - 1) * 10 + 8
        height = sum(sizing["machine_counts"].values()) * 8 + 24
        center_x = (left + right - width) / 2
        center_y = (top + bottom - height) / 2
        preferred_x = (
            min(right - width, max(left, preferred.x))
            if preferred is not None
            else center_x
        )
        preferred_y = (
            min(bottom - height, max(top, preferred.y))
            if preferred is not None
            else center_y
        )
        candidates = [
            Position(
                math.floor(base_x + offset_x) + 0.5,
                math.floor(base_y + offset_y) + 0.5,
            )
            for base_x, base_y in (
                (preferred_x, preferred_y),
                (center_x, center_y),
            )
            for offset_y in (0, -48, 48, -96, 96)
            for offset_x in (0, 48, -48, 96, -96)
        ]
        for candidate in candidates:
            if (
                candidate.x < left
                or candidate.y < top
                or candidate.x + width > right
                or candidate.y + height > bottom
            ):
                continue
            footprint = {
                (x, y)
                for x in range(
                    math.floor(candidate.x) - 4,
                    math.ceil(candidate.x + width) + 5,
                )
                for y in range(
                    math.floor(candidate.y) - 5,
                    math.ceil(candidate.y + height) + 5,
                )
            }
            if not footprint & blocked:
                return candidate
        raise MissionStrategyRequired(
            "no open anchor in the approved zone fits fluid chemistry"
        )

    def _recipe_fluid_port(
        self,
        machine,
        recipe,
        fluid: str,
        position: Position,
        *,
        production_type: str,
        prefer: str,
        direction: int = Direction.NORTH,
    ) -> Position:
        return self._recipe_fluid_connection(
            machine,
            recipe,
            fluid,
            position,
            production_type=production_type,
            prefer=prefer,
            direction=direction,
        )[0]

    def _recipe_fluid_connection(
        self,
        machine,
        recipe,
        fluid: str,
        position: Position,
        *,
        production_type: str,
        prefer: str,
        direction: int = Direction.NORTH,
    ) -> tuple[Position, int]:
        values = (
            recipe.ingredients
            if production_type == "input"
            else recipe.products
        )
        fluid_values = [
            value
            for value in values
            if value.type == "fluid"
        ]
        matching = [
            (index, value)
            for index, value in enumerate(fluid_values)
            if value.name == fluid
        ]
        if len(matching) != 1:
            raise MissionStrategyRequired(
                f"recipe {recipe.name} has no unique {fluid} "
                f"{production_type} port"
            )
        ordinal, value = matching[0]
        boxes = sorted(
            (
                box
                for box in machine.fluidboxes
                if box.production_type == production_type
            ),
            key=lambda box: box.index,
        )
        fluidbox_index = int(value.fluidbox_index or 0)
        if fluidbox_index > 0:
            ordinal = fluidbox_index - 1
            if ordinal >= len(boxes):
                raise MissionStrategyRequired(
                    f"{machine.name} has no {production_type} fluidbox "
                    f"{fluidbox_index} for {recipe.name} {fluid}"
                )
            fluidbox_index = boxes[ordinal].index
        else:
            if ordinal >= len(boxes):
                raise MissionStrategyRequired(
                    f"{machine.name} has no fluidbox for {recipe.name} {fluid}"
                )
            fluidbox_index = boxes[ordinal].index
        points = fluid_connection_points(
            machine,
            position,
            direction=direction,
            production_type=production_type,
            fluidbox_index=fluidbox_index,
        )
        selected = self._preferred_port(
            tuple(point for point, _ in points),
            position,
            prefer,
        )
        return next(point for point in points if point[0] == selected)

    def _entity_fluid_port(
        self,
        entity,
        position: Position,
        direction: int,
        production_type: str,
        prefer: str,
    ) -> Position:
        return self._entity_fluid_connection(
            entity,
            position,
            direction,
            production_type,
            prefer,
        )[0]

    def _entity_fluid_connection(
        self,
        entity,
        position: Position,
        direction: int,
        production_type: str,
        prefer: str,
    ) -> tuple[Position, int]:
        points = fluid_connection_points(
            entity,
            position,
            direction=direction,
            production_type=production_type,
        )
        selected = self._preferred_port(
            tuple(point for point, _ in points),
            position,
            prefer,
        )
        return next(point for point in points if point[0] == selected)

    @staticmethod
    def _preferred_port(
        ports: tuple[Position, ...],
        center: Position,
        prefer: str,
    ) -> Position:
        if not ports:
            raise MissionStrategyRequired(
                "a required live prototype exposes no routable fluid port"
            )
        key = {
            "north": lambda value: (
                value.y,
                abs(value.x - center.x),
                value.x,
            ),
            "south": lambda value: (
                -value.y,
                abs(value.x - center.x),
                value.x,
            ),
            "west": lambda value: (
                value.x,
                abs(value.y - center.y),
                value.y,
            ),
            "east": lambda value: (
                -value.x,
                abs(value.y - center.y),
                value.y,
            ),
        }.get(
            prefer,
            lambda value: (
                _distance_squared(value, center),
                value.y,
                value.x,
            ),
        )
        return min(ports, key=key)

    @staticmethod
    def _port_clearance(
        port: Position,
        direction: int,
    ) -> tuple[Position, ...]:
        offset_x, offset_y = {
            Direction.NORTH: (0, -1),
            Direction.EAST: (1, 0),
            Direction.SOUTH: (0, 1),
            Direction.WEST: (-1, 0),
        }.get(int(direction), (0, 0))
        if offset_x == 0 and offset_y == 0:
            raise MissionStrategyRequired(
                f"unsupported fluid connection direction {direction}"
            )
        return (
            port.offset(offset_x, offset_y),
            port.offset(offset_x * 2, offset_y * 2),
        )

    def _refinery_direction(
        self,
        machine,
        recipe,
        source_vector: Position,
    ) -> int:
        center = Position(0, 0)
        candidates = []
        for direction in (
            Direction.NORTH,
            Direction.EAST,
            Direction.SOUTH,
            Direction.WEST,
        ):
            _, input_direction = self._recipe_fluid_connection(
                machine,
                recipe,
                "crude-oil",
                center,
                production_type="input",
                prefer="nearest",
                direction=direction,
            )
            _, output_direction = self._recipe_fluid_connection(
                machine,
                recipe,
                "petroleum-gas",
                center,
                production_type="output",
                prefer="nearest",
                direction=direction,
            )
            input_x, input_y = {
                Direction.NORTH: (0, -1),
                Direction.EAST: (1, 0),
                Direction.SOUTH: (0, 1),
                Direction.WEST: (-1, 0),
            }[input_direction]
            output_x, output_y = {
                Direction.NORTH: (0, -1),
                Direction.EAST: (1, 0),
                Direction.SOUTH: (0, 1),
                Direction.WEST: (-1, 0),
            }[output_direction]
            score = (
                input_x * source_vector.x
                + input_y * source_vector.y
                - output_x * source_vector.x
                - output_y * source_vector.y
            )
            candidates.append((score, -direction, direction))
        return max(candidates)[-1]

    @staticmethod
    def _select_crude_wells(
        samples: list[Position],
        count: int,
        blocked: set[tuple[int, int]],
        *,
        reference: Position | None = None,
    ) -> list[Position]:
        selected: list[Position] = []
        for sample in sorted(
            samples,
            key=lambda value: (
                (
                    _distance_squared(value, reference)
                    if reference is not None
                    else 0
                ),
                value.y,
                value.x,
            ),
        ):
            position = Position(
                math.floor(sample.x) + 0.5,
                math.floor(sample.y) + 0.5,
            )
            tile_x, tile_y = _position_tile(position)
            footprint = {
                (x, y)
                for x in range(tile_x - 1, tile_x + 2)
                for y in range(tile_y - 1, tile_y + 2)
            }
            if footprint & blocked:
                continue
            if any(
                max(
                    abs(position.x - prior.x),
                    abs(position.y - prior.y),
                )
                < 4
                for prior in selected
            ):
                continue
            selected.append(position)
            if len(selected) == count:
                return selected
        raise MissionStrategyRequired(
            f"could not place {count} non-overlapping pumpjacks on surveyed wells"
        )

    def _route_solid_inputs(
        self,
        requirements: dict[str, float],
        chemical_positions: dict[str, list[Position]],
        chemical_actions: dict[str, list[str]],
        blocked_world: set[tuple[int, int]],
        occupied: set[tuple[int, int]],
        belt_tiles: set[tuple[int, int]],
        add_build,
        inserter_name: str,
        *,
        route_sources: bool = True,
        input_allocations: tuple[InputAllocation, ...] = (),
        underground_tunnels: set[tuple[int, int, int]] | None = None,
    ) -> list[InputEndpoint]:
        used: list[InputEndpoint] = []
        for item, required_rate in sorted(requirements.items()):
            consumers: list[tuple[Position, str, str]] = []
            for output_item, positions in sorted(chemical_positions.items()):
                recipe = self._recipe_for_output(output_item)
                if recipe is None or not any(
                    ingredient.name == item and ingredient.type == "item"
                    for ingredient in recipe.ingredients
                ):
                    continue
                for index, position in enumerate(positions):
                    consumers.append(
                        (
                            position,
                            chemical_actions[output_item][index],
                            output_item,
                        )
                    )
            if not consumers:
                continue
            belt_x = math.floor(consumers[0][0].x) - 3
            minimum_y = math.floor(min(value[0].y for value in consumers))
            maximum_y = math.floor(max(value[0].y for value in consumers))
            endpoints = self._endpoints(item)
            north_end = Position(belt_x + 0.5, minimum_y + 0.5)
            south_end = Position(belt_x + 0.5, maximum_y + 0.5)
            upstream = min(
                (north_end, south_end),
                key=lambda candidate: (
                    min(
                        (
                            _distance_squared(endpoint.position, candidate)
                            for endpoint in endpoints
                        ),
                        default=math.inf,
                    ),
                    candidate.y,
                    candidate.x,
                ),
            )
            belt_direction = (
                Direction.SOUTH
                if upstream == north_end
                else Direction.NORTH
            )
            local_belt_actions: dict[tuple[int, int], str] = {}
            for y in range(minimum_y, maximum_y + 1):
                position = Position(belt_x + 0.5, y + 0.5)
                local_belt_actions[(belt_x, y)] = add_build(
                    "transport-belt",
                    position,
                    belt_direction,
                    f"input:{item}",
                    f"chemistry-input-{item}",
                )
            for position, machine_action, output_item in consumers:
                y = math.floor(position.y)
                add_build(
                    inserter_name,
                    Position(belt_x + 1.5, y + 0.5),
                    Direction.WEST,
                    f"feed:{item}",
                    f"chemistry-{output_item}",
                    depends_on=(
                        machine_action,
                        local_belt_actions[(belt_x, y)],
                    ),
                )

            if not route_sources:
                continue
            allocated_rate_by_endpoint = {
                allocation.endpoint_id:
                allocation.allocated_rate_per_minute
                for allocation in input_allocations
                if allocation.item == item
                and allocation.allocated_rate_per_minute > 1e-6
            }
            if allocated_rate_by_endpoint:
                selected = [
                    endpoint
                    for endpoint in endpoints
                    if endpoint.id in allocated_rate_by_endpoint
                ]
                supplied = sum(
                    allocated_rate_by_endpoint[endpoint.id]
                    for endpoint in selected
                )
            else:
                selected = []
                supplied = 0.0
                for endpoint in sorted(
                    endpoints,
                    key=lambda value: (
                        -value.available_rate,
                        value.position.y,
                        value.position.x,
                        value.id,
                    ),
                ):
                    if endpoint.available_rate <= 1e-6:
                        continue
                    selected.append(endpoint)
                    supplied += endpoint.available_rate
                    if supplied + 1e-6 >= required_rate:
                        break
            if supplied + 1e-6 < required_rate:
                raise MissingInputError(
                    {item: required_rate},
                    {
                        item: {
                            "required": required_rate,
                            "declared": sum(
                                endpoint.rate_per_minute
                                for endpoint in self._endpoints(item)
                            ),
                            "usable": sum(
                                min(120.0, endpoint.rate_per_minute)
                                for endpoint in self._endpoints(item)
                            ),
                            "missing": required_rate - supplied,
                        }
                    },
                )

            network_targets = [upstream]
            for endpoint in selected:
                selected_route = None
                if (
                    endpoint.egress_inserter_position is not None
                    and endpoint.egress_belt_position is not None
                ):
                    source_choices = (
                        (
                            endpoint.egress_inserter_position,
                            endpoint.egress_belt_position,
                            _direction_between(
                                _position_tile(
                                    endpoint.egress_inserter_position
                                ),
                                _position_tile(endpoint.position),
                            ),
                        ),
                    )
                else:
                    source_choices = (
                        (
                            endpoint.position.offset(1, 0),
                            endpoint.position.offset(2, 0),
                            Direction.WEST,
                        ),
                        (
                            endpoint.position.offset(0, 1),
                            endpoint.position.offset(0, 2),
                            Direction.NORTH,
                        ),
                        (
                            endpoint.position.offset(0, -1),
                            endpoint.position.offset(0, -2),
                            Direction.SOUTH,
                        ),
                        (
                            endpoint.position.offset(-1, 0),
                            endpoint.position.offset(-2, 0),
                            Direction.EAST,
                        ),
                    )
                for inserter_position, start, direction in source_choices:
                    if (
                        _position_tile(inserter_position)
                        in blocked_world | occupied | belt_tiles
                        or _position_tile(start)
                        in blocked_world | occupied | belt_tiles
                    ):
                        continue
                    for target in sorted(
                        network_targets,
                        key=lambda value: (
                            _distance_squared(start, value),
                            value.y,
                            value.x,
                        ),
                    ):
                        route_blocked = (
                            blocked_world | occupied | belt_tiles
                        ) - {_position_tile(target)}
                        route_limit = _maximum_route_tiles(
                            start,
                            target,
                        )
                        path = _bounded_path(
                            start,
                            target,
                            route_blocked,
                            route_limit,
                        )
                        if (
                            path
                            and len(path) <= route_limit
                        ):
                            selected_route = (
                                inserter_position,
                                direction,
                                tuple(
                                    BeltRouteStep(point)
                                    for point in path
                                ),
                            )
                            break
                        underground_entity = self.catalog.entities.get(
                            "underground-belt"
                        )
                        underground_route = None
                        if (
                            underground_entity is not None
                            and underground_entity.available
                            and "underground-belt"
                            in self.catalog.items
                        ):
                            underground_route = (
                                _bounded_path_with_underground(
                                    start,
                                    target,
                                    route_blocked,
                                    route_limit,
                                    tunnel_occupancy=(
                                        underground_tunnels or set()
                                    ),
                                )
                            )
                        if underground_route is not None:
                            selected_route = (
                                inserter_position,
                                direction,
                                underground_route.steps,
                            )
                            break
                    if selected_route is not None:
                        break
                if selected_route is None:
                    raise MissionStrategyRequired(
                        f"no crossing-free {item} route connects endpoint "
                        f"{endpoint.id}"
                    )
                inserter_position, direction, route_steps = selected_route
                previous = add_build(
                    inserter_name,
                    inserter_position,
                    direction,
                    f"source:{item}",
                    f"source-{endpoint.id}",
                )
                emit_belt_route_steps(
                    route_steps,
                    lambda step, belt_direction, dependencies: add_build(
                        step.entity,
                        Position(
                            math.floor(step.position.x) + 0.5,
                            math.floor(step.position.y) + 0.5,
                        ),
                        belt_direction,
                        f"route:{item}",
                        f"route-{endpoint.id}",
                        depends_on=dependencies,
                        belt_to_ground_type=(
                            step.belt_to_ground_type
                        ),
                    ),
                    initial_dependency=previous,
                )
                if underground_tunnels is not None:
                    underground_tunnels.update(
                        _underground_tunnel_occupancy(route_steps)
                    )
                added_points = [
                    Position(
                        math.floor(step.position.x) + 0.5,
                        math.floor(step.position.y) + 0.5,
                    )
                    for step in route_steps
                    if step.entity == "transport-belt"
                ]
                network_targets.extend(added_points)
                used.append(endpoint)
        return used

    def _add_power_network(
        self,
        targets: list[tuple[Position, float]],
        power_anchor: Position,
        pole_name: str,
        blocked_world: set[tuple[int, int]],
        occupied: set[tuple[int, int]],
        belt_tiles: set[tuple[int, int]],
        add_build,
    ) -> None:
        pole = self.catalog.entities.get(pole_name)
        wire_distance = max(
            4.0,
            (pole.max_wire_distance if pole else 7.5) - 0.5,
        )
        supply = max(
            2.5,
            pole.supply_area_distance if pole else 2.5,
        )
        network: list[tuple[Position, str]] = [(power_anchor, "")]
        forbidden = blocked_world | occupied | belt_tiles
        for target, footprint_allowance in sorted(
            targets,
            key=lambda value: (value[0].y, value[0].x, value[1]),
        ):
            coverage = supply + footprint_allowance
            if any(
                abs(position.x - target.x) <= coverage
                and abs(position.y - target.y) <= coverage
                for position, _ in network
            ):
                continue
            radius = math.ceil(coverage)
            destinations = sorted(
                (
                    target.offset(offset_x, offset_y)
                    for offset_x in range(-radius, radius + 1)
                    for offset_y in range(-radius, radius + 1)
                    if max(abs(offset_x), abs(offset_y)) <= coverage
                    and _position_tile(
                        target.offset(offset_x, offset_y)
                    )
                    not in forbidden
                ),
                key=lambda destination: (
                    min(
                        _distance_squared(source, destination)
                        for source, _ in network
                    ),
                    _distance_squared(destination, target),
                    destination.y,
                    destination.x,
                ),
            )
            selected = None
            for destination in destinations:
                for source, previous in sorted(
                    network,
                    key=lambda value: (
                        _distance_squared(value[0], destination),
                        value[0].y,
                        value[0].x,
                    ),
                ):
                    pole_points = _wire_chain_points(
                        source,
                        destination,
                        forbidden,
                        wire_distance,
                    )
                    if pole_points:
                        selected = (pole_points, previous)
                        break
                if selected is not None:
                    break
            if selected is None:
                raise MissionStrategyRequired(
                    f"no routed electric-pole chain covers "
                    f"{target.x:g},{target.y:g}"
                )
            pole_points, previous = selected
            for snapped in pole_points:
                if _position_tile(snapped) in forbidden:
                    raise MissionStrategyRequired(
                        "could not route a collision-free fluid-stage power chain"
                    )
                action_id = add_build(
                    pole_name,
                    snapped,
                    Direction.NORTH,
                    "fluid-chemistry-power",
                    "fluid-chemistry-power",
                    depends_on=((previous,) if previous else ()),
                )
                forbidden.add(_position_tile(snapped))
                network.append((snapped, action_id))
                previous = action_id


class SulfuricElectronicsCapabilityPlanner(FluidChemistryCapabilityPlanner):
    id = "nauvis-sulfuric-electronics-v1"

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        reasons: list[str] = []
        if domain != "sulfuric-electronics":
            reasons.append(
                f"domain {domain or 'unspecified'} is not sulfuric electronics"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the sulfuric electronics compiler supports Nauvis only")
        for recipe_name in (
            "basic-oil-processing",
            "sulfur",
            "sulfuric-acid",
            *self._output_rates(),
        ):
            recipe = self.catalog.recipes.get(recipe_name)
            if (
                recipe is None
                or not recipe.enabled
                or recipe_name not in capabilities.recipes
            ):
                reasons.append(f"recipe {recipe_name} is not currently unlocked")
        for entity_name in (
            "pumpjack",
            "oil-refinery",
            "chemical-plant",
            "offshore-pump",
            "pipe",
            "transport-belt",
        ):
            if entity_name not in capabilities.entities:
                reasons.append(f"{entity_name} is not currently placeable")
        if not MiningCapabilityPlanner._chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not MiningCapabilityPlanner._pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        if not any(
            name in capabilities.entities for name in ("fast-inserter", "inserter")
        ):
            reasons.append("no currently placeable inserter is available")
        try:
            sizing = self._electronics_sizing()
            ProceduralPlanner._allocate_inputs(
                self._endpoints(),
                sizing["item_inputs"],
            )
            processing_recipe = self.catalog.recipes.get("processing-unit")
            if processing_recipe is not None:
                machine = self.catalog.machine_for_category(
                    processing_recipe.category,
                    "nauvis",
                )
                if machine.name not in capabilities.machines:
                    reasons.append(
                        f"{machine.name} is not currently available for processing-unit"
                    )
        except (MissionStrategyRequired, MissingInputError, ValueError) as exc:
            reasons.append(str(exc))
            return False, tuple(dict.fromkeys(reasons))
        context = self.snapshot.site_context or {}
        if not context.get("power_poles"):
            reasons.append("sulfuric electronics has no existing power anchor")
        if not context.get("offshore_pump_placements"):
            reasons.append("bounded survey has no offshore-pump placement")
        wells = context.get("resource_samples_by_name", {}).get("crude-oil", [])
        if len(wells) < sizing["pumpjack_count"]:
            reasons.append(
                f"bounded survey has {len(wells)} crude-oil wells; "
                f"the quote needs {sizing['pumpjack_count']}"
            )
        return not reasons, tuple(dict.fromkeys(reasons))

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
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=790.0 - len(plan.actions) / 1000.0,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def _electronics_sizing(self) -> dict[str, Any]:
        outputs = self._output_rates()
        unsupported = sorted(set(outputs) - {"processing-unit", "battery"})
        if unsupported:
            raise MissionStrategyRequired(
                "sulfuric electronics cannot produce " + ", ".join(unsupported)
            )
        if not outputs:
            raise MissionStrategyRequired(
                "sulfuric electronics has no requested outputs"
            )
        machine_counts: dict[str, int] = {}
        item_inputs: Counter[str] = Counter()
        acid_rate = 0.0
        power_kw = 0.0
        for output_item, output_rate in sorted(outputs.items()):
            recipe = self.catalog.recipes.get(output_item)
            if recipe is None or not recipe.enabled:
                raise MissionStrategyRequired(
                    f"recipe {output_item} is not currently available"
                )
            output = next(
                (
                    value
                    for value in recipe.products
                    if value.name == output_item
                    and value.type == "item"
                    and value.probability == 1
                ),
                None,
            )
            if output is None or output.amount <= 0:
                raise MissionStrategyRequired(
                    f"{output_item} has no deterministic item output"
                )
            machine = self.catalog.machine_for_category(
                recipe.category,
                "nauvis",
            )
            crafts = output_rate / output.amount
            capacity = machine.crafting_speed * 60 / recipe.energy
            machine_counts[output_item] = math.ceil(crafts / capacity)
            power_kw += machine_counts[output_item] * machine.energy_usage_kw
            for ingredient in recipe.ingredients:
                demand = crafts * ingredient.amount
                if ingredient.type == "fluid":
                    if ingredient.name != "sulfuric-acid":
                        raise MissionStrategyRequired(
                            f"{output_item} requires unsupported fluid "
                            f"{ingredient.name}"
                        )
                    acid_rate += demand
                else:
                    item_inputs[ingredient.name] += demand

        acid_recipe = self.catalog.recipes.get("sulfuric-acid")
        sulfur_recipe = self.catalog.recipes.get("sulfur")
        if acid_recipe is None or sulfur_recipe is None:
            raise MissionStrategyRequired(
                "sulfur and sulfuric-acid recipes are required"
            )
        acid_output = next(
            value
            for value in acid_recipe.products
            if value.name == "sulfuric-acid"
        )
        acid_crafts = acid_rate / acid_output.amount
        acid_machine = self._machine("chemical-plant")
        acid_count = max(
            1,
            math.ceil(
                acid_crafts
                / (acid_machine.crafting_speed * 60 / acid_recipe.energy)
            ),
        )
        sulfur_demand = acid_crafts * next(
            value.amount
            for value in acid_recipe.ingredients
            if value.name == "sulfur"
        )
        item_inputs["iron-plate"] += acid_crafts * next(
            value.amount
            for value in acid_recipe.ingredients
            if value.name == "iron-plate"
        )
        sulfur_output = next(
            value for value in sulfur_recipe.products if value.name == "sulfur"
        )
        sulfur_crafts = sulfur_demand / sulfur_output.amount
        sulfur_count = max(
            1,
            math.ceil(
                sulfur_crafts
                / (acid_machine.crafting_speed * 60 / sulfur_recipe.energy)
            ),
        )
        petroleum_rate = sulfur_crafts * next(
            value.amount
            for value in sulfur_recipe.ingredients
            if value.name == "petroleum-gas"
        )
        water_rate = (
            sulfur_crafts
            * next(
                value.amount
                for value in sulfur_recipe.ingredients
                if value.name == "water"
            )
            + acid_crafts
            * next(
                value.amount
                for value in acid_recipe.ingredients
                if value.name == "water"
            )
        )
        refinery_recipe = self.catalog.recipes.get("basic-oil-processing")
        refinery = self._machine("oil-refinery")
        if refinery_recipe is None:
            raise MissionStrategyRequired("basic-oil-processing is required")
        petroleum_output = next(
            value
            for value in refinery_recipe.products
            if value.name == "petroleum-gas"
        )
        petroleum_capacity = (
            petroleum_output.amount
            * refinery.crafting_speed
            * 60
            / refinery_recipe.energy
        )
        refinery_count = max(1, math.ceil(petroleum_rate / petroleum_capacity))
        crude_rate = petroleum_rate * (
            next(
                value.amount
                for value in refinery_recipe.ingredients
                if value.name == "crude-oil"
            )
            / petroleum_output.amount
        )
        return {
            "outputs": outputs,
            "machine_counts": machine_counts,
            "acid_count": acid_count,
            "sulfur_count": sulfur_count,
            "refinery_count": refinery_count,
            "pumpjack_count": max(
                1,
                math.ceil(crude_rate / self.conservative_crude_per_pumpjack),
            ),
            "crude_rate": crude_rate,
            "petroleum_rate": petroleum_rate,
            "water_rate": water_rate,
            "acid_rate": acid_rate,
            "sulfur_rate": sulfur_demand,
            "item_inputs": dict(item_inputs),
            "estimated_power_kw": power_kw
            + (acid_count + sulfur_count) * acid_machine.energy_usage_kw
            + refinery_count * refinery.energy_usage_kw,
        }

    def _output_rates(self) -> dict[str, float]:
        configured = self.stage.verification.get("output_rates") or {}
        return {
            str(item): float(rate)
            for item, rate in sorted(
                (configured or {
                    "processing-unit": 10.0,
                    "battery": 4.0,
                }).items()
            )
            if float(rate) > 0
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        sizing = self._electronics_sizing()
        allocations = ProceduralPlanner._allocate_inputs(
            self._endpoints(),
            sizing["item_inputs"],
        )
        context = self.snapshot.site_context or {}
        chest_name = MiningCapabilityPlanner._chest_name(capabilities)
        pole_name = MiningCapabilityPlanner._pole_name(capabilities)
        inserter_name = (
            "fast-inserter"
            if "fast-inserter" in capabilities.entities
            else "inserter"
        )
        if not chest_name or not pole_name:
            raise MissionStrategyRequired(
                "sulfuric electronics requires a chest and electric pole"
            )
        blocked_world = {
            _position_tile(Position.from_dict(value.get("position")))
            for value in context.get("blockers", [])
        }
        blocked_world.update(
            _position_tile(Position.from_dict(value.get("position")))
            for value in context.get("power_poles", [])
        )
        endpoint_tiles = {
            _position_tile(endpoint.position) for endpoint in self._endpoints()
        }
        water_tiles = _site_water_tiles(context)
        crude_points = [
            Position.from_dict(value.get("position"))
            for value in context.get("resource_samples_by_name", {}).get(
                "crude-oil",
                [],
            )
        ]
        resource_tiles = {_position_tile(value) for value in crude_points}
        leased_endpoints = [
            endpoint
            for endpoint in self._endpoints()
            if any(
                allocation.endpoint_id == endpoint.id
                and allocation.allocated_rate_per_minute > 0
                for allocation in allocations
            )
        ]
        preferred_anchor = None
        if leased_endpoints:
            preferred_anchor = Position(
                (
                    sum(endpoint.position.x for endpoint in leased_endpoints)
                    / len(leased_endpoints)
                    + 64
                ),
                sum(
                    endpoint.position.y for endpoint in leased_endpoints
                )
                / len(leased_endpoints),
            )
        anchor = self._component_anchor(
            blocked_world | endpoint_tiles | water_tiles | resource_tiles,
            width=112,
            height=72,
            preferred=preferred_anchor,
        )
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        output_contracts: list[dict[str, Any]] = []

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            recipe: str = "",
            depends_on: tuple[str, ...] = (),
        ) -> str:
            normalized = Position(
                math.floor(position.x) + 0.5,
                math.floor(position.y) + 0.5,
            )
            tile = _position_tile(normalized)
            existing = entity_at.get(tile)
            if existing is not None:
                if existing[0] != entity:
                    raise MissionStrategyRequired(
                        f"sulfuric electronics collision at {tile[0]},{tile[1]}"
                    )
                return existing[1]
            if tile in blocked_world or tile in occupied:
                raise MissionStrategyRequired(
                    f"existing structure blocks sulfuric electronics at "
                    f"{tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            payload: dict[str, Any] = {
                "entity": entity,
                "item": entity,
                "position": normalized.to_dict(),
                "direction": int(direction),
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
            }
            if recipe:
                payload["recipe"] = recipe
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    depends_on=depends_on,
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": normalized.to_dict(),
                    "direction": int(direction),
                    "role": role,
                    "block_id": block_id,
                }
            )
            required[entity] += 1
            entity_at[tile] = (entity, action_id)
            if entity == "transport-belt":
                belt_tiles.add(tile)
            else:
                occupied.add(tile)
            return action_id

        def reserve_machine(position: Position, radius: int) -> None:
            tile_x, tile_y = _position_tile(position)
            occupied.update(
                (x, y)
                for x in range(tile_x - radius, tile_x + radius + 1)
                for y in range(tile_y - radius, tile_y + radius + 1)
            )

        refinery_machine = self._machine("oil-refinery")
        chemical_machine = self._machine("chemical-plant")
        refinery_recipe = self.catalog.recipes["basic-oil-processing"]
        refinery_positions: list[Position] = []
        refinery_actions: list[str] = []
        refinery_input_ports: list[Position] = []
        refinery_input_directions: list[int] = []
        refinery_output_ports: list[Position] = []
        refinery_output_directions: list[int] = []
        for index in range(sizing["refinery_count"]):
            position = anchor.offset(0, index * 10)
            action_id = add_build(
                "oil-refinery",
                position,
                Direction.NORTH,
                "basic-oil-processing",
                f"oil-refining-{index + 1:02d}",
                recipe="basic-oil-processing",
            )
            reserve_machine(position, 2)
            refinery_positions.append(position)
            refinery_actions.append(action_id)
            port, direction = self._recipe_fluid_connection(
                refinery_machine,
                refinery_recipe,
                "crude-oil",
                position,
                production_type="input",
                prefer="west",
            )
            refinery_input_ports.append(port)
            refinery_input_directions.append(direction)
            port, direction = self._recipe_fluid_connection(
                refinery_machine,
                refinery_recipe,
                "petroleum-gas",
                position,
                production_type="output",
                prefer="east",
            )
            refinery_output_ports.append(port)
            refinery_output_directions.append(direction)

        sulfur_recipe = self.catalog.recipes["sulfur"]
        acid_recipe = self.catalog.recipes["sulfuric-acid"]
        sulfur_positions: list[Position] = []
        sulfur_actions: list[str] = []
        sulfur_ports: dict[str, list[tuple[Position, int]]] = {
            "water": [],
            "petroleum-gas": [],
        }
        for index in range(sizing["sulfur_count"]):
            position = anchor.offset(16, index * 8)
            action_id = add_build(
                "chemical-plant",
                position,
                Direction.EAST,
                "sulfur",
                f"sulfur-{index + 1:02d}",
                recipe="sulfur",
            )
            reserve_machine(position, 1)
            sulfur_positions.append(position)
            sulfur_actions.append(action_id)
            for fluid in ("water", "petroleum-gas"):
                sulfur_ports[fluid].append(
                    self._recipe_fluid_connection(
                        chemical_machine,
                        sulfur_recipe,
                        fluid,
                        position,
                        production_type="input",
                        prefer="north" if fluid == "petroleum-gas" else "south",
                    )
                )

        acid_positions: list[Position] = []
        acid_actions: list[str] = []
        acid_water_ports: list[tuple[Position, int]] = []
        acid_output_ports: list[tuple[Position, int]] = []
        for index in range(sizing["acid_count"]):
            position = anchor.offset(32, index * 8)
            acid_machine_direction = Direction.WEST
            action_id = add_build(
                "chemical-plant",
                position,
                acid_machine_direction,
                "sulfuric-acid",
                f"sulfuric-acid-{index + 1:02d}",
                recipe="sulfuric-acid",
            )
            reserve_machine(position, 1)
            acid_positions.append(position)
            acid_actions.append(action_id)
            acid_water_ports.append(
                self._recipe_fluid_connection(
                    chemical_machine,
                    acid_recipe,
                    "water",
                    position,
                    production_type="input",
                    prefer="south",
                    direction=acid_machine_direction,
                )
            )
            acid_output_ports.append(
                self._recipe_fluid_connection(
                    chemical_machine,
                    acid_recipe,
                    "sulfuric-acid",
                    position,
                    production_type="output",
                    prefer="east",
                    direction=acid_machine_direction,
                )
            )

        process_positions: dict[str, list[Position]] = {}
        process_actions: dict[str, list[str]] = {}
        process_acid_ports: list[tuple[Position, int, str]] = []
        row_y = {
            "battery": anchor.y,
            "processing-unit": anchor.y + 24,
        }
        for output_item in sorted(sizing["outputs"]):
            recipe = self.catalog.recipes[output_item]
            machine = self.catalog.machine_for_category(
                recipe.category,
                "nauvis",
            )
            positions: list[Position] = []
            machine_actions: list[str] = []
            for index in range(sizing["machine_counts"][output_item]):
                position = Position(
                    anchor.x + 48 + index * 8,
                    row_y[output_item],
                )
                block_id = f"{output_item}-{index + 1:02d}"
                machine_direction = (
                    Direction.WEST
                    if output_item == "battery"
                    else Direction.NORTH
                )
                action_id = add_build(
                    machine.name,
                    position,
                    machine_direction,
                    output_item,
                    block_id,
                    recipe=recipe.name,
                )
                reserve_machine(position, 1)
                positions.append(position)
                machine_actions.append(action_id)
                process_acid_ports.append(
                    (
                        *self._recipe_fluid_connection(
                            machine,
                            recipe,
                            "sulfuric-acid",
                            position,
                            production_type="input",
                            prefer="south",
                            direction=machine_direction,
                        ),
                        action_id,
                    )
                )
                output_inserter = add_build(
                    inserter_name,
                    position.offset(2, 0),
                    Direction.WEST,
                    f"output:{output_item}",
                    block_id,
                    depends_on=(action_id,),
                )
                chest_position = position.offset(3, 0)
                output_chest = add_build(
                    chest_name,
                    chest_position,
                    Direction.NORTH,
                    f"buffer:{output_item}",
                    block_id,
                    depends_on=(output_inserter,),
                )
                endpoint_id = (
                    f"fc-mission-input-{self.mission.spec.id}-"
                    f"{self.stage.id}-{output_item}-{index + 1:02d}"
                )
                register_id = f"register-{output_item}-{index + 1:02d}"
                per_machine_rate = (
                    sizing["outputs"][output_item]
                    / sizing["machine_counts"][output_item]
                )
                actions.append(
                    PlanAction(
                        register_id,
                        "register_input",
                        f"Register {output_item} output.",
                        {
                            "endpoint_id": endpoint_id,
                            "entity": chest_name,
                            "item": output_item,
                            "rate_per_minute": per_machine_rate,
                            "position": chest_position.to_dict(),
                            "owner_player": self.mission.spec.owner_player,
                            "block_id": block_id,
                        },
                        depends_on=(output_chest,),
                        idempotency_key=(
                            f"{self.mission.spec.id}:{self.stage.id}:"
                            f"{register_id}"
                        ),
                    )
                )
                output_contracts.append(
                    {
                        "endpoint_id": endpoint_id,
                        "item": output_item,
                        "rate_per_minute": per_machine_rate,
                        "position": chest_position.to_dict(),
                    }
                )
            process_positions[output_item] = positions
            process_actions[output_item] = machine_actions

        item_trunks: dict[str, list[Position]] = {}

        def horizontal_trunk(
            item: str,
            centers: list[Position],
            belt_y: float,
            *,
            long_handed: bool = False,
            side: str = "north",
        ) -> None:
            if not centers:
                return
            left = math.floor(min(value.x for value in centers)) - 8
            right = max(
                math.floor(max(value.x for value in centers)) + 3,
                math.floor(anchor.x) + 104,
            )
            trunk_positions: list[Position] = []
            for tile_x in range(left, right + 1):
                belt_position = Position(tile_x + 0.5, belt_y)
                add_build(
                    "transport-belt",
                    belt_position,
                    Direction.EAST,
                    f"input:{item}",
                    f"input-{item}",
                )
                trunk_positions.append(belt_position)
            item_trunks[item] = trunk_positions
            for center in centers:
                machine_action = next(
                    action.id
                    for action in actions
                    if action.type == "build"
                    and action.payload.get("recipe")
                    and _position_tile(
                        Position.from_dict(action.payload.get("position"))
                    )
                    == _position_tile(center)
                )
                inserter_x = center.x + (1 if long_handed else 0)
                inserter_y = (
                    center.y - 2 if side == "north" else center.y + 2
                )
                add_build(
                    "long-handed-inserter"
                    if long_handed
                    else inserter_name,
                    Position(inserter_x, inserter_y),
                    Direction.NORTH if side == "north" else Direction.SOUTH,
                    f"feed:{item}",
                    f"input-{item}",
                    depends_on=(machine_action,),
                )

        if acid_positions:
            iron_centers = [
                *acid_positions,
                *process_positions.get("battery", []),
            ]
            horizontal_trunk(
                "iron-plate",
                iron_centers,
                anchor.y - 3,
            )
        horizontal_trunk(
            "copper-plate",
            process_positions.get("battery", []),
            anchor.y + 3,
            side="south",
        )
        horizontal_trunk(
            "electronic-circuit",
            process_positions.get("processing-unit", []),
            anchor.y + 27,
            side="south",
        )
        horizontal_trunk(
            "advanced-circuit",
            process_positions.get("processing-unit", []),
            anchor.y + 28,
            long_handed=True,
            side="south",
        )

        sulfur_source = sulfur_positions[0]
        acid_target = acid_positions[0]
        sulfur_output = add_build(
            inserter_name,
            sulfur_source.offset(2, 0),
            Direction.WEST,
            "output:sulfur",
            "sulfur-transfer",
            depends_on=(sulfur_actions[0],),
        )
        previous = sulfur_output
        for tile_x in range(
            math.floor(sulfur_source.x) + 3,
            math.floor(acid_target.x) - 2,
        ):
            previous = add_build(
                "transport-belt",
                Position(tile_x + 0.5, sulfur_source.y),
                Direction.EAST,
                "route:sulfur",
                "sulfur-transfer",
                depends_on=(previous,),
            )
        add_build(
            inserter_name,
            acid_target.offset(-2, 0),
            Direction.WEST,
            "feed:sulfur",
            "sulfur-transfer",
            depends_on=(acid_actions[0], previous),
        )

        used_inputs: list[InputEndpoint] = []

        pumpjack_positions = self._select_crude_wells(
            crude_points,
            sizing["pumpjack_count"],
            blocked_world | occupied | belt_tiles,
            reference=anchor,
        )
        pumpjack_spec = self.catalog.entities["pumpjack"]
        pumpjack_ports: list[tuple[Position, int, str]] = []
        for index, position in enumerate(pumpjack_positions, start=1):
            action_id = add_build(
                "pumpjack",
                position,
                Direction.NORTH,
                "extract:crude-oil",
                f"crude-oil-{index:02d}",
            )
            reserve_machine(position, 1)
            port, direction = self._entity_fluid_connection(
                pumpjack_spec,
                position,
                Direction.NORTH,
                "output",
                "north",
            )
            pumpjack_ports.append((port, direction, action_id))

        offshore_spec = self.catalog.entities["offshore-pump"]
        offshore_placement = min(
            context.get("offshore_pump_placements", []),
            key=lambda value: (
                _distance_squared(
                    Position.from_dict(value.get("position")),
                    acid_positions[0],
                ),
                float(value.get("position", {}).get("y", 0)),
                float(value.get("position", {}).get("x", 0)),
                int(value.get("direction", 0)),
            ),
        )
        offshore_position = Position.from_dict(
            offshore_placement.get("position")
        )
        offshore_direction = int(
            offshore_placement.get("direction", Direction.NORTH)
        )
        offshore_action = add_build(
            "offshore-pump",
            offshore_position,
            offshore_direction,
            "extract:water",
            "water-intake",
        )
        water_port, water_direction = self._entity_fluid_connection(
            offshore_spec,
            offshore_position,
            offshore_direction,
            "output",
            "nearest",
        )

        fluid_requests: list[FluidRouteRequest] = []
        for index, (port, direction, action_id) in enumerate(
            pumpjack_ports,
            start=1,
        ):
            refinery_index = min(
                range(len(refinery_input_ports)),
                key=lambda value: (
                    _distance_squared(port, refinery_input_ports[value]),
                    value,
                ),
            )
            fluid_requests.append(
                FluidRouteRequest(
                    f"crude-source-{index:02d}",
                    "crude-oil",
                    port,
                    refinery_input_ports[refinery_index],
                    source_dependency=action_id,
                    target_dependency=refinery_actions[refinery_index],
                    block_id="crude-trunk",
                    source_clearance=self._port_clearance(port, direction),
                    target_clearance=self._port_clearance(
                        refinery_input_ports[refinery_index],
                        refinery_input_directions[refinery_index],
                    ),
                )
            )
        petroleum_hub = refinery_output_ports[0]
        for index in range(1, len(refinery_output_ports)):
            fluid_requests.append(
                FluidRouteRequest(
                    f"petroleum-source-{index + 1:02d}",
                    "petroleum-gas",
                    refinery_output_ports[index],
                    petroleum_hub,
                    source_dependency=refinery_actions[index],
                    target_dependency=refinery_actions[0],
                    block_id="petroleum-trunk",
                    source_clearance=self._port_clearance(
                        refinery_output_ports[index],
                        refinery_output_directions[index],
                    ),
                    target_clearance=self._port_clearance(
                        petroleum_hub,
                        refinery_output_directions[0],
                    ),
                )
            )
        for index, ((port, direction), action_id) in enumerate(
            zip(sulfur_ports["petroleum-gas"], sulfur_actions),
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    f"petroleum-consumer-{index:02d}",
                    "petroleum-gas",
                    petroleum_hub,
                    port,
                    source_dependency=refinery_actions[0],
                    target_dependency=action_id,
                    block_id="petroleum-trunk",
                    source_clearance=self._port_clearance(
                        petroleum_hub,
                        refinery_output_directions[0],
                    ),
                    target_clearance=self._port_clearance(port, direction),
                )
            )
        water_consumers = [
            *(
                (port, direction, action_id)
                for (port, direction), action_id in zip(
                    sulfur_ports["water"],
                    sulfur_actions,
                )
            ),
            *(
                (port, direction, action_id)
                for (port, direction), action_id in zip(
                    acid_water_ports,
                    acid_actions,
                )
            ),
        ]
        for index, (port, direction, action_id) in enumerate(
            water_consumers,
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    f"water-consumer-{index:02d}",
                    "water",
                    water_port,
                    port,
                    source_dependency=offshore_action,
                    target_dependency=action_id,
                    block_id="water-trunk",
                    source_clearance=self._port_clearance(
                        water_port,
                        water_direction,
                    ),
                    target_clearance=self._port_clearance(port, direction),
                )
            )
        acid_hub, acid_direction = acid_output_ports[0]
        for index, (port, direction, action_id) in enumerate(
            process_acid_ports,
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    f"acid-consumer-{index:02d}",
                    "sulfuric-acid",
                    acid_hub,
                    port,
                    source_dependency=acid_actions[0],
                    target_dependency=action_id,
                    block_id="sulfuric-acid-trunk",
                    source_clearance=self._port_clearance(
                        acid_hub,
                        acid_direction,
                    ),
                    target_clearance=self._port_clearance(port, direction),
                )
            )

        def append_pipe_actions(
            compiled_actions: Iterable[PlanAction],
        ) -> None:
            for action in compiled_actions:
                actions.append(action)
                position = Position.from_dict(action.payload["position"])
                occupied.add(_position_tile(position))
                entity_name = str(action.payload["entity"])
                required[entity_name] += 1
                previews.append(
                    {
                        "name": entity_name,
                        "position": position.to_dict(),
                        "direction": int(action.payload["direction"]),
                        "role": f"fluid:{action.payload['fluid']}",
                        "block_id": str(
                            action.payload.get("block_id", "")
                        ),
                    }
                )

        fluid_leg_tiles = {
            _position_tile(position)
            for request in fluid_requests
            for position in (
                request.source,
                request.target,
                *request.source_clearance,
                *request.target_clearance,
            )
        }
        local_fluid_collisions = sorted(fluid_leg_tiles & belt_tiles)
        if local_fluid_collisions:
            raise MissionStrategyRequired(
                "local ingredient belts overlap fluidbox clearance at "
                + ", ".join(
                    f"{x},{y}" for x, y in local_fluid_collisions
                )
            )
        fluid_escape_tiles = set(fluid_leg_tiles)
        for request in fluid_requests:
            for position in (
                request.source_clearance[-1]
                if request.source_clearance
                else request.source,
                request.target_clearance[-1]
                if request.target_clearance
                else request.target,
            ):
                tile_x, tile_y = _position_tile(position)
                fluid_escape_tiles.update(
                    {
                        (tile_x + 1, tile_y),
                        (tile_x - 1, tile_y),
                        (tile_x, tile_y + 1),
                        (tile_x, tile_y - 1),
                    }
                )

        used_inputs = self._route_registered_items(
            sizing["item_inputs"],
            allocations,
            item_trunks,
            blocked_world | water_tiles | fluid_escape_tiles,
            occupied,
            belt_tiles,
            add_build,
            inserter_name,
        )

        water_escape = {
            (
                _position_tile(water_port)[0] + offset_x,
                _position_tile(water_port)[1] + offset_y,
            )
            for offset_x, offset_y in (
                (0, 0),
                (1, 0),
                (-1, 0),
                (0, 1),
                (0, -1),
            )
        }
        pipe_candidates = []
        errors: list[str] = []
        fluids = tuple(sorted({request.fluid for request in fluid_requests}))
        for priority in ((), *permutations(fluids)):
            try:
                pipe_actions, route_ids = compile_fluid_pipe_routes(
                    fluid_requests,
                    blocked_tiles=(
                        blocked_world
                        | occupied
                        | belt_tiles
                        | (water_tiles - water_escape)
                    ),
                    underground_crossing_tiles=(
                        belt_tiles
                        if "pipe-to-ground" in capabilities.entities
                        else ()
                    ),
                    owner_player=self.mission.spec.owner_player,
                    idempotency_prefix=(
                        f"{self.mission.spec.id}:{self.stage.id}"
                    ),
                    fluid_priority=priority,
                )
                pipe_candidates.append(
                    (len(pipe_actions), priority, pipe_actions, route_ids)
                )
            except ValueError as exc:
                errors.append(f"{','.join(priority)}: {exc}")
        if not pipe_candidates:
            raise MissionStrategyRequired(
                "all sulfuric-electronics pipe orders failed: "
                + " | ".join(errors[:8])
                + (
                    f" | {len(errors) - 8} additional orders failed"
                    if len(errors) > 8
                    else ""
                )
            )
        _, _, pipe_actions, route_action_ids = min(
            pipe_candidates,
            key=lambda value: (value[0], value[1]),
        )
        append_pipe_actions(pipe_actions)

        power_targets = [
            *((position, 2.0) for position in refinery_positions),
            *((position, 1.0) for position in sulfur_positions),
            *((position, 1.0) for position in acid_positions),
            *(
                (position, 1.0)
                for positions in process_positions.values()
                for position in positions
            ),
            *((position, 1.0) for position in pumpjack_positions),
            (offshore_position, 0.5),
            *(
                (
                    Position.from_dict(action.payload["position"]),
                    0.0,
                )
                for action in actions
                if action.type == "build"
                and str(action.payload.get("entity", "")).endswith(
                    "inserter"
                )
            ),
        ]
        power_anchor = min(
            (
                Position.from_dict(value.get("position"))
                for value in context.get("power_poles", [])
            ),
            key=lambda value: (
                min(
                    _distance_squared(value, target)
                    for target, _ in power_targets
                ),
                value.y,
                value.x,
            ),
        )
        self._add_power_network(
            power_targets,
            power_anchor,
            pole_name,
            blocked_world | water_tiles,
            occupied,
            belt_tiles,
            add_build,
        )

        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        targets = tuple(
            VerificationTarget(item, rate, rate * 0.9, "final")
            for item, rate in sorted(sizing["outputs"].items())
        )
        verification = VerificationSpec(
            targets[0].item,
            targets[0].target_rate_per_minute,
            targets[0].minimum_rate_per_minute,
            targets=targets,
            domain="sulfuric-electronics-outputs",
            contracts={
                "endpoints": output_contracts,
                "fluid_routes": [
                    {
                        "id": request.id,
                        "fluid": request.fluid,
                        "action_ids": list(
                            route_action_ids.get(request.id, ())
                        ),
                    }
                    for request in sorted(
                        fluid_requests,
                        key=lambda value: value.id,
                    )
                ],
            },
        )
        quote = {
            "materials": dict(required),
            "power_kw": sizing["estimated_power_kw"],
            "area_tiles": _area_for_previews(previews),
        }
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Basic oil, sulfur, and sulfuric-acid cells feeding measured "
                "electronics outputs from leased solid-item contracts."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Crude oil and water feed dedicated verified fluid networks.",
                "Sulfuric acid reaches every approved electronics machine.",
                "Processing-unit and battery buffers remain registered.",
                "Measured outputs reach at least 90 percent of their quotes.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            expected_metrics={
                **sizing["outputs"],
                "sulfuric-acid": sizing["acid_rate"],
                "estimated_power_kw": sizing["estimated_power_kw"],
            },
            planner_version=self.id,
            input_endpoints=tuple(used_inputs),
            input_allocations=allocations,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=3,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _component_anchor(
        self,
        blocked: set[tuple[int, int]],
        *,
        width: int,
        height: int,
        preferred: Position | None = None,
    ) -> Position:
        zone = self.mission.envelope.expansion_zones[0]
        bounds = dict(zone.get("area") or zone)
        left = math.floor(float(bounds["left_top_x"])) + 8
        top = math.floor(float(bounds["left_top_y"])) + 8
        right = math.ceil(float(bounds["right_bottom_x"])) - width - 8
        bottom = math.ceil(float(bounds["right_bottom_y"])) - height - 8
        if right < left or bottom < top:
            raise MissionStrategyRequired(
                "the approved zone is too small for sulfuric electronics"
            )
        center = preferred or Position(
            (left + right) / 2,
            (top + bottom) / 2 + height / 2,
        )
        candidates = sorted(
            (
                Position(x + 0.5, y + height / 2 + 0.5)
                for x in range(left, right + 1, 32)
                for y in range(top, bottom + 1, 32)
            ),
            key=lambda value: (
                _distance_squared(
                    value,
                    center,
                ),
                value.y,
                value.x,
            ),
        )
        for candidate in candidates:
            candidate_left = math.floor(candidate.x) - 6
            candidate_top = math.floor(candidate.y - height / 2)
            footprint = {
                (x, y)
                for x in range(candidate_left, candidate_left + width)
                for y in range(candidate_top, candidate_top + height)
            }
            if not footprint & blocked:
                return candidate
        raise MissionStrategyRequired(
            "no open approved-zone band fits sulfuric electronics"
        )

    def _route_registered_items(
        self,
        requirements: dict[str, float],
        allocations: tuple[InputAllocation, ...],
        targets: dict[str, list[Position]],
        blocked_world: set[tuple[int, int]],
        occupied: set[tuple[int, int]],
        belt_tiles: set[tuple[int, int]],
        add_build,
        inserter_name: str,
    ) -> list[InputEndpoint]:
        endpoint_by_id = {endpoint.id: endpoint for endpoint in self._endpoints()}
        groups: dict[
            str,
            tuple[list[InputEndpoint], list[Position]],
        ] = {}
        for item, required_rate in sorted(requirements.items()):
            item_targets = targets.get(item)
            if not item_targets:
                raise MissionStrategyRequired(
                    f"sulfuric electronics has no local {item} trunk"
                )
            selected = [
                endpoint_by_id[allocation.endpoint_id]
                for allocation in allocations
                if allocation.item == item
                and allocation.allocated_rate_per_minute > 0
            ]
            allocated = sum(
                allocation.allocated_rate_per_minute
                for allocation in allocations
                if allocation.item == item
            )
            if allocated + 1e-6 < required_rate:
                raise MissionStrategyRequired(
                    f"allocated {item} rate is short for sulfuric electronics"
                )
            groups[item] = (selected, list(item_targets))

        source_options = (
            (Position(1, 0), Position(2, 0), Direction.WEST),
            (Position(0, 1), Position(0, 2), Direction.NORTH),
            (Position(0, -1), Position(0, -2), Direction.SOUTH),
            (Position(-1, 0), Position(-2, 0), Direction.EAST),
        )
        candidates: list[
            tuple[
                int,
                tuple[str, ...],
                list[
                    tuple[
                        str,
                        InputEndpoint,
                        Position,
                        int,
                        list[Position],
                    ]
                ],
            ]
        ] = []
        failures: list[str] = []
        item_orders = permutations(sorted(groups))
        for item_order in item_orders:
            simulated_occupied = set(occupied)
            simulated_belts = set(belt_tiles)
            network_targets = {
                item: list(item_targets)
                for item, (_, item_targets) in groups.items()
            }
            records: list[
                tuple[
                    str,
                    InputEndpoint,
                    Position,
                    int,
                    list[Position],
                ]
            ] = []
            failed = False
            for item in item_order:
                selected, _ = groups[item]
                for endpoint in selected:
                    route_options: list[
                        tuple[
                            int,
                            int,
                            int,
                            int,
                            Position,
                            int,
                            list[Position],
                        ]
                    ] = []
                    for option_index, (
                        inserter_offset,
                        start_offset,
                        direction,
                    ) in enumerate(source_options):
                        inserter_position = endpoint.position.offset(
                            inserter_offset.x,
                            inserter_offset.y,
                        )
                        start = endpoint.position.offset(
                            start_offset.x,
                            start_offset.y,
                        )
                        if (
                            _position_tile(inserter_position)
                            in (
                                blocked_world
                                | simulated_occupied
                                | simulated_belts
                            )
                            or _position_tile(start)
                            in (
                                blocked_world
                                | simulated_occupied
                                | simulated_belts
                            )
                        ):
                            continue
                        goals = {
                            _position_tile(position)
                            for position in network_targets[item]
                        }
                        path = _bounded_path_to_any(
                            start,
                            goals,
                            (
                                blocked_world
                                | simulated_occupied
                                | simulated_belts
                            ),
                            1024,
                        )
                        if path:
                            merge_target = path[-1]
                        if (
                            not path
                            or len(path)
                            > _maximum_route_tiles(
                                start,
                                merge_target,
                            )
                        ):
                            continue
                        route_options.append(
                            (
                                len(path),
                                option_index,
                                _position_tile(merge_target)[1],
                                _position_tile(merge_target)[0],
                                inserter_position,
                                direction,
                                path,
                            )
                        )
                    if not route_options:
                        failures.append(
                            f"{','.join(item_order)} stopped at "
                            f"{endpoint.id}"
                        )
                        failed = True
                        break
                    (
                        _,
                        _,
                        _,
                        _,
                        inserter_position,
                        direction,
                        path,
                    ) = min(route_options)
                    simulated_occupied.add(
                        _position_tile(inserter_position)
                    )
                    added = [
                        Position(
                            math.floor(point.x) + 0.5,
                            math.floor(point.y) + 0.5,
                        )
                        for point in path[:-1]
                    ]
                    simulated_belts.update(
                        _position_tile(position) for position in added
                    )
                    network_targets[item].extend(added)
                    records.append(
                        (
                            item,
                            endpoint,
                            inserter_position,
                            direction,
                            path,
                        )
                    )
                if failed:
                    break
            if not failed:
                candidates.append(
                    (
                        sum(len(record[4]) - 1 for record in records),
                        item_order,
                        records,
                    )
                )

        if not candidates:
            details = " | ".join(failures[:8])
            raise MissionStrategyRequired(
                "no crossing-free solid-input route set exists"
                + (f": {details}" if details else "")
            )

        _, _, records = min(
            candidates,
            key=lambda value: (value[0], value[1]),
        )
        used: list[InputEndpoint] = []
        for item, endpoint, inserter_position, direction, path in records:
            previous = add_build(
                inserter_name,
                inserter_position,
                direction,
                f"source:{item}",
                f"source-{endpoint.id}",
            )
            for index, point in enumerate(path[:-1]):
                following = path[index + 1]
                normalized = Position(
                    math.floor(point.x) + 0.5,
                    math.floor(point.y) + 0.5,
                )
                previous = add_build(
                    "transport-belt",
                    normalized,
                    _direction_between(
                        _position_tile(point),
                        _position_tile(following),
                    ),
                    f"route:{item}",
                    f"route-{endpoint.id}",
                    depends_on=(previous,),
                )
            used.append(endpoint)
        return used


class WaterFedAssemblyCapabilityPlanner(SulfuricElectronicsCapabilityPlanner):
    id = "nauvis-water-fed-assembly-v1"

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        reasons: list[str] = []
        if domain != "water-fed-assembly":
            reasons.append(
                f"domain {domain or 'unspecified'} is not water-fed assembly"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the water-fed assembly compiler supports Nauvis only")
        try:
            sizing = self._water_sizing()
            ProceduralPlanner._allocate_inputs(
                self._endpoints(),
                sizing["item_inputs"],
            )
        except (MissionStrategyRequired, MissingInputError, ValueError) as exc:
            reasons.append(str(exc))
            return False, tuple(dict.fromkeys(reasons))
        for recipe_name in sizing["recipes"]:
            if recipe_name not in capabilities.recipes:
                reasons.append(f"recipe {recipe_name} is not currently unlocked")
        for entity in (
            sizing["machine"].name,
            "offshore-pump",
            "pipe",
            "transport-belt",
        ):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if not any(
            name in capabilities.entities
            for name in ("fast-inserter", "inserter")
        ):
            reasons.append("no currently placeable inserter is available")
        if (
            any(
                len(
                    [
                        ingredient
                        for ingredient in recipe.ingredients
                        if ingredient.type == "item"
                    ]
                )
                == 2
                for recipe in sizing["recipes"].values()
            )
            and "long-handed-inserter" not in capabilities.entities
        ):
            reasons.append(
                "two-solid water-fed recipes require long-handed-inserters"
            )
        if not MiningCapabilityPlanner._chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not MiningCapabilityPlanner._pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        context = self.snapshot.site_context or {}
        if not context.get("offshore_pump_placements"):
            reasons.append("bounded survey has no offshore-pump placement")
        if not context.get("power_poles"):
            reasons.append("water-fed assembly has no existing power anchor")
        return not reasons, tuple(dict.fromkeys(reasons))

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
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=_preview_area(plan),
            throughput_headroom=1,
            risk=plan.risk,
            score=860 - len(plan.actions) / 1000,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def _output_rates(self) -> dict[str, float]:
        return {
            str(item): float(rate)
            for item, rate in sorted(
                (
                    self.stage.verification.get("output_rates")
                    or {"concrete": 60.0}
                ).items()
            )
            if float(rate) > 0
        }

    def _water_sizing(self) -> dict[str, Any]:
        outputs = self._output_rates()
        if not outputs:
            raise MissionStrategyRequired(
                "water-fed assembly has no requested outputs"
            )
        recipes: dict[str, Any] = {}
        item_inputs: Counter[str] = Counter()
        water_rate = 0.0
        machine_counts: dict[str, int] = {}
        selected_machine = None
        power_kw = 0.0
        for output_item, output_rate in outputs.items():
            recipe = self.catalog.recipe_for_product(output_item)
            if recipe is None or not recipe.enabled:
                raise MissionStrategyRequired(
                    f"no enabled deterministic recipe produces {output_item}"
                )
            products = [
                value
                for value in recipe.products
                if value.name == output_item
                and value.type == "item"
                and value.probability == 1
            ]
            fluids = [
                value
                for value in recipe.ingredients
                if value.type == "fluid"
            ]
            solids = [
                value
                for value in recipe.ingredients
                if value.type == "item"
            ]
            if (
                len(products) != 1
                or products[0].amount <= 0
                or len(fluids) != 1
                or fluids[0].name != "water"
                or len(solids) == 0
                or len(solids) > 2
            ):
                raise MissionStrategyRequired(
                    f"{recipe.name} is not a supported one-water, one-or-two-solid recipe"
                )
            machine = self.catalog.machine_for_category(
                recipe.category,
                "nauvis",
            )
            if selected_machine is not None and machine.name != selected_machine.name:
                raise MissionStrategyRequired(
                    "water-fed assembly outputs require different machine types"
                )
            selected_machine = machine
            crafts = output_rate / products[0].amount
            count = max(
                1,
                math.ceil(
                    crafts
                    / (machine.crafting_speed * 60 / recipe.energy)
                ),
            )
            machine_counts[output_item] = count
            power_kw += count * machine.energy_usage_kw
            water_rate += crafts * fluids[0].amount
            for ingredient in solids:
                item_inputs[ingredient.name] += crafts * ingredient.amount
            recipes[output_item] = recipe
        if selected_machine is None:
            raise MissionStrategyRequired(
                "water-fed assembly found no crafting machine"
            )
        return {
            "outputs": outputs,
            "recipes": recipes,
            "item_inputs": dict(item_inputs),
            "water_rate": water_rate,
            "machine_counts": machine_counts,
            "machine": selected_machine,
            "estimated_power_kw": power_kw,
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        sizing = self._water_sizing()
        allocations = ProceduralPlanner._allocate_inputs(
            self._endpoints(),
            sizing["item_inputs"],
        )
        context = self.snapshot.site_context or {}
        chest_name = MiningCapabilityPlanner._chest_name(capabilities)
        pole_name = MiningCapabilityPlanner._pole_name(capabilities)
        inserter_name = (
            "fast-inserter"
            if "fast-inserter" in capabilities.entities
            else "inserter"
        )
        if not chest_name or not pole_name:
            raise MissionStrategyRequired(
                "water-fed assembly requires a chest and electric pole"
            )
        blocked_world: set[tuple[int, int]] = set()
        wide_types = {
            "assembling-machine",
            "furnace",
            "lab",
            "mining-drill",
            "rocket-silo",
        }
        for value in context.get("blockers", []):
            tile_x, tile_y = _position_tile(
                Position.from_dict(value.get("position"))
            )
            radius = 2 if str(value.get("type", "")) in wide_types else 0
            blocked_world.update(
                (x, y)
                for x in range(tile_x - radius, tile_x + radius + 1)
                for y in range(tile_y - radius, tile_y + radius + 1)
            )
        blocked_world.update(
            _position_tile(Position.from_dict(value.get("position")))
            for value in context.get("power_poles", [])
        )
        endpoint_tiles = {
            _position_tile(endpoint.position) for endpoint in self._endpoints()
        }
        water_tiles = _site_water_tiles(context)
        leased = [
            endpoint
            for endpoint in self._endpoints()
            if any(
                allocation.endpoint_id == endpoint.id
                and allocation.allocated_rate_per_minute > 0
                for allocation in allocations
            )
        ]
        preferred = (
            Position(
                sum(value.position.x for value in leased) / len(leased) + 48,
                sum(value.position.y for value in leased) / len(leased),
            )
            if leased
            else None
        )
        machine_total = sum(sizing["machine_counts"].values())
        anchor = self._component_anchor(
            blocked_world | endpoint_tiles | water_tiles,
            width=max(88, machine_total * 8 + 40),
            height=56,
            preferred=preferred,
        )
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        output_contracts: list[dict[str, Any]] = []

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            recipe: str = "",
            depends_on: tuple[str, ...] = (),
        ) -> str:
            normalized = Position(
                math.floor(position.x) + 0.5,
                math.floor(position.y) + 0.5,
            )
            tile = _position_tile(normalized)
            existing = entity_at.get(tile)
            if existing is not None:
                if existing[0] != entity:
                    raise MissionStrategyRequired(
                        f"water-fed assembly collision at {tile[0]},{tile[1]}"
                    )
                return existing[1]
            if tile in blocked_world or tile in occupied:
                raise MissionStrategyRequired(
                    f"existing structure blocks water-fed assembly at "
                    f"{tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            entity_spec = self.catalog.entities.get(entity)
            item = entity_spec.item if entity_spec is not None else entity
            payload: dict[str, Any] = {
                "entity": entity,
                "item": item,
                "position": normalized.to_dict(),
                "direction": int(direction),
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
                "role": role,
            }
            if recipe:
                payload["recipe"] = recipe
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    depends_on=depends_on,
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": normalized.to_dict(),
                    "direction": int(direction),
                    "role": role,
                    "block_id": block_id,
                }
            )
            required[item] += 1
            entity_at[tile] = (entity, action_id)
            if entity == "transport-belt":
                belt_tiles.add(tile)
            else:
                occupied.add(tile)
            return action_id

        def reserve_machine(position: Position) -> None:
            tile_x, tile_y = _position_tile(position)
            occupied.update(
                (x, y)
                for x in range(tile_x - 1, tile_x + 2)
                for y in range(tile_y - 1, tile_y + 2)
            )

        machine_positions: list[tuple[str, Position, str]] = []
        output_index = 0
        for output_item, recipe in sizing["recipes"].items():
            per_machine_rate = (
                sizing["outputs"][output_item]
                / sizing["machine_counts"][output_item]
            )
            for index in range(sizing["machine_counts"][output_item]):
                position = anchor.offset(16 + output_index * 8, 0)
                output_index += 1
                block_id = f"water-{output_item}-{index + 1:02d}"
                machine_action = add_build(
                    sizing["machine"].name,
                    position,
                    Direction.EAST,
                    f"recipe:{recipe.name}",
                    block_id,
                    recipe=recipe.name,
                )
                reserve_machine(position)
                machine_positions.append((output_item, position, machine_action))
                output_inserter = add_build(
                    inserter_name,
                    position.offset(0, 2),
                    Direction.NORTH,
                    f"output:{output_item}",
                    block_id,
                    depends_on=(machine_action,),
                )
                chest_position = position.offset(0, 3)
                chest_action = add_build(
                    chest_name,
                    chest_position,
                    Direction.NORTH,
                    f"buffer:{output_item}",
                    block_id,
                    depends_on=(output_inserter,),
                )
                endpoint_id = (
                    f"fc-mission-input-{self.mission.spec.id}-"
                    f"{self.stage.id}-{output_item}-{index + 1:02d}"
                )
                register_id = f"register-{output_item}-{index + 1:02d}"
                actions.append(
                    PlanAction(
                        register_id,
                        "register_input",
                        f"Register {output_item} production output.",
                        {
                            "endpoint_id": endpoint_id,
                            "entity": chest_name,
                            "item": output_item,
                            "rate_per_minute": per_machine_rate,
                            "position": chest_position.to_dict(),
                            "owner_player": self.mission.spec.owner_player,
                            "block_id": block_id,
                        },
                        depends_on=(chest_action,),
                        idempotency_key=(
                            f"{self.mission.spec.id}:{self.stage.id}:"
                            f"{register_id}"
                        ),
                    )
                )
                output_contracts.append(
                    {
                        "endpoint_id": endpoint_id,
                        "item": output_item,
                        "rate_per_minute": per_machine_rate,
                        "position": chest_position.to_dict(),
                    }
                )

        solid_targets: dict[str, list[Position]] = {
            item: [] for item in sizing["item_inputs"]
        }
        for item_index, item in enumerate(sorted(sizing["item_inputs"])):
            centers = [
                position
                for _, position, _ in machine_positions
            ]
            belt_y = math.floor(centers[0].y) - (3 + item_index)
            minimum_x = min(math.floor(value.x) for value in centers) - 12
            maximum_x = max(math.floor(value.x) for value in centers) + 3
            local_actions: dict[int, str] = {}
            for x in range(minimum_x, maximum_x + 1):
                belt_position = Position(x + 0.5, belt_y + 0.5)
                local_actions[x] = add_build(
                    "transport-belt",
                    belt_position,
                    Direction.EAST,
                    f"input:{item}",
                    f"water-input-{item}",
                )
                solid_targets[item].append(belt_position)
            for output_item, position, machine_action in machine_positions:
                recipe = sizing["recipes"][output_item]
                if not any(
                    ingredient.type == "item" and ingredient.name == item
                    for ingredient in recipe.ingredients
                ):
                    continue
                x = math.floor(position.x) + (-1 if item_index == 0 else 1)
                add_build(
                    (
                        inserter_name
                        if item_index == 0
                        else "long-handed-inserter"
                    ),
                    Position(x + 0.5, math.floor(position.y) - 1.5),
                    Direction.NORTH,
                    f"feed:{item}",
                    f"water-input-{item}",
                    depends_on=(machine_action, local_actions[x]),
                )

        machine_water_ports: dict[
            str,
            tuple[Position, tuple[Position, ...]],
        ] = {}
        for output_item, position, machine_action in machine_positions:
            recipe = sizing["recipes"][output_item]
            port, _ = self._recipe_fluid_connection(
                sizing["machine"],
                recipe,
                "water",
                position,
                production_type="input",
                prefer="east",
                direction=Direction.EAST,
            )
            machine_water_ports[machine_action] = (
                port,
                tuple(
                    port.offset(distance, 0)
                    for distance in range(1, 15)
                    if _position_tile(port.offset(distance, 0))
                    not in belt_tiles
                ),
            )
        used_inputs = self._route_registered_items(
            sizing["item_inputs"],
            allocations,
            solid_targets,
            blocked_world
            | endpoint_tiles
            | {
                _position_tile(position)
                for port, clearance in machine_water_ports.values()
                for position in (port, *clearance)
            },
            occupied,
            belt_tiles,
            add_build,
            inserter_name,
        )

        offshore_spec = min(
            context.get("offshore_pump_placements", []),
            key=lambda value: (
                _distance_squared(
                    Position.from_dict(value.get("position")),
                    anchor,
                ),
                float(value.get("position", {}).get("y", 0)),
                float(value.get("position", {}).get("x", 0)),
                int(value.get("direction", 0)),
            ),
        )
        offshore_position = Position.from_dict(offshore_spec.get("position"))
        offshore_direction = int(offshore_spec.get("direction", Direction.NORTH))
        offshore_action = add_build(
            "offshore-pump",
            offshore_position,
            offshore_direction,
            "water-source",
            "water-source",
        )
        offshore_entity = self.catalog.entities.get("offshore-pump")
        if offshore_entity is None:
            raise MissionStrategyRequired(
                "the live catalog has no offshore-pump metadata"
            )
        water_source, _ = self._entity_fluid_connection(
            offshore_entity,
            offshore_position,
            offshore_direction,
            "output",
            "nearest",
        )
        fluid_requests: list[FluidRouteRequest] = []
        for index, (output_item, position, machine_action) in enumerate(
            machine_positions,
            start=1,
        ):
            port, _ = machine_water_ports[machine_action]
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"water-{output_item}-{index:02d}",
                    fluid="water",
                    source=water_source,
                    target=port,
                    source_dependency=offshore_action,
                    target_dependency=machine_action,
                    block_id=f"water-{output_item}-{index:02d}",
                )
            )
        try:
            pipe_actions, route_action_ids = compile_fluid_pipe_routes(
                fluid_requests,
                blocked_tiles=blocked_world | occupied | belt_tiles,
                underground_crossing_tiles=belt_tiles,
                owner_player=self.mission.spec.owner_player,
                idempotency_prefix=f"{self.mission.spec.id}:{self.stage.id}",
                action_id_prefix="water-pipe",
                fluid_priority=("water",),
            )
        except ValueError as exc:
            raise MissionStrategyRequired(str(exc)) from exc
        for action in pipe_actions:
            position = Position.from_dict(action.payload.get("position"))
            tile = _position_tile(position)
            if tile in entity_at:
                existing_entity, existing_action = entity_at[tile]
                raise MissionStrategyRequired(
                    f"water pipe {action.id} "
                    f"({action.payload.get('entity')}) collides with "
                    f"{existing_entity} {existing_action} at "
                    f"{tile[0]},{tile[1]}; ports="
                    + ",".join(
                        f"{request.id}:{_position_tile(request.source)}"
                        f"->{_position_tile(request.target)}"
                        for request in fluid_requests
                    )
                )
            actions.append(action)
            entity = str(action.payload.get("entity", "pipe"))
            required[
                self.catalog.entities.get(entity).item
                if self.catalog.entities.get(entity) is not None
                else entity
            ] += 1
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": int(
                        action.payload.get("direction", Direction.NORTH)
                    ),
                    "role": "water-route",
                    "block_id": str(action.payload.get("block_id", "")),
                }
            )
            entity_at[tile] = (entity, action.id)
            occupied.add(tile)

        power_targets = [
            *((position, 1.0) for _, position, _ in machine_positions),
            (offshore_position, 0.5),
            *(
                (Position.from_dict(action.payload["position"]), 0.0)
                for action in actions
                if action.type == "build"
                and str(action.payload.get("entity", "")).endswith("inserter")
            ),
        ]
        power_anchor = min(
            (
                Position.from_dict(value.get("position"))
                for value in context.get("power_poles", [])
            ),
            key=lambda value: (
                min(
                    _distance_squared(value, target)
                    for target, _ in power_targets
                ),
                value.y,
                value.x,
            ),
        )
        self._add_power_network(
            power_targets,
            power_anchor,
            pole_name,
            blocked_world | water_tiles,
            occupied,
            belt_tiles,
            add_build,
        )

        targets = tuple(
            VerificationTarget(item, rate, rate * 0.9, "final")
            for item, rate in sorted(sizing["outputs"].items())
        )
        verification = VerificationSpec(
            targets[0].item,
            targets[0].target_rate_per_minute,
            targets[0].minimum_rate_per_minute,
            targets=targets,
            domain="water-fed-assembly-outputs",
            contracts={
                "endpoints": output_contracts,
                "fluid_routes": [
                    {
                        "id": request.id,
                        "fluid": request.fluid,
                        "action_ids": list(
                            route_action_ids.get(request.id, ())
                        ),
                    }
                    for request in fluid_requests
                ],
            },
        )
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        quote = {
            "materials": dict(required),
            "power_kw": sizing["estimated_power_kw"],
            "area_tiles": _area_for_previews(previews),
        }
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Water-routed assembling cells with leased solid inputs and "
                "registered measured output buffers."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every assembler uses an enabled live recipe.",
                "The approved water network reaches every machine fluid port.",
                "Solid inputs are leased from registered endpoint contracts.",
                "Measured outputs reach at least 90 percent of their quote.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            expected_metrics={
                **sizing["outputs"],
                "water": sizing["water_rate"],
                "estimated_power_kw": sizing["estimated_power_kw"],
            },
            planner_version=self.id,
            input_endpoints=tuple(used_inputs),
            input_allocations=allocations,
            work_packages=tuple(
                _make_work_packages(
                    actions,
                    self.catalog,
                    power_anchor,
                    package_count=2,
                )
            ),
            verification=verification,
            revision_schema=3,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan


class AdvancedOilComponentsCapabilityPlanner(WaterFedAssemblyCapabilityPlanner):
    id = "nauvis-advanced-oil-components-v1"
    _recipe_names = (
        "advanced-oil-processing",
        "lubricant",
        "solid-fuel-from-light-oil",
        "solid-fuel-from-petroleum-gas",
        "electric-engine-unit",
    )

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        reasons: list[str] = []
        if domain != "advanced-oil-components":
            reasons.append(
                f"domain {domain or 'unspecified'} is not advanced oil components"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the advanced-oil compiler supports Nauvis only")
        for recipe_name in self._recipe_names:
            recipe = self.catalog.recipes.get(recipe_name)
            if (
                recipe is None
                or not recipe.enabled
                or recipe_name not in capabilities.recipes
            ):
                reasons.append(f"recipe {recipe_name} is not currently unlocked")
        engine_recipe = self.catalog.recipes.get("electric-engine-unit")
        assembler = None
        if engine_recipe is not None:
            try:
                assembler = self.catalog.machine_for_category(
                    engine_recipe.category,
                    "nauvis",
                )
            except ValueError as exc:
                reasons.append(str(exc))
        for entity in (
            "pumpjack",
            "oil-refinery",
            "chemical-plant",
            "offshore-pump",
            "pipe",
            "pipe-to-ground",
            "transport-belt",
            assembler.name if assembler is not None else "",
        ):
            if entity and entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if "long-handed-inserter" not in capabilities.entities:
            reasons.append(
                "advanced-oil electric engines require long-handed inserters"
            )
        if not any(
            name in capabilities.entities for name in ("fast-inserter", "inserter")
        ):
            reasons.append("no currently placeable inserter is available")
        if not MiningCapabilityPlanner._chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not MiningCapabilityPlanner._pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        context = self.snapshot.site_context or {}
        if not context.get("power_poles"):
            reasons.append("advanced oil has no existing power anchor")
        if not context.get("offshore_pump_placements"):
            reasons.append("bounded survey has no offshore-pump placement")
        crude_samples = context.get("resource_samples_by_name", {}).get(
            "crude-oil",
            [],
        )
        if len(crude_samples) < 2:
            reasons.append("advanced oil requires two surveyed crude-oil wells")
        requirements = {
            "engine-unit": 20.0,
            "electronic-circuit": 40.0,
        }
        try:
            ProceduralPlanner._allocate_inputs(self._endpoints(), requirements)
        except MissingInputError as exc:
            reasons.append(str(exc))
        return not reasons, tuple(dict.fromkeys(reasons))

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
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=_preview_area(plan),
            throughput_headroom=1.25,
            risk=plan.risk,
            score=875 - len(plan.actions) / 1000,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        recipes = {
            name: self.catalog.recipes[name] for name in self._recipe_names
        }
        refinery_machine = self._machine("oil-refinery")
        chemical_machine = self._machine("chemical-plant")
        engine_recipe = recipes["electric-engine-unit"]
        engine_machine = self.catalog.machine_for_category(
            engine_recipe.category,
            "nauvis",
        )
        engine_product = next(
            product
            for product in engine_recipe.products
            if product.name == "electric-engine-unit"
            and product.type == "item"
            and product.probability == 1
        )
        balanced_engine_rate = 20.0
        engine_capacity = (
            engine_product.amount
            * engine_machine.crafting_speed
            * 60
            / engine_recipe.energy
        )
        engine_count = max(
            1,
            math.ceil(balanced_engine_rate / engine_capacity),
        )
        item_requirements = {
            ingredient.name: (
                balanced_engine_rate
                * ingredient.amount
                / engine_product.amount
            )
            for ingredient in engine_recipe.ingredients
            if ingredient.type == "item"
        }
        allocations = ProceduralPlanner._allocate_inputs(
            self._endpoints(),
            item_requirements,
        )
        context = self.snapshot.site_context or {}
        chest_name = MiningCapabilityPlanner._chest_name(capabilities)
        pole_name = MiningCapabilityPlanner._pole_name(capabilities)
        inserter_name = (
            "fast-inserter"
            if "fast-inserter" in capabilities.entities
            else "inserter"
        )
        if not chest_name or not pole_name:
            raise MissionStrategyRequired(
                "advanced oil requires a currently placeable chest and pole"
            )

        blocked_world: set[tuple[int, int]] = set()
        wide_types = {
            "assembling-machine",
            "boiler",
            "electric-energy-interface",
            "furnace",
            "generator",
            "lab",
            "mining-drill",
            "oil-refinery",
            "rocket-silo",
        }
        for value in context.get("blockers", []):
            tile_x, tile_y = _position_tile(
                Position.from_dict(value.get("position"))
            )
            radius = 2 if str(value.get("type", "")) in wide_types else 0
            blocked_world.update(
                (x, y)
                for x in range(tile_x - radius, tile_x + radius + 1)
                for y in range(tile_y - radius, tile_y + radius + 1)
            )
        blocked_world.update(
            _position_tile(Position.from_dict(value.get("position")))
            for value in context.get("power_poles", [])
        )
        endpoint_tiles = {
            _position_tile(endpoint.position) for endpoint in self._endpoints()
        }
        crude_points = [
            Position.from_dict(value.get("position"))
            for value in context.get("resource_samples_by_name", {}).get(
                "crude-oil",
                [],
            )
        ]
        resource_tiles = {_position_tile(position) for position in crude_points}
        water_tiles = _site_water_tiles(context)
        leased = [
            endpoint
            for endpoint in self._endpoints()
            if any(
                allocation.endpoint_id == endpoint.id
                and allocation.allocated_rate_per_minute > 0
                for allocation in allocations
            )
        ]
        preferred_points = [
            *crude_points,
            *(endpoint.position for endpoint in leased),
            *(
                Position.from_dict(value.get("position"))
                for value in context.get("offshore_pump_placements", [])
            ),
        ]
        preferred = Position(
            sum(value.x for value in preferred_points) / len(preferred_points),
            sum(value.y for value in preferred_points) / len(preferred_points),
        )
        anchor = self._component_anchor(
            blocked_world | endpoint_tiles | resource_tiles | water_tiles,
            width=max(112, engine_count * 8 + 72),
            height=104,
            preferred=preferred,
        )
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        output_contracts: list[dict[str, Any]] = []

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            recipe: str = "",
            depends_on: tuple[str, ...] = (),
        ) -> str:
            normalized = Position(
                math.floor(position.x) + 0.5,
                math.floor(position.y) + 0.5,
            )
            tile = _position_tile(normalized)
            existing = entity_at.get(tile)
            if existing is not None:
                if existing[0] != entity:
                    raise MissionStrategyRequired(
                        f"advanced-oil collision at {tile[0]},{tile[1]}"
                    )
                return existing[1]
            if tile in blocked_world or tile in occupied:
                raise MissionStrategyRequired(
                    f"existing structure blocks advanced oil at "
                    f"{tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            entity_spec = self.catalog.entities.get(entity)
            item = entity_spec.item if entity_spec is not None else entity
            payload: dict[str, Any] = {
                "entity": entity,
                "item": item,
                "position": normalized.to_dict(),
                "direction": int(direction),
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
                "role": role,
            }
            if recipe:
                payload["recipe"] = recipe
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    depends_on=depends_on,
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": normalized.to_dict(),
                    "direction": int(direction),
                    "role": role,
                    "block_id": block_id,
                }
            )
            required[item] += 1
            entity_at[tile] = (entity, action_id)
            if entity == "transport-belt":
                belt_tiles.add(tile)
            else:
                occupied.add(tile)
            return action_id

        def reserve_footprint(position: Position, radius: int) -> None:
            tile_x, tile_y = _position_tile(position)
            occupied.update(
                (x, y)
                for x in range(tile_x - radius, tile_x + radius + 1)
                for y in range(tile_y - radius, tile_y + radius + 1)
            )

        refinery_position = anchor.offset(8, -18)
        crude_center = Position(
            sum(value.x for value in crude_points) / len(crude_points),
            sum(value.y for value in crude_points) / len(crude_points),
        )
        refinery_direction = self._refinery_direction(
            refinery_machine,
            recipes["advanced-oil-processing"],
            Position(
                crude_center.x - refinery_position.x,
                crude_center.y - refinery_position.y,
            ),
        )
        refinery_action = add_build(
            "oil-refinery",
            refinery_position,
            refinery_direction,
            "advanced-oil-processing",
            "advanced-refinery",
            recipe="advanced-oil-processing",
        )
        reserve_footprint(refinery_position, 2)

        refinery_ports: dict[str, tuple[Position, int]] = {}
        for fluid, production_type, preference in (
            ("crude-oil", "input", "west"),
            ("water", "input", "west"),
            ("heavy-oil", "output", "east"),
            ("light-oil", "output", "east"),
            ("petroleum-gas", "output", "east"),
        ):
            refinery_ports[fluid] = self._recipe_fluid_connection(
                refinery_machine,
                recipes["advanced-oil-processing"],
                fluid,
                refinery_position,
                production_type=production_type,
                prefer=preference,
                direction=refinery_direction,
            )

        process_specs = (
            (
                "lubricant",
                recipes["lubricant"],
                anchor.offset(32, -30),
                "heavy-oil",
            ),
            (
                "solid-fuel-light",
                recipes["solid-fuel-from-light-oil"],
                anchor.offset(32, -8),
                "light-oil",
            ),
            (
                "solid-fuel-gas",
                recipes["solid-fuel-from-petroleum-gas"],
                anchor.offset(32, 14),
                "petroleum-gas",
            ),
        )
        process_actions: dict[str, str] = {}
        process_ports: dict[tuple[str, str], tuple[Position, int]] = {}
        solid_output_actions: list[tuple[str, Position, str]] = []
        for block_id, recipe, position, input_fluid in process_specs:
            machine_action = add_build(
                "chemical-plant",
                position,
                Direction.NORTH,
                f"recipe:{recipe.name}",
                block_id,
                recipe=recipe.name,
            )
            reserve_footprint(position, 1)
            process_actions[block_id] = machine_action
            process_ports[(block_id, input_fluid)] = (
                self._recipe_fluid_connection(
                    chemical_machine,
                    recipe,
                    input_fluid,
                    position,
                    production_type="input",
                    prefer="west",
                )
            )
            for product in recipe.products:
                if product.type != "fluid":
                    continue
                process_ports[(block_id, product.name)] = (
                    self._recipe_fluid_connection(
                        chemical_machine,
                        recipe,
                        product.name,
                        position,
                        production_type="output",
                        prefer="east",
                    )
                )
            if any(
                product.name == "solid-fuel" and product.type == "item"
                for product in recipe.products
            ):
                output_inserter = add_build(
                    inserter_name,
                    position.offset(0, 2),
                    Direction.NORTH,
                    "output:solid-fuel",
                    block_id,
                    depends_on=(machine_action,),
                )
                chest_position = position.offset(0, 3)
                chest_action = add_build(
                    chest_name,
                    chest_position,
                    Direction.NORTH,
                    "buffer:solid-fuel",
                    block_id,
                    depends_on=(output_inserter,),
                )
                solid_output_actions.append(
                    (block_id, chest_position, chest_action)
                )

        engine_positions: list[tuple[Position, str]] = []
        for index in range(engine_count):
            position = anchor.offset(58 + index * 8, 28)
            block_id = f"electric-engine-{index + 1:02d}"
            machine_action = add_build(
                engine_machine.name,
                position,
                Direction.EAST,
                "recipe:electric-engine-unit",
                block_id,
                recipe="electric-engine-unit",
            )
            reserve_footprint(position, 1)
            engine_positions.append((position, machine_action))
            output_inserter = add_build(
                inserter_name,
                position.offset(0, 2),
                Direction.NORTH,
                "output:electric-engine-unit",
                block_id,
                depends_on=(machine_action,),
            )
            chest_position = position.offset(0, 3)
            chest_action = add_build(
                chest_name,
                chest_position,
                Direction.NORTH,
                "buffer:electric-engine-unit",
                block_id,
                depends_on=(output_inserter,),
            )
            endpoint_id = (
                f"fc-mission-input-{self.mission.spec.id}-{self.stage.id}-"
                f"electric-engine-unit-{index + 1:02d}"
            )
            register_id = f"register-electric-engine-unit-{index + 1:02d}"
            declared_rate = 12.0 / engine_count
            actions.append(
                PlanAction(
                    register_id,
                    "register_input",
                    "Register electric-engine-unit production output.",
                    {
                        "endpoint_id": endpoint_id,
                        "entity": chest_name,
                        "item": "electric-engine-unit",
                        "rate_per_minute": declared_rate,
                        "position": chest_position.to_dict(),
                        "owner_player": self.mission.spec.owner_player,
                        "block_id": block_id,
                    },
                    depends_on=(chest_action,),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{register_id}"
                    ),
                )
            )
            output_contracts.append(
                {
                    "endpoint_id": endpoint_id,
                    "item": "electric-engine-unit",
                    "rate_per_minute": declared_rate,
                    "position": chest_position.to_dict(),
                }
            )

        for index, (block_id, position, chest_action) in enumerate(
            solid_output_actions,
            start=1,
        ):
            endpoint_id = (
                f"fc-mission-input-{self.mission.spec.id}-{self.stage.id}-"
                f"solid-fuel-{index:02d}"
            )
            register_id = f"register-solid-fuel-{index:02d}"
            declared_rate = 60.0 / len(solid_output_actions)
            actions.append(
                PlanAction(
                    register_id,
                    "register_input",
                    "Register solid-fuel production output.",
                    {
                        "endpoint_id": endpoint_id,
                        "entity": chest_name,
                        "item": "solid-fuel",
                        "rate_per_minute": declared_rate,
                        "position": position.to_dict(),
                        "owner_player": self.mission.spec.owner_player,
                        "block_id": block_id,
                    },
                    depends_on=(chest_action,),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{register_id}"
                    ),
                )
            )
            output_contracts.append(
                {
                    "endpoint_id": endpoint_id,
                    "item": "solid-fuel",
                    "rate_per_minute": declared_rate,
                    "position": position.to_dict(),
                }
            )

        ordered_items = sorted(
            item_requirements,
            key=lambda item: (-item_requirements[item], item),
        )
        solid_targets: dict[str, list[Position]] = {}
        first_x = min(math.floor(position.x) for position, _ in engine_positions)
        last_x = max(math.floor(position.x) for position, _ in engine_positions)
        for item_index, item in enumerate(ordered_items):
            belt_y = math.floor(engine_positions[0][0].y) - (3 + item_index)
            local_actions: dict[int, str] = {}
            solid_targets[item] = []
            for x in range(first_x - 12, last_x + 4):
                belt_position = Position(x + 0.5, belt_y + 0.5)
                local_actions[x] = add_build(
                    "transport-belt",
                    belt_position,
                    Direction.EAST,
                    f"input:{item}",
                    f"electric-engine-input-{item}",
                )
                solid_targets[item].append(belt_position)
            for position, machine_action in engine_positions:
                offset = -1 if item_index == 0 else 1
                x = math.floor(position.x) + offset
                add_build(
                    (
                        inserter_name
                        if item_index == 0
                        else "long-handed-inserter"
                    ),
                    Position(x + 0.5, math.floor(position.y) - 1.5),
                    Direction.NORTH,
                    f"feed:{item}",
                    f"electric-engine-input-{item}",
                    depends_on=(machine_action, local_actions[x]),
                )

        pumpjack_positions = self._select_crude_wells(
            crude_points,
            2,
            blocked_world | occupied | belt_tiles,
            reference=refinery_position,
        )
        pumpjack_spec = self.catalog.entities["pumpjack"]
        pumpjack_actions: list[str] = []
        pumpjack_ports: list[tuple[Position, int]] = []
        for index, position in enumerate(pumpjack_positions, start=1):
            action_id = add_build(
                "pumpjack",
                position,
                Direction.NORTH,
                "extract:crude-oil",
                f"advanced-crude-{index:02d}",
            )
            reserve_footprint(position, 1)
            pumpjack_actions.append(action_id)
            pumpjack_ports.append(
                self._entity_fluid_connection(
                    pumpjack_spec,
                    position,
                    Direction.NORTH,
                    "output",
                    "nearest",
                )
            )

        offshore_spec = self.catalog.entities["offshore-pump"]
        water_target = refinery_ports["water"][0]

        def offshore_score(value: dict[str, Any]) -> tuple[Any, ...]:
            position = Position.from_dict(value.get("position"))
            direction = int(value.get("direction", Direction.NORTH))
            port, _ = self._entity_fluid_connection(
                offshore_spec,
                position,
                direction,
                "output",
                "nearest",
            )
            return (
                _distance_squared(port, water_target),
                position.y,
                position.x,
                direction,
            )

        offshore_placement = min(
            context.get("offshore_pump_placements", []),
            key=offshore_score,
        )
        offshore_position = Position.from_dict(
            offshore_placement.get("position")
        )
        offshore_direction = int(
            offshore_placement.get("direction", Direction.NORTH)
        )
        offshore_action = add_build(
            "offshore-pump",
            offshore_position,
            offshore_direction,
            "extract:water",
            "advanced-water",
        )
        water_source = self._entity_fluid_connection(
            offshore_spec,
            offshore_position,
            offshore_direction,
            "output",
            "nearest",
        )

        fluid_requests: list[FluidRouteRequest] = []
        crude_target, crude_target_direction = refinery_ports["crude-oil"]
        for index, ((port, port_direction), action_id) in enumerate(
            zip(pumpjack_ports, pumpjack_actions),
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"advanced-crude-{index:02d}",
                    fluid="crude-oil",
                    source=port,
                    target=crude_target,
                    source_dependency=action_id,
                    target_dependency=refinery_action,
                    block_id=f"advanced-crude-{index:02d}",
                    source_clearance=self._port_clearance(
                        port,
                        port_direction,
                    ),
                    target_clearance=self._port_clearance(
                        crude_target,
                        crude_target_direction,
                    ),
                )
            )
        fluid_requests.append(
            FluidRouteRequest(
                id="advanced-water-refinery",
                fluid="water",
                source=water_source[0],
                target=water_target,
                source_dependency=offshore_action,
                target_dependency=refinery_action,
                block_id="advanced-water",
                source_clearance=self._port_clearance(
                    water_source[0],
                    water_source[1],
                ),
                target_clearance=self._port_clearance(
                    water_target,
                    refinery_ports["water"][1],
                ),
            )
        )
        for fluid, block_id in (
            ("heavy-oil", "lubricant"),
            ("light-oil", "solid-fuel-light"),
            ("petroleum-gas", "solid-fuel-gas"),
        ):
            source, source_direction = refinery_ports[fluid]
            target, target_direction = process_ports[(block_id, fluid)]
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"advanced-{fluid}",
                    fluid=fluid,
                    source=source,
                    target=target,
                    source_dependency=refinery_action,
                    target_dependency=process_actions[block_id],
                    block_id=f"advanced-{fluid}",
                    source_clearance=self._port_clearance(
                        source,
                        source_direction,
                    ),
                    target_clearance=fanout_clearance(
                        target,
                        target_direction,
                        3,
                    ),
                )
            )
        lubricant_source, lubricant_direction = process_ports[
            ("lubricant", "lubricant")
        ]
        engine_fluid_ports: list[tuple[Position, int]] = []
        for index, (position, machine_action) in enumerate(
            engine_positions,
            start=1,
        ):
            target, target_direction = self._recipe_fluid_connection(
                engine_machine,
                engine_recipe,
                "lubricant",
                position,
                production_type="input",
                prefer="east",
                direction=Direction.EAST,
            )
            engine_fluid_ports.append((target, target_direction))
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"lubricant-engine-{index:02d}",
                    fluid="lubricant",
                    source=lubricant_source,
                    target=target,
                    source_dependency=process_actions["lubricant"],
                    target_dependency=machine_action,
                    block_id="lubricant-engine-trunk",
                    source_clearance=self._port_clearance(
                        lubricant_source,
                        lubricant_direction,
                    ),
                    target_clearance=fanout_clearance(
                        target,
                        target_direction,
                        -3,
                    ),
                )
            )

        fluid_reserved = {
            _position_tile(position)
            for request in fluid_requests
            for position in (
                request.source,
                request.target,
                *request.source_clearance,
                *request.target_clearance,
            )
        }
        used_inputs = self._route_registered_items(
            item_requirements,
            allocations,
            solid_targets,
            blocked_world | endpoint_tiles | water_tiles | fluid_reserved,
            occupied,
            belt_tiles,
            add_build,
            inserter_name,
        )

        water_escape = {
            (
                _position_tile(water_source[0])[0] + offset_x,
                _position_tile(water_source[0])[1] + offset_y,
            )
            for offset_x, offset_y in (
                (0, 0),
                (1, 0),
                (-1, 0),
                (0, 1),
                (0, -1),
            )
        }
        priorities = (
            (
                "crude-oil",
                "water",
                "heavy-oil",
                "light-oil",
                "petroleum-gas",
                "lubricant",
            ),
            (
                "heavy-oil",
                "light-oil",
                "petroleum-gas",
                "lubricant",
                "crude-oil",
                "water",
            ),
            (
                "lubricant",
                "petroleum-gas",
                "light-oil",
                "heavy-oil",
                "water",
                "crude-oil",
            ),
        )
        pipe_candidates: list[
            tuple[int, tuple[str, ...], list[PlanAction], dict[str, tuple[str, ...]]]
        ] = []
        pipe_errors: list[str] = []
        for priority in priorities:
            try:
                pipe_actions, route_action_ids = compile_fluid_pipe_routes(
                    fluid_requests,
                    blocked_tiles=(
                        blocked_world
                        | occupied
                        | belt_tiles
                        | (water_tiles - water_escape)
                    ),
                    underground_crossing_tiles=belt_tiles,
                    owner_player=self.mission.spec.owner_player,
                    idempotency_prefix=(
                        f"{self.mission.spec.id}:{self.stage.id}"
                    ),
                    action_id_prefix="advanced-pipe",
                    fluid_priority=priority,
                )
                pipe_candidates.append(
                    (
                        len(pipe_actions),
                        priority,
                        pipe_actions,
                        route_action_ids,
                    )
                )
            except ValueError as exc:
                pipe_errors.append(f"{','.join(priority)}: {exc}")
        if not pipe_candidates:
            raise MissionStrategyRequired(
                "advanced-oil fluid routing failed: "
                + " | ".join(pipe_errors)
            )
        _, _, pipe_actions, route_action_ids = min(
            pipe_candidates,
            key=lambda value: (value[0], value[1]),
        )
        for action in pipe_actions:
            actions.append(action)
            position = Position.from_dict(action.payload["position"])
            entity_name = str(action.payload["entity"])
            occupied.add(_position_tile(position))
            entity_spec = self.catalog.entities.get(entity_name)
            required[
                entity_spec.item if entity_spec is not None else entity_name
            ] += 1
            previews.append(
                {
                    "name": entity_name,
                    "position": position.to_dict(),
                    "direction": int(action.payload["direction"]),
                    "role": f"fluid:{action.payload['fluid']}",
                    "block_id": str(action.payload.get("block_id", "")),
                }
            )

        power_targets = [
            (refinery_position, 2.0),
            *(
                (position, 1.0)
                for _, _, position, _ in process_specs
            ),
            *((position, 1.0) for position, _ in engine_positions),
            *((position, 1.0) for position in pumpjack_positions),
            (offshore_position, 0.5),
            *(
                (Position.from_dict(action.payload["position"]), 0.0)
                for action in actions
                if action.type == "build"
                and str(action.payload.get("entity", "")).endswith("inserter")
            ),
        ]
        power_anchor = min(
            (
                Position.from_dict(value.get("position"))
                for value in context.get("power_poles", [])
            ),
            key=lambda value: (
                min(
                    _distance_squared(value, target)
                    for target, _ in power_targets
                ),
                value.y,
                value.x,
            ),
        )
        self._add_power_network(
            power_targets,
            power_anchor,
            pole_name,
            blocked_world | water_tiles,
            occupied,
            belt_tiles,
            add_build,
        )

        outputs = {
            str(item): float(rate)
            for item, rate in sorted(
                (
                    self.stage.verification.get("output_rates")
                    or {
                        "electric-engine-unit": 12.0,
                        "solid-fuel": 60.0,
                    }
                ).items()
            )
        }
        targets = tuple(
            VerificationTarget(item, rate, rate * 0.9, "final")
            for item, rate in outputs.items()
        )
        verification = VerificationSpec(
            targets[0].item,
            targets[0].target_rate_per_minute,
            targets[0].minimum_rate_per_minute,
            targets=targets,
            domain="advanced-oil-components-outputs",
            contracts={
                "endpoints": output_contracts,
                "fluid_routes": [
                    {
                        "id": request.id,
                        "fluid": request.fluid,
                        "action_ids": list(
                            route_action_ids.get(request.id, ())
                        ),
                    }
                    for request in sorted(
                        fluid_requests,
                        key=lambda value: value.id,
                    )
                ],
            },
        )
        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        power_kw = (
            refinery_machine.energy_usage_kw
            + len(process_specs) * chemical_machine.energy_usage_kw
            + engine_count * engine_machine.energy_usage_kw
            + 2 * 90
            + 30
        )
        quote = {
            "materials": dict(required),
            "power_kw": power_kw,
            "area_tiles": _area_for_previews(previews),
        }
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
                "Balanced advanced-oil processing with dedicated heavy, light, "
                "petroleum, lubricant, crude, and water networks."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every executable recipe is currently unlocked.",
                "Refinery outputs are consumed by dedicated approved processes.",
                "Electric engines and solid fuel reach their measured minimums.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            expected_metrics={
                **outputs,
                "crude-oil": 1200.0,
                "water": 600.0,
                "estimated_power_kw": power_kw,
            },
            planner_version=self.id,
            input_endpoints=tuple(used_inputs),
            input_allocations=allocations,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=3,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan


class RocketPropellantCapabilityPlanner(AdvancedOilComponentsCapabilityPlanner):
    id = "nauvis-rocket-propellant-v1"
    _propellant_recipes = (
        "advanced-oil-processing",
        "solid-fuel-from-heavy-oil",
        "solid-fuel-from-light-oil",
        "solid-fuel-from-petroleum-gas",
        "rocket-fuel",
    )

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        reasons: list[str] = []
        if domain != "rocket-propellant":
            reasons.append(
                f"domain {domain or 'unspecified'} is not rocket propellant"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the rocket-propellant compiler supports Nauvis only")
        for recipe_name in self._propellant_recipes:
            recipe = self.catalog.recipes.get(recipe_name)
            if (
                recipe is None
                or not recipe.enabled
                or recipe_name not in capabilities.recipes
            ):
                reasons.append(f"recipe {recipe_name} is not currently unlocked")
        rocket_recipe = self.catalog.recipes.get("rocket-fuel")
        assembler = None
        if rocket_recipe is not None:
            try:
                assembler = self.catalog.machine_for_category(
                    rocket_recipe.category,
                    "nauvis",
                )
            except ValueError as exc:
                reasons.append(str(exc))
        for entity in (
            "pumpjack",
            "oil-refinery",
            "chemical-plant",
            "offshore-pump",
            "pipe",
            "pipe-to-ground",
            "transport-belt",
            assembler.name if assembler is not None else "",
        ):
            if entity and entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if not any(
            name in capabilities.entities for name in ("fast-inserter", "inserter")
        ):
            reasons.append("no currently placeable inserter is available")
        if not MiningCapabilityPlanner._chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not MiningCapabilityPlanner._pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        context = self.snapshot.site_context or {}
        if not context.get("power_poles"):
            reasons.append("rocket propellant has no existing power anchor")
        if not context.get("offshore_pump_placements"):
            reasons.append("bounded survey has no offshore-pump placement")
        crude_samples = context.get("resource_samples_by_name", {}).get(
            "crude-oil",
            [],
        )
        if len(crude_samples) < 4:
            reasons.append("rocket propellant requires four surveyed crude-oil wells")
        return not reasons, tuple(dict.fromkeys(reasons))

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._propellant_plan(sketch, capabilities)
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=_preview_area(plan),
            throughput_headroom=1.2,
            risk=plan.risk,
            score=880 - len(plan.actions) / 1000,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._propellant_plan(sketch, capabilities)

    def _propellant_plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        recipes = {
            name: self.catalog.recipes[name]
            for name in self._propellant_recipes
        }
        refinery_machine = self._machine("oil-refinery")
        chemical_machine = self._machine("chemical-plant")
        rocket_recipe = recipes["rocket-fuel"]
        rocket_machine = self.catalog.machine_for_category(
            rocket_recipe.category,
            "nauvis",
        )
        rocket_product = next(
            product
            for product in rocket_recipe.products
            if product.name == "rocket-fuel"
            and product.type == "item"
            and product.probability == 1
        )
        target_rate = float(
            (
                self.stage.verification.get("output_rates")
                or {"rocket-fuel": 10.0}
            ).get("rocket-fuel", 10.0)
        )
        rocket_capacity = (
            rocket_product.amount
            * rocket_machine.crafting_speed
            * 60
            / rocket_recipe.energy
        )
        rocket_count = max(1, math.ceil(target_rate / rocket_capacity))
        context = self.snapshot.site_context or {}
        chest_name = MiningCapabilityPlanner._chest_name(capabilities)
        pole_name = MiningCapabilityPlanner._pole_name(capabilities)
        inserter_name = (
            "fast-inserter"
            if "fast-inserter" in capabilities.entities
            else "inserter"
        )
        if not chest_name or not pole_name:
            raise MissionStrategyRequired(
                "rocket propellant requires a currently placeable chest and pole"
            )

        blocked_world: set[tuple[int, int]] = set()
        wide_types = {
            "assembling-machine",
            "boiler",
            "electric-energy-interface",
            "furnace",
            "generator",
            "lab",
            "mining-drill",
            "oil-refinery",
            "rocket-silo",
        }
        for value in context.get("blockers", []):
            tile_x, tile_y = _position_tile(
                Position.from_dict(value.get("position"))
            )
            radius = 2 if str(value.get("type", "")) in wide_types else 0
            blocked_world.update(
                (x, y)
                for x in range(tile_x - radius, tile_x + radius + 1)
                for y in range(tile_y - radius, tile_y + radius + 1)
            )
        blocked_world.update(
            _position_tile(Position.from_dict(value.get("position")))
            for value in context.get("power_poles", [])
        )
        endpoint_tiles = {
            _position_tile(endpoint.position) for endpoint in self._endpoints()
        }
        crude_points = [
            Position.from_dict(value.get("position"))
            for value in context.get("resource_samples_by_name", {}).get(
                "crude-oil",
                [],
            )
        ]
        resource_tiles = {_position_tile(position) for position in crude_points}
        water_tiles = _site_water_tiles(context)
        preferred_points = [
            *crude_points,
            *(
                Position.from_dict(value.get("position"))
                for value in context.get("offshore_pump_placements", [])
            ),
        ]
        preferred = Position(
            sum(value.x for value in preferred_points) / len(preferred_points),
            sum(value.y for value in preferred_points) / len(preferred_points),
        )
        anchor = self._component_anchor(
            blocked_world | endpoint_tiles | resource_tiles | water_tiles,
            width=max(176, rocket_count * 8 + 136),
            height=176,
            preferred=preferred,
        )
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        output_contracts: list[dict[str, Any]] = []

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            recipe: str = "",
            depends_on: tuple[str, ...] = (),
        ) -> str:
            normalized = Position(
                math.floor(position.x) + 0.5,
                math.floor(position.y) + 0.5,
            )
            tile = _position_tile(normalized)
            existing = entity_at.get(tile)
            if existing is not None:
                if existing[0] != entity:
                    raise MissionStrategyRequired(
                        f"rocket-propellant collision at {tile[0]},{tile[1]}"
                    )
                return existing[1]
            if tile in blocked_world or tile in occupied:
                raise MissionStrategyRequired(
                    f"existing structure blocks rocket propellant at "
                    f"{tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            entity_spec = self.catalog.entities.get(entity)
            item = entity_spec.item if entity_spec is not None else entity
            payload: dict[str, Any] = {
                "entity": entity,
                "item": item,
                "position": normalized.to_dict(),
                "direction": int(direction),
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
                "role": role,
            }
            if recipe:
                payload["recipe"] = recipe
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    depends_on=depends_on,
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": normalized.to_dict(),
                    "direction": int(direction),
                    "role": role,
                    "block_id": block_id,
                }
            )
            required[item] += 1
            entity_at[tile] = (entity, action_id)
            if entity == "transport-belt":
                belt_tiles.add(tile)
            else:
                occupied.add(tile)
            return action_id

        def reserve_footprint(position: Position, radius: int) -> None:
            tile_x, tile_y = _position_tile(position)
            occupied.update(
                (x, y)
                for x in range(tile_x - radius, tile_x + radius + 1)
                for y in range(tile_y - radius, tile_y + radius + 1)
            )

        refinery_positions = [
            anchor.offset(8, -34),
            anchor.offset(8, 22),
        ]
        refinery_actions: list[str] = []
        refinery_ports: dict[str, list[tuple[Position, int]]] = {
            name: []
            for name in (
                "crude-oil",
                "water",
                "heavy-oil",
                "light-oil",
                "petroleum-gas",
            )
        }
        for index, position in enumerate(refinery_positions, start=1):
            action_id = add_build(
                "oil-refinery",
                position,
                Direction.EAST,
                "advanced-oil-processing",
                f"propellant-refinery-{index:02d}",
                recipe="advanced-oil-processing",
            )
            reserve_footprint(position, 2)
            refinery_actions.append(action_id)
            for fluid, production_type, preference in (
                ("crude-oil", "input", "west"),
                ("water", "input", "west"),
                ("heavy-oil", "output", "east"),
                ("light-oil", "output", "east"),
                ("petroleum-gas", "output", "east"),
            ):
                refinery_ports[fluid].append(
                    self._recipe_fluid_connection(
                        refinery_machine,
                        recipes["advanced-oil-processing"],
                        fluid,
                        position,
                        production_type=production_type,
                        prefer=preference,
                        direction=Direction.EAST,
                    )
                )

        process_specs = tuple(
            (
                f"propellant-{label}-solid-{refinery_index + 1:02d}",
                recipes[recipe_name],
                Position(
                    anchor.x + 72,
                    (
                        refinery_ports[fluid][refinery_index][0].y
                        + lateral_offset
                        - 1
                    ),
                ),
                fluid,
            )
            for refinery_index in range(len(refinery_positions))
            for label, recipe_name, fluid, lateral_offset in (
                (
                    "heavy",
                    "solid-fuel-from-heavy-oil",
                    "heavy-oil",
                    -4,
                ),
                (
                    "light",
                    "solid-fuel-from-light-oil",
                    "light-oil",
                    0,
                ),
                (
                    "gas",
                    "solid-fuel-from-petroleum-gas",
                    "petroleum-gas",
                    4,
                ),
            )
        )
        process_actions: dict[str, str] = {}
        process_ports: dict[str, tuple[Position, int]] = {}
        for block_id, recipe, position, fluid in process_specs:
            machine_action = add_build(
                "chemical-plant",
                position,
                Direction.WEST,
                f"recipe:{recipe.name}",
                block_id,
                recipe=recipe.name,
            )
            reserve_footprint(position, 1)
            process_actions[block_id] = machine_action
            process_ports[block_id] = self._recipe_fluid_connection(
                chemical_machine,
                recipe,
                fluid,
                position,
                production_type="input",
                prefer="west",
                direction=Direction.WEST,
            )

        rocket_positions: list[tuple[Position, str]] = []
        for index in range(rocket_count):
            position = anchor.offset(100 + index * 8, 72)
            block_id = f"rocket-fuel-{index + 1:02d}"
            machine_action = add_build(
                rocket_machine.name,
                position,
                Direction.WEST,
                "recipe:rocket-fuel",
                block_id,
                recipe="rocket-fuel",
            )
            reserve_footprint(position, 1)
            rocket_positions.append((position, machine_action))
            output_inserter = add_build(
                inserter_name,
                position.offset(0, 2),
                Direction.NORTH,
                "output:rocket-fuel",
                block_id,
                depends_on=(machine_action,),
            )
            chest_position = position.offset(0, 3)
            chest_action = add_build(
                chest_name,
                chest_position,
                Direction.NORTH,
                "buffer:rocket-fuel",
                block_id,
                depends_on=(output_inserter,),
            )
            endpoint_id = (
                f"fc-mission-input-{self.mission.spec.id}-{self.stage.id}-"
                f"rocket-fuel-{index + 1:02d}"
            )
            register_id = f"register-rocket-fuel-{index + 1:02d}"
            declared_rate = target_rate / rocket_count
            actions.append(
                PlanAction(
                    register_id,
                    "register_input",
                    "Register rocket-fuel production output.",
                    {
                        "endpoint_id": endpoint_id,
                        "entity": chest_name,
                        "item": "rocket-fuel",
                        "rate_per_minute": declared_rate,
                        "position": chest_position.to_dict(),
                        "owner_player": self.mission.spec.owner_player,
                        "block_id": block_id,
                    },
                    depends_on=(chest_action,),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{register_id}"
                    ),
                )
            )
            output_contracts.append(
                {
                    "endpoint_id": endpoint_id,
                    "item": "rocket-fuel",
                    "rate_per_minute": declared_rate,
                    "position": chest_position.to_dict(),
                }
            )

        vertical_x = max(
            math.floor(spec[2].x) + 3 for spec in process_specs
        )
        first_y = min(math.floor(spec[2].y) for spec in process_specs)
        belt_y = math.floor(rocket_positions[0][0].y) - 3
        last_x = max(math.floor(position.x) for position, _ in rocket_positions)
        belt_actions: dict[tuple[int, int], str] = {}
        for y in range(first_y, belt_y + 1):
            direction = Direction.EAST if y == belt_y else Direction.SOUTH
            belt_actions[(vertical_x, y)] = add_build(
                "transport-belt",
                Position(vertical_x + 0.5, y + 0.5),
                direction,
                "solid-fuel-trunk",
                "propellant-solid-trunk",
            )
        for x in range(vertical_x + 1, last_x + 6):
            belt_actions[(x, belt_y)] = add_build(
                "transport-belt",
                Position(x + 0.5, belt_y + 0.5),
                Direction.EAST,
                "solid-fuel-trunk",
                "propellant-solid-trunk",
            )
        for block_id, _, position, _ in process_specs:
            start_x = math.floor(position.x) + 3
            y = math.floor(position.y)
            for x in range(start_x, vertical_x):
                belt_actions[(x, y)] = add_build(
                    "transport-belt",
                    Position(x + 0.5, y + 0.5),
                    Direction.EAST,
                    "solid-fuel-merge",
                    block_id,
                )
            add_build(
                inserter_name,
                Position(start_x - 0.5, y + 0.5),
                Direction.WEST,
                "output:solid-fuel",
                block_id,
                depends_on=(
                    process_actions[block_id],
                    belt_actions[(start_x, y)],
                ),
            )
        for position, machine_action in rocket_positions:
            x = math.floor(position.x)
            add_build(
                inserter_name,
                Position(x + 0.5, belt_y + 1.5),
                Direction.NORTH,
                "feed:solid-fuel",
                "propellant-solid-trunk",
                depends_on=(machine_action, belt_actions[(x, belt_y)]),
            )
        sink_belt_x = last_x + 5
        sink_inserter = add_build(
            inserter_name,
            Position(sink_belt_x + 1.5, belt_y + 0.5),
            Direction.WEST,
            "buffer-overflow:solid-fuel",
            "propellant-solid-overflow",
            depends_on=(belt_actions[(sink_belt_x, belt_y)],),
        )
        add_build(
            chest_name,
            Position(sink_belt_x + 2.5, belt_y + 0.5),
            Direction.NORTH,
            "buffer-overflow:solid-fuel",
            "propellant-solid-overflow",
            depends_on=(sink_inserter,),
        )

        pumpjack_positions = self._select_crude_wells(
            crude_points,
            4,
            blocked_world | occupied | belt_tiles,
            reference=refinery_positions[0],
        )
        pumpjack_spec = self.catalog.entities["pumpjack"]
        pumpjack_actions: list[str] = []
        pumpjack_ports: list[tuple[Position, int]] = []
        for index, position in enumerate(pumpjack_positions, start=1):
            action_id = add_build(
                "pumpjack",
                position,
                Direction.NORTH,
                "extract:crude-oil",
                f"propellant-crude-{index:02d}",
            )
            reserve_footprint(position, 1)
            pumpjack_actions.append(action_id)
            pumpjack_ports.append(
                self._entity_fluid_connection(
                    pumpjack_spec,
                    position,
                    Direction.NORTH,
                    "output",
                    "nearest",
                )
            )

        offshore_spec = self.catalog.entities["offshore-pump"]
        water_targets = [port for port, _ in refinery_ports["water"]]

        def offshore_score(value: dict[str, Any]) -> tuple[Any, ...]:
            position = Position.from_dict(value.get("position"))
            direction = int(value.get("direction", Direction.NORTH))
            port, _ = self._entity_fluid_connection(
                offshore_spec,
                position,
                direction,
                "output",
                "nearest",
            )
            return (
                min(_distance_squared(port, target) for target in water_targets),
                position.y,
                position.x,
                direction,
            )

        offshore_placement = min(
            context.get("offshore_pump_placements", []),
            key=offshore_score,
        )
        offshore_position = Position.from_dict(
            offshore_placement.get("position")
        )
        offshore_direction = int(
            offshore_placement.get("direction", Direction.NORTH)
        )
        offshore_action = add_build(
            "offshore-pump",
            offshore_position,
            offshore_direction,
            "extract:water",
            "propellant-water",
        )
        water_source = self._entity_fluid_connection(
            offshore_spec,
            offshore_position,
            offshore_direction,
            "output",
            "nearest",
        )

        def fanout_clearance(
            port: Position,
            direction: int,
            lateral_offset: int,
            forward_distance: int = 2,
        ) -> tuple[Position, ...]:
            offset_x, offset_y = {
                Direction.NORTH: (0, -1),
                Direction.EAST: (1, 0),
                Direction.SOUTH: (0, 1),
                Direction.WEST: (-1, 0),
            }[int(direction)]
            lateral_x, lateral_y = (
                (0, 1 if lateral_offset > 0 else -1)
                if offset_x
                else (1 if lateral_offset > 0 else -1, 0)
            )
            positions = [
                port.offset(
                    offset_x * distance,
                    offset_y * distance,
                )
                for distance in range(1, forward_distance + 1)
            ]
            for distance in range(1, abs(lateral_offset) + 1):
                positions.append(
                    port.offset(
                        offset_x * forward_distance
                        + lateral_x * distance,
                        offset_y * forward_distance
                        + lateral_y * distance,
                    )
                )
            return tuple(positions)

        fluid_requests: list[FluidRouteRequest] = []
        for index, ((source, source_direction), action_id) in enumerate(
            zip(pumpjack_ports, pumpjack_actions),
            start=1,
        ):
            refinery_index = (index - 1) % len(refinery_positions)
            target, target_direction = refinery_ports["crude-oil"][
                refinery_index
            ]
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"propellant-crude-{index:02d}",
                    fluid="crude-oil",
                    source=source,
                    target=target,
                    source_dependency=action_id,
                    target_dependency=refinery_actions[refinery_index],
                    block_id=f"propellant-crude-{index:02d}",
                    source_clearance=self._port_clearance(
                        source,
                        source_direction,
                    ),
                    target_clearance=fanout_clearance(
                        target,
                        target_direction,
                        3,
                    ),
                )
            )
        for index, ((target, target_direction), target_action) in enumerate(
            zip(refinery_ports["water"], refinery_actions),
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"propellant-water-{index:02d}",
                    fluid="water",
                    source=water_source[0],
                    target=target,
                    source_dependency=offshore_action,
                    target_dependency=target_action,
                    block_id="propellant-water",
                    source_clearance=self._port_clearance(
                        water_source[0],
                        water_source[1],
                    ),
                    target_clearance=fanout_clearance(
                        target,
                        target_direction,
                        -3,
                        5,
                    ),
                )
            )
        process_labels = {
            "heavy-oil": "heavy",
            "light-oil": "light",
            "petroleum-gas": "gas",
        }
        for fluid, label in process_labels.items():
            for index, ((source, source_direction), source_action) in enumerate(
                zip(refinery_ports[fluid], refinery_actions),
                start=1,
            ):
                block_id = f"propellant-{label}-solid-{index:02d}"
                target, target_direction = process_ports[block_id]
                fluid_requests.append(
                    FluidRouteRequest(
                        id=f"propellant-{fluid}-{index:02d}",
                        fluid=fluid,
                        source=source,
                        target=target,
                        source_dependency=source_action,
                        target_dependency=process_actions[block_id],
                        block_id=f"propellant-{fluid}",
                        source_clearance=fanout_clearance(
                            source,
                            source_direction,
                            {
                                "heavy-oil": -4,
                                "light-oil": 0,
                                "petroleum-gas": 4,
                            }[fluid],
                        ),
                        target_clearance=self._port_clearance(
                            target,
                            target_direction,
                        ),
                    )
                )
        light_block_id = "propellant-light-solid-01"
        first_light_source = refinery_ports["light-oil"][0][0]
        first_light_target = process_ports[light_block_id][0]
        light_branch = Position(
            math.floor(
                (first_light_source.x + first_light_target.x) / 2
            )
            + 0.5,
            first_light_source.y,
        )
        for index, (position, machine_action) in enumerate(
            rocket_positions,
            start=1,
        ):
            target, target_direction = self._recipe_fluid_connection(
                rocket_machine,
                rocket_recipe,
                "light-oil",
                position,
                production_type="input",
                prefer="west",
                direction=Direction.WEST,
            )
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"propellant-rocket-light-{index:02d}",
                    fluid="light-oil",
                    source=light_branch,
                    target=target,
                    source_dependency=refinery_actions[0],
                    target_dependency=machine_action,
                    block_id="propellant-light-oil",
                    source_clearance=(
                        light_branch.offset(0, 1),
                        light_branch.offset(0, 2),
                    ),
                    target_clearance=self._port_clearance(
                        target,
                        target_direction,
                    ),
                )
            )

        water_escape = {
            (
                _position_tile(water_source[0])[0] + offset_x,
                _position_tile(water_source[0])[1] + offset_y,
            )
            for offset_x, offset_y in (
                (0, 0),
                (1, 0),
                (-1, 0),
                (0, 1),
                (0, -1),
            )
        }
        priorities = (
            (
                "light-oil",
                "heavy-oil",
                "petroleum-gas",
                "water",
                "crude-oil",
            ),
        )
        base_pipe_blocked = (
            blocked_world
            | occupied
            | belt_tiles
            | (water_tiles - water_escape)
        )
        pipe_actions: tuple[PlanAction, ...] = ()
        route_action_ids: dict[str, tuple[str, ...]] = {}
        pipe_errors: list[str] = []
        for priority in priorities:
            candidate_actions: list[PlanAction] = []
            candidate_route_ids: dict[str, tuple[str, ...]] = {}
            pipe_fluid_by_tile: dict[tuple[int, int], str] = {}
            pipe_action_by_tile: dict[tuple[int, int], PlanAction] = {}
            failure = ""
            for fluid in priority:
                network_requests = tuple(
                    request
                    for request in fluid_requests
                    if request.fluid == fluid
                )
                retry_blocked: set[tuple[int, int]] = set()
                network_actions: tuple[PlanAction, ...] = ()
                network_route_ids: dict[str, tuple[str, ...]] = {}
                for _ in range(6):
                    try:
                        network_actions, network_route_ids = (
                            compile_fluid_pipe_routes(
                                network_requests,
                                blocked_tiles=(
                                    base_pipe_blocked
                                    | set(pipe_fluid_by_tile)
                                    | retry_blocked
                                ),
                                underground_crossing_tiles=(
                                    belt_tiles
                                    | {
                                        tile
                                        for tile, action
                                        in pipe_action_by_tile.items()
                                        if str(
                                            action.payload.get("entity", "")
                                        )
                                        == "pipe"
                                    }
                                ),
                                owner_player=self.mission.spec.owner_player,
                                idempotency_prefix=(
                                    f"{self.mission.spec.id}:{self.stage.id}"
                                ),
                                action_id_prefix=(
                                    "propellant-"
                                    f"{fluid.replace('-', '_')}-pipe"
                                ),
                                fluid_priority=(fluid,),
                                compact_straight_runs=True,
                            )
                        )
                    except ValueError as exc:
                        failure = f"{fluid}: {exc}"
                        break
                    network_action_by_tile = {
                        _position_tile(
                            Position.from_dict(action.payload["position"])
                        ): action
                        for action in network_actions
                    }

                    def closed_underground_side(
                        action: PlanAction,
                        tile: tuple[int, int],
                        other_tile: tuple[int, int],
                    ) -> bool:
                        if str(action.payload.get("entity", "")) != (
                            "pipe-to-ground"
                        ):
                            return False
                        offset_x, offset_y = {
                            Direction.NORTH: (0, -1),
                            Direction.EAST: (1, 0),
                            Direction.SOUTH: (0, 1),
                            Direction.WEST: (-1, 0),
                        }.get(
                            int(
                                action.payload.get(
                                    "direction",
                                    Direction.NORTH,
                                )
                            ),
                            (0, 0),
                        )
                        return (
                            tile[0] + offset_x,
                            tile[1] + offset_y,
                        ) != other_tile

                    conflict = next(
                        (
                            (tile, other_tile, other_fluid)
                            for tile, action in sorted(
                                network_action_by_tile.items()
                            )
                            for other_tile, other_fluid in sorted(
                                pipe_fluid_by_tile.items()
                            )
                            if (
                                abs(tile[0] - other_tile[0])
                                + abs(tile[1] - other_tile[1])
                                <= 1
                                and not (
                                    abs(tile[0] - other_tile[0])
                                    + abs(tile[1] - other_tile[1])
                                    == 1
                                    and (
                                        closed_underground_side(
                                            action,
                                            tile,
                                            other_tile,
                                        )
                                        or closed_underground_side(
                                            pipe_action_by_tile[other_tile],
                                            other_tile,
                                            tile,
                                        )
                                    )
                                )
                            )
                        ),
                        None,
                    )
                    if conflict is None:
                        break
                    conflict_tile, _, _ = conflict
                    if conflict_tile in retry_blocked:
                        break
                    retry_blocked.add(conflict_tile)
                if failure:
                    break
                if conflict is not None:
                    tile, other_tile, other_fluid = conflict
                    failure = (
                        f"{fluid}: pipe tile {tile} touches "
                        f"{other_fluid} pipe tile {other_tile}"
                    )
                    break
                candidate_actions.extend(network_actions)
                candidate_route_ids.update(network_route_ids)
                network_tiles = set(network_action_by_tile)
                pipe_fluid_by_tile.update(
                    (tile, fluid)
                    for tile in network_tiles
                )
                pipe_action_by_tile.update(network_action_by_tile)
            if failure:
                pipe_errors.append(f"{','.join(priority)}: {failure}")
                continue
            pipe_actions = tuple(candidate_actions)
            route_action_ids = candidate_route_ids
            break
        if not pipe_actions:
            raise MissionStrategyRequired(
                "rocket-propellant fluid routing failed: "
                + " | ".join(pipe_errors[:12])
            )
        for action in pipe_actions:
            actions.append(action)
            position = Position.from_dict(action.payload["position"])
            entity_name = str(action.payload["entity"])
            occupied.add(_position_tile(position))
            entity_spec = self.catalog.entities.get(entity_name)
            required[
                entity_spec.item if entity_spec is not None else entity_name
            ] += 1
            previews.append(
                {
                    "name": entity_name,
                    "position": position.to_dict(),
                    "direction": int(action.payload["direction"]),
                    "role": f"fluid:{action.payload['fluid']}",
                    "block_id": str(action.payload.get("block_id", "")),
                }
            )

        power_targets = [
            *((position, 2.0) for position in refinery_positions),
            *(
                (position, 1.0)
                for _, _, position, _ in process_specs
            ),
            *((position, 1.0) for position, _ in rocket_positions),
            *((position, 1.0) for position in pumpjack_positions),
            (offshore_position, 0.5),
            *(
                (Position.from_dict(action.payload["position"]), 0.0)
                for action in actions
                if action.type == "build"
                and str(action.payload.get("entity", "")).endswith("inserter")
            ),
        ]
        power_anchor = min(
            (
                Position.from_dict(value.get("position"))
                for value in context.get("power_poles", [])
            ),
            key=lambda value: (
                min(
                    _distance_squared(value, target)
                    for target, _ in power_targets
                ),
                value.y,
                value.x,
            ),
        )
        self._add_power_network(
            power_targets,
            power_anchor,
            pole_name,
            blocked_world | water_tiles,
            occupied,
            belt_tiles,
            add_build,
        )

        target = VerificationTarget(
            "rocket-fuel",
            target_rate,
            target_rate * 0.9,
            "final",
        )
        verification = VerificationSpec(
            target.item,
            target.target_rate_per_minute,
            target.minimum_rate_per_minute,
            targets=(target,),
            domain="rocket-propellant-outputs",
            contracts={
                "endpoints": output_contracts,
                "fluid_routes": [
                    {
                        "id": request.id,
                        "fluid": request.fluid,
                        "action_ids": list(
                            route_action_ids.get(request.id, ())
                        ),
                    }
                    for request in sorted(
                        fluid_requests,
                        key=lambda value: value.id,
                    )
                ],
            },
        )
        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        power_kw = (
            2 * refinery_machine.energy_usage_kw
            + len(process_specs) * chemical_machine.energy_usage_kw
            + rocket_count * rocket_machine.energy_usage_kw
            + 4 * 90
            + 30
        )
        quote = {
            "materials": dict(required),
            "power_kw": power_kw,
            "area_tiles": _area_for_previews(previews),
        }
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
                "Balanced advanced-oil propellant production with every oil "
                "fraction consumed and solid fuel merged on one dedicated belt."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every executable recipe is currently unlocked.",
                "Heavy oil, light oil, and petroleum gas have bounded consumers.",
                "Measured rocket-fuel output reaches the approved minimum.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            expected_metrics={
                "rocket-fuel": target_rate,
                "crude-oil": 2400.0,
                "water": 1200.0,
                "estimated_power_kw": power_kw,
            },
            planner_version=self.id,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=3,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan


class RocketConstructionCapabilityPlanner(
    AdvancedOilComponentsCapabilityPlanner
):
    id = "nauvis-rocket-construction-v1"

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        reasons: list[str] = []
        if domain != "rocket-construction":
            reasons.append(
                f"domain {domain or 'unspecified'} is not rocket construction"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append(
                "the rocket-construction compiler supports Nauvis only"
            )
        try:
            recipe, machine, requirements, _ = self._sizing()
            ProceduralPlanner._allocate_inputs(
                self._endpoints(),
                requirements,
            )
        except (
            MissionStrategyRequired,
            MissingInputError,
            ValueError,
        ) as exc:
            reasons.append(str(exc))
            return False, tuple(dict.fromkeys(reasons))
        if recipe.name not in capabilities.recipes:
            reasons.append(
                f"recipe {recipe.name} is not currently unlocked"
            )
        if machine.name not in capabilities.entities:
            reasons.append(
                f"{machine.name} is not currently placeable"
            )
        for entity in ("transport-belt", "fast-inserter"):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if not MiningCapabilityPlanner._pole_name(capabilities):
            reasons.append(
                "no currently placeable electric pole is available"
            )
        silo_item = self.catalog.items.get(machine.item)
        if silo_item is None or not silo_item.available:
            reasons.append(
                f"placement item {machine.item} is not currently available"
            )
        if not self._silo_endpoints(machine.item):
            reasons.append(
                "no registered rocket-silo construction item is available"
            )
        if not (self.snapshot.site_context or {}).get("power_poles"):
            reasons.append(
                "rocket construction has no existing power anchor"
            )
        return not reasons, tuple(dict.fromkeys(reasons))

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
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=920 - len(plan.actions) / 1000,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def _silo_endpoints(self, item: str) -> tuple[InputEndpoint, ...]:
        return tuple(
            endpoint
            for endpoint in self._endpoints(item)
            if endpoint.unit_number > 0
        )

    def _sizing(self) -> tuple[Any, Any, dict[str, float], float]:
        recipe = self.catalog.recipes.get("rocket-part")
        if recipe is None or not recipe.enabled:
            raise MissionStrategyRequired(
                "rocket-part is not a currently enabled recipe"
            )
        products = [
            product
            for product in recipe.products
            if product.name == "rocket-part"
            and product.type == "item"
            and product.probability == 1
            and product.amount > 0
        ]
        ingredients = [
            ingredient
            for ingredient in recipe.ingredients
            if ingredient.type == "item"
            and ingredient.amount > 0
        ]
        if (
            len(products) != 1
            or len(ingredients) == 0
            or len(ingredients) > 3
            or len(ingredients) != len(recipe.ingredients)
        ):
            raise MissionStrategyRequired(
                "rocket-part must be a deterministic item-only recipe with "
                "one to three ingredients"
            )
        machine = self.catalog.machines.get("rocket-silo")
        if (
            machine is None
            or not machine.available
            or recipe.category not in machine.categories
        ):
            raise MissionStrategyRequired(
                "rocket-silo is not a currently available rocket-part machine"
            )
        part_rate = float(
            self.stage.verification.get(
                "rocket_part_rate_per_minute",
                10.0,
            )
        )
        if part_rate <= 0:
            raise MissionStrategyRequired(
                "rocket construction requires a positive part rate"
            )
        requirements = {
            ingredient.name: (
                part_rate * ingredient.amount / products[0].amount
            )
            for ingredient in ingredients
        }
        return recipe, machine, requirements, part_rate

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        recipe, machine, requirements, part_rate = self._sizing()
        allocations = ProceduralPlanner._allocate_inputs(
            self._endpoints(),
            requirements,
        )
        silo_endpoint = self._silo_endpoints(machine.item)[0]
        context = self.snapshot.site_context or {}
        pole_name = MiningCapabilityPlanner._pole_name(capabilities)
        if not pole_name:
            raise MissionStrategyRequired(
                "rocket construction requires an electric pole"
            )

        blocked_world: set[tuple[int, int]] = set()
        wide_types = {
            "assembling-machine",
            "boiler",
            "electric-energy-interface",
            "furnace",
            "generator",
            "lab",
            "mining-drill",
            "oil-refinery",
            "rocket-silo",
        }
        for value in context.get("blockers", []):
            tile_x, tile_y = _position_tile(
                Position.from_dict(value.get("position"))
            )
            radius = (
                4
                if str(value.get("type", "")) == "rocket-silo"
                else 2
                if str(value.get("type", "")) in wide_types
                else 0
            )
            blocked_world.update(
                (x, y)
                for x in range(tile_x - radius, tile_x + radius + 1)
                for y in range(tile_y - radius, tile_y + radius + 1)
            )
        blocked_world.update(
            _position_tile(Position.from_dict(value.get("position")))
            for value in context.get("power_poles", [])
        )
        endpoints = self._endpoints()
        endpoint_tiles = {
            _position_tile(endpoint.position) for endpoint in endpoints
        }
        used_allocations = tuple(
            allocation
            for allocation in allocations
            if allocation.allocated_rate_per_minute > 0
        )
        endpoint_by_id = {endpoint.id: endpoint for endpoint in endpoints}
        ingredient_endpoints = [
            endpoint_by_id[allocation.endpoint_id]
            for allocation in used_allocations
        ]
        preferred_points = [
            silo_endpoint.position,
            *(endpoint.position for endpoint in ingredient_endpoints),
        ]
        preferred = Position(
            sum(position.x for position in preferred_points)
            / len(preferred_points),
            sum(position.y for position in preferred_points)
            / len(preferred_points),
        )
        anchor = self._component_anchor(
            blocked_world | endpoint_tiles,
            width=128,
            height=96,
            preferred=preferred,
        )
        silo_position = anchor.offset(52, 0)
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        belt_action_at: dict[tuple[int, int], str] = {}

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            recipe: str = "",
            depends_on: tuple[str, ...] = (),
        ) -> str:
            normalized = Position(
                math.floor(position.x) + 0.5,
                math.floor(position.y) + 0.5,
            )
            tile = _position_tile(normalized)
            existing = entity_at.get(tile)
            if existing is not None:
                if existing[0] != entity:
                    raise MissionStrategyRequired(
                        f"rocket-construction collision at "
                        f"{tile[0]},{tile[1]}"
                    )
                return existing[1]
            if tile in blocked_world or tile in occupied:
                raise MissionStrategyRequired(
                    "existing structure blocks rocket construction at "
                    f"{tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            entity_spec = self.catalog.entities.get(entity)
            item = entity_spec.item if entity_spec is not None else entity
            payload: dict[str, Any] = {
                "entity": entity,
                "item": item,
                "position": normalized.to_dict(),
                "direction": int(direction),
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
                "role": role,
            }
            if recipe:
                payload["recipe"] = recipe
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    depends_on=depends_on,
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": normalized.to_dict(),
                    "direction": int(direction),
                    "role": role,
                    "block_id": block_id,
                }
            )
            required[item] += 1
            entity_at[tile] = (entity, action_id)
            if entity == "transport-belt":
                belt_tiles.add(tile)
                belt_action_at[tile] = action_id
            else:
                occupied.add(tile)
            return action_id

        silo_action = add_build(
            machine.name,
            silo_position,
            Direction.NORTH,
            "recipe:rocket-part",
            "rocket-parts",
            recipe=recipe.name,
        )
        silo_tile_x, silo_tile_y = _position_tile(silo_position)
        occupied.update(
            (x, y)
            for x in range(silo_tile_x - 4, silo_tile_x + 5)
            for y in range(silo_tile_y - 4, silo_tile_y + 5)
        )

        ordered_ingredients = sorted(
            requirements,
            key=lambda item: (-requirements[item], item),
        )
        port_templates = (
            (
                "north",
                tuple(
                    silo_position.offset(0, -12 + offset)
                    for offset in range(7)
                ),
                silo_position.offset(0, -5),
                Direction.NORTH,
                Direction.SOUTH,
            ),
            (
                "west",
                tuple(
                    silo_position.offset(-12 + offset, 0)
                    for offset in range(7)
                ),
                silo_position.offset(-5, 0),
                Direction.WEST,
                Direction.EAST,
            ),
            (
                "south",
                tuple(
                    silo_position.offset(0, 12 - offset)
                    for offset in range(7)
                ),
                silo_position.offset(0, 5),
                Direction.SOUTH,
                Direction.NORTH,
            ),
        )
        port_by_item: dict[str, dict[str, Any]] = {}
        targets: dict[str, list[Position]] = {}
        feed_action_by_item: dict[str, str] = {}
        local_action_ids: list[str] = [silo_action]
        for index, item in enumerate(ordered_ingredients):
            (
                port_name,
                trunk_positions,
                inserter_position,
                inserter_direction,
                belt_direction,
            ) = port_templates[index]
            port_id = f"rocket-parts-port-{index + 1:02d}-{item}"
            trunk_actions = [
                add_build(
                    "transport-belt",
                    belt_position,
                    belt_direction,
                    f"input:{item}",
                    "rocket-parts",
                )
                for belt_position in trunk_positions
            ]
            feed_belt_position = trunk_positions[-1]
            feed_action = add_build(
                "fast-inserter",
                inserter_position,
                inserter_direction,
                f"feed:{item}",
                "rocket-parts",
                depends_on=(silo_action, trunk_actions[-1]),
            )
            local_action_ids.extend((*trunk_actions, feed_action))
            targets[item] = [trunk_positions[0]]
            feed_action_by_item[item] = feed_action
            port_by_item[item] = {
                "id": port_id,
                "item": item,
                "rate_per_minute": requirements[item],
                "kind": port_name,
                "position": feed_belt_position.to_dict(),
            }

        used_inputs = self._route_registered_items(
            requirements,
            allocations,
            targets,
            blocked_world | endpoint_tiles,
            occupied,
            belt_tiles,
            add_build,
            "fast-inserter",
        )
        action_by_id = {action.id: action for action in actions}
        direction_offsets = {
            Direction.NORTH: (0, -1),
            Direction.EAST: (1, 0),
            Direction.SOUTH: (0, 1),
            Direction.WEST: (-1, 0),
        }
        inserter_drop_offsets = {
            Direction.NORTH: (0, 1),
            Direction.EAST: (-1, 0),
            Direction.SOUTH: (0, -1),
            Direction.WEST: (1, 0),
        }
        allocation_by_endpoint = {
            allocation.endpoint_id: allocation
            for allocation in used_allocations
        }
        material_flows: list[MaterialFlow] = []
        for endpoint in used_inputs:
            route_block = f"route-{endpoint.id}"
            route_actions = [
                action
                for action in actions
                if action.type == "build"
                and action.payload.get("entity") == "transport-belt"
                and action.payload.get("block_id") == route_block
            ]
            source_action = next(
                (
                    action
                    for action in actions
                    if action.type == "build"
                    and action.payload.get("block_id")
                    == f"source-{endpoint.id}"
                ),
                None,
            )
            if source_action is None:
                raise MissionStrategyRequired(
                    f"rocket construction lost source action for {endpoint.id}"
                )
            flow_action_ids = [source_action.id]
            flow_action_ids.extend(action.id for action in route_actions)
            if route_actions:
                last = route_actions[-1]
                current_tile = _position_tile(
                    Position.from_dict(last.payload["position"])
                )
                direction = int(last.payload["direction"])
                offset = direction_offsets[direction]
                current_tile = (
                    current_tile[0] + offset[0],
                    current_tile[1] + offset[1],
                )
            else:
                source_tile = _position_tile(
                    Position.from_dict(source_action.payload["position"])
                )
                direction = int(source_action.payload["direction"])
                offset = inserter_drop_offsets[direction]
                current_tile = (
                    source_tile[0] + offset[0],
                    source_tile[1] + offset[1],
                )
            target_tile = _position_tile(
                Position.from_dict(
                    port_by_item[endpoint.item]["position"]
                )
            )
            visited: set[tuple[int, int]] = set()
            while current_tile not in visited:
                visited.add(current_tile)
                belt_action_id = belt_action_at.get(current_tile)
                if belt_action_id is None:
                    break
                if belt_action_id not in flow_action_ids:
                    flow_action_ids.append(belt_action_id)
                if current_tile == target_tile:
                    break
                belt_action = action_by_id[belt_action_id]
                offset = direction_offsets[
                    int(belt_action.payload["direction"])
                ]
                current_tile = (
                    current_tile[0] + offset[0],
                    current_tile[1] + offset[1],
                )
            if current_tile != target_tile:
                raise MissionStrategyRequired(
                    f"approved {endpoint.item} belt from {endpoint.id} "
                    "does not reach its rocket-silo port"
                )
            flow_action_ids.append(feed_action_by_item[endpoint.item])
            allocation = allocation_by_endpoint[endpoint.id]
            material_flows.append(
                MaterialFlow(
                    id=(
                        f"flow-{len(material_flows) + 1:03d}-"
                        f"{endpoint.item}"
                    ),
                    item=endpoint.item,
                    rate_per_minute=(
                        allocation.allocated_rate_per_minute
                    ),
                    source_endpoint_id=endpoint.id,
                    target_block_id="rocket-parts",
                    ingredient_port_id=port_by_item[endpoint.item]["id"],
                    action_ids=tuple(dict.fromkeys(flow_action_ids)),
                )
            )

        power_targets = [
            (silo_position, 4.0),
            *(
                (
                    Position.from_dict(action.payload["position"]),
                    0.0,
                )
                for action in actions
                if action.type == "build"
                and str(action.payload.get("entity", "")).endswith(
                    "inserter"
                )
            ),
        ]
        power_anchor = min(
            (
                Position.from_dict(value.get("position"))
                for value in context.get("power_poles", [])
            ),
            key=lambda position: (
                _distance_squared(position, silo_position),
                position.y,
                position.x,
            ),
        )
        self._add_power_network(
            power_targets,
            power_anchor,
            pole_name,
            blocked_world,
            occupied,
            belt_tiles,
            add_build,
        )

        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        isolated_packages = []
        for package in packages:
            batches: list[tuple[str, ...]] = []
            for batch in package.supply_batches:
                if silo_action not in batch:
                    batches.append(batch)
                    continue
                before = tuple(
                    action_id
                    for action_id in batch
                    if action_id != silo_action
                    and batch.index(action_id) < batch.index(silo_action)
                )
                after = tuple(
                    action_id
                    for action_id in batch
                    if action_id != silo_action
                    and batch.index(action_id) > batch.index(silo_action)
                )
                if before:
                    batches.append(before)
                batches.append((silo_action,))
                if after:
                    batches.append(after)
            isolated_packages.append(
                replace(package, supply_batches=tuple(batches))
            )
        packages = isolated_packages

        required_parts = machine.rocket_parts_required or 100
        verification = VerificationSpec(
            "",
            0,
            0,
            warmup_ticks=0,
            window_ticks=0,
            deadline_ticks=108000,
            domain="rocket-construction",
            contracts={
                "silo_position": silo_position.to_dict(),
                "silo_item_endpoint_id": silo_endpoint.id,
                "recipe": recipe.name,
                "required_parts": required_parts,
                "part_rate_per_minute": part_rate,
                "ingredient_endpoints": [
                    {
                        "endpoint_id": endpoint.id,
                        "item": endpoint.item,
                        "position": endpoint.position.to_dict(),
                        "rate_per_minute": (
                            allocation_by_endpoint[
                                endpoint.id
                            ].allocated_rate_per_minute
                        ),
                    }
                    for endpoint in used_inputs
                ],
            },
        )
        block = ProductionBlock(
            id="rocket-parts",
            recipe=recipe.name,
            machine=machine.name,
            machine_count=1,
            graph_depth=1,
            anchor=silo_position,
            input_rates=dict(requirements),
            output_rates={"rocket-part": part_rate},
            port_assignments=tuple(
                port_by_item[item] for item in ordered_ingredients
            ),
            action_ids=tuple(local_action_ids),
            bounding_box={
                "left_top_x": silo_position.x - 6,
                "left_top_y": silo_position.y - 6,
                "right_bottom_x": silo_position.x + 6,
                "right_bottom_y": silo_position.y + 6,
            },
        )
        quote = {
            "materials": dict(required),
            "power_kw": machine.energy_usage_kw,
            "area_tiles": _area_for_previews(previews),
        }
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
                "A powered rocket silo fed by three dedicated, "
                "capability-checked material contracts."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "The rocket-silo and rocket-part recipe are currently unlocked.",
                "Each rocket-part ingredient has a dedicated verified belt.",
                f"The silo completes {required_parts} rocket parts.",
            ),
            risk=RiskAssessment(
                RiskLevel.MEDIUM,
                ("The stage constructs and charges a rocket silo.",),
            ),
            anchor=anchor,
            expected_metrics={
                "rocket-parts": float(required_parts),
                "rocket-part-per-minute": part_rate,
                "estimated_power_kw": machine.energy_usage_kw,
            },
            planner_version=self.id,
            input_endpoints=tuple(
                dict.fromkeys(
                    (silo_endpoint, *used_inputs)
                )
            ),
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=3,
            production_blocks=(block,),
            material_flows=tuple(material_flows),
            input_allocations=used_allocations,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan


class ScienceLabCapabilityPlanner:
    id = "nauvis-science-labs-v1"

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
        science_items = self._science_items()
        reasons: list[str] = []
        if domain != "science-labs":
            reasons.append(f"domain {domain or 'unspecified'} is not science labs")
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current lab compiler supports Nauvis only")
        if not science_items:
            reasons.append("the lab stage has no science-pack contract")
        if len(science_items) > 5:
            reasons.append("the current lab cell supports at most five science packs")
        for entity in ("lab", "transport-belt", "inserter"):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if len(science_items) >= 2 and "long-handed-inserter" not in capabilities.entities:
            reasons.append("multi-pack lab cells require long-handed-inserters")
        if not MiningCapabilityPlanner._pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        endpoints = self._endpoints()
        for item in science_items:
            matching = [endpoint for endpoint in endpoints if endpoint.item == item]
            if not matching:
                reasons.append(f"no registered {item} output is available")
            elif sum(endpoint.rate_per_minute for endpoint in matching) <= 0:
                reasons.append(f"registered {item} outputs declare no usable rate")
        if not (self.snapshot.site_context or {}).get("power_poles"):
            reasons.append("the lab stage has no existing power anchor")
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
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=900.0 - len(plan.actions) / 1000.0,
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
            "ok": bool(observation.get("labs_powered", False)),
            "science_inputs": dict(observation.get("science_inputs") or {}),
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        science_items = self._science_items()
        endpoints = self._endpoints()
        endpoint_groups = {
            item: tuple(endpoint for endpoint in endpoints if endpoint.item == item)
            for item in science_items
        }
        pole_name = MiningCapabilityPlanner._pole_name(capabilities)
        if not pole_name:
            raise MissionStrategyRequired("science labs require an electric pole")
        context = self.snapshot.site_context or {}
        power_anchor = min(
            (
                Position.from_dict(value.get("position"))
                for value in context.get("power_poles", [])
            ),
            key=lambda position: (
                min(
                    _distance_squared(position, endpoint.position)
                    for endpoint in endpoints
                ),
                position.y,
                position.x,
            ),
        )
        zone = self.mission.envelope.expansion_zones[0]
        bounds = dict(zone.get("area") or zone)
        left = math.floor(float(bounds["left_top_x"])) + 1
        top = math.floor(float(bounds["left_top_y"])) + 1
        right = math.ceil(float(bounds["right_bottom_x"])) - 1
        bottom = math.ceil(float(bounds["right_bottom_y"])) - 1
        blocked_world: set[tuple[int, int]] = set()
        wide_types = {
            "assembling-machine",
            "furnace",
            "lab",
            "mining-drill",
            "boiler",
            "generator",
            "rocket-silo",
        }
        for value in context.get("blockers", []):
            position = Position.from_dict(value.get("position"))
            tile_x, tile_y = _position_tile(position)
            padding = 2 if str(value.get("type", "")) in wide_types else 0
            blocked_world.update(
                (x, y)
                for x in range(tile_x - padding, tile_x + padding + 1)
                for y in range(tile_y - padding, tile_y + padding + 1)
            )
        existing_pole_positions = [
            Position.from_dict(value.get("position"))
            for value in context.get("power_poles", [])
        ]
        existing_pole_tiles = {
            _position_tile(position)
            for position in existing_pole_positions
        }
        blocked_world.update(existing_pole_tiles)
        blocked_world.update((x, top - 1) for x in range(left - 1, right + 2))
        blocked_world.update((x, bottom + 1) for x in range(left - 1, right + 2))
        blocked_world.update((left - 1, y) for y in range(top - 1, bottom + 2))
        blocked_world.update((right + 1, y) for y in range(top - 1, bottom + 2))

        lab_count = 8
        spacing = 4
        row_width = (lab_count - 1) * spacing
        preferred_x = max(endpoint.position.x for endpoint in endpoints) + 40
        center_x = (left + right) / 2
        center_y = (top + bottom) / 2

        def clamp_x(value: float) -> float:
            return min(right - row_width - 10, max(left + 12, value))

        anchor = None
        for candidate_y in (
            center_y,
            center_y - 72,
            center_y + 72,
            top + 48,
            bottom - 48,
        ):
            for candidate_x in (
                clamp_x(preferred_x),
                clamp_x(center_x - row_width / 2),
                clamp_x(left + 32),
                clamp_x(right - row_width - 32),
            ):
                normalized = Position(
                    math.floor(candidate_x) + 0.5,
                    math.floor(candidate_y) + 0.5,
                )
                footprint = {
                    (x, y)
                    for x in range(
                        math.floor(normalized.x) - 10,
                        math.floor(normalized.x) + row_width + 7,
                    )
                    for y in range(
                        math.floor(normalized.y) - 7,
                        math.floor(normalized.y) + 8,
                    )
                }
                if not footprint & blocked_world:
                    anchor = normalized
                    break
            if anchor is not None:
                break
        if anchor is None:
            raise MissionStrategyRequired(
                "no clear bounded site is available for the research lab bank"
            )

        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        underground_types: dict[tuple[int, int], str] = {}
        underground_tunnels = {
            (tile[0], tile[1], axis)
            for value in context.get("blockers", [])
            if str(value.get("name", "")) == "underground-belt"
            for tile in (
                _position_tile(Position.from_dict(value.get("position"))),
            )
            for axis in (0, 1)
        }

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            depends_on: tuple[str, ...] = (),
            belt_to_ground_type: str = "",
        ) -> str:
            tile = _position_tile(position)
            existing = entity_at.get(tile)
            if existing is not None:
                if existing[0] != entity:
                    raise MissionStrategyRequired(
                        f"lab layout collision at {tile[0]},{tile[1]}"
                    )
                if (
                    entity == "underground-belt"
                    and underground_types.get(tile, belt_to_ground_type)
                    != belt_to_ground_type
                ):
                    raise MissionStrategyRequired(
                        f"lab underground endpoint collision at "
                        f"{tile[0]},{tile[1]}"
                    )
                return existing[1]
            if (
                tile in blocked_world
                or tile in occupied
                or tile[0] < left
                or tile[0] > right
                or tile[1] < top
                or tile[1] > bottom
            ):
                raise MissionStrategyRequired(
                    f"lab infrastructure is blocked at {tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            entity_spec = self.catalog.entities.get(entity)
            item = entity_spec.item if entity_spec is not None else entity
            payload = {
                "entity": entity,
                "item": item,
                "position": position.to_dict(),
                "direction": direction,
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
                "role": role,
            }
            if belt_to_ground_type:
                payload["belt_to_ground_type"] = belt_to_ground_type
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    depends_on=depends_on,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": direction,
                    "role": role,
                    "block_id": block_id,
                    **(
                        {"belt_to_ground_type": belt_to_ground_type}
                        if belt_to_ground_type
                        else {}
                    ),
                }
            )
            required[item] += 1
            entity_at[tile] = (entity, action_id)
            if entity in {"transport-belt", "underground-belt"}:
                belt_tiles.add(tile)
                if belt_to_ground_type:
                    underground_types[tile] = belt_to_ground_type
            else:
                occupied.add(tile)
            return action_id

        centers = [
            anchor.offset(index * spacing, 0) for index in range(lab_count)
        ]
        lab_actions: list[str] = []
        for index, center in enumerate(centers, start=1):
            lab_action = add_build(
                "lab",
                center,
                Direction.NORTH,
                "research-lab",
                f"science-lab-{index:02d}",
            )
            lab_actions.append(lab_action)
            tile_x, tile_y = _position_tile(center)
            occupied.update(
                (x, y)
                for x in range(tile_x - 1, tile_x + 2)
                for y in range(tile_y - 1, tile_y + 2)
            )

        port_networks: dict[str, list[Position]] = {}
        horizontal_ports = (
            (-3, -2, -1, "inserter", Direction.NORTH),
            (-4, -2, 1, "long-handed-inserter", Direction.NORTH),
            (3, 2, -1, "inserter", Direction.SOUTH),
            (4, 2, 1, "long-handed-inserter", Direction.SOUTH),
        )
        for item, port in zip(science_items[:4], horizontal_ports):
            belt_y_offset, inserter_y_offset, inserter_x_offset, inserter, direction = port
            belt_y = math.floor(anchor.y) + belt_y_offset + 0.5
            positions = [
                Position(x + 0.5, belt_y)
                for x in range(
                    math.floor(centers[0].x) - 9,
                    math.floor(centers[-1].x) + 4,
                )
            ]
            belt_actions: dict[tuple[int, int], str] = {}
            for position in positions:
                belt_actions[_position_tile(position)] = add_build(
                    "transport-belt",
                    position,
                    Direction.EAST,
                    f"science-belt:{item}",
                    f"science-port-{item}",
                )
            for lab_index, center in enumerate(centers):
                inserter_position = Position(
                    math.floor(center.x) + inserter_x_offset + 0.5,
                    math.floor(center.y) + inserter_y_offset + 0.5,
                )
                pickup_belt = Position(
                    inserter_position.x,
                    belt_y,
                )
                add_build(
                    inserter,
                    inserter_position,
                    direction,
                    f"feed-lab:{item}",
                    f"science-lab-{lab_index + 1:02d}",
                    depends_on=(
                        lab_actions[lab_index],
                        belt_actions[_position_tile(pickup_belt)],
                    ),
                )
            port_networks[item] = positions

        if len(science_items) == 5:
            item = science_items[4]
            belt_x = math.floor(anchor.x) - 3 + 0.5
            positions = [
                Position(belt_x, y + 0.5)
                for y in range(
                    math.floor(anchor.y) - 10,
                    math.floor(anchor.y) + 1,
                )
            ]
            belt_actions = {}
            for position in positions:
                belt_actions[_position_tile(position)] = add_build(
                    "transport-belt",
                    position,
                    Direction.SOUTH,
                    f"science-belt:{item}",
                    f"science-port-{item}",
                )
            hub_inserter = anchor.offset(-2, 0)
            add_build(
                "inserter",
                hub_inserter,
                Direction.WEST,
                f"feed-lab:{item}",
                "science-lab-01",
                depends_on=(
                    lab_actions[0],
                    belt_actions[_position_tile(anchor.offset(-3, 0))],
                ),
            )
            for index in range(lab_count - 1):
                add_build(
                    "inserter",
                    centers[index].offset(2, 0),
                    Direction.WEST,
                    "lab-chain-transfer",
                    f"science-lab-chain-{index + 1:02d}",
                    depends_on=(lab_actions[index], lab_actions[index + 1]),
                )
            port_networks[item] = positions

        pole_spec = self.catalog.entities.get(pole_name)
        wire_distance = max(
            4.0,
            (pole_spec.max_wire_distance if pole_spec else 7.5) - 2.0,
        )
        supply_range = max(
            2.0,
            pole_spec.supply_area_distance if pole_spec else 2.5,
        )
        local_poles = [
            center.offset(0, y_offset)
            for center in centers
            for y_offset in (-2, 2)
        ]
        reserved_local_poles = {_position_tile(position) for position in local_poles}
        pole_positions = list(existing_pole_positions)
        previous_pole_action = ""

        def add_pole(position: Position, role: str) -> str:
            nonlocal previous_pole_action
            if _position_tile(position) in existing_pole_tiles:
                return previous_pole_action
            action = add_build(
                pole_name,
                position,
                Direction.NORTH,
                role,
                "science-lab-power",
                depends_on=(
                    (previous_pole_action,) if previous_pole_action else ()
                ),
            )
            previous_pole_action = action
            if _position_tile(position) not in {
                _position_tile(value) for value in pole_positions
            }:
                pole_positions.append(position)
            return action

        def connect_pole_chain(start: Position, goal: Position) -> None:
            start_tile = _position_tile(start)
            goal_tile = _position_tile(goal)
            pole_blocked = (
                blocked_world
                | occupied
                | belt_tiles
                | (reserved_local_poles - {goal_tile})
            )
            pole_blocked.difference_update(existing_pole_tiles)
            pole_blocked.discard(start_tile)
            pole_blocked.discard(goal_tile)
            path = _bounded_wire_path(
                start,
                goal,
                pole_blocked,
                wire_distance,
                (left, top, right, bottom),
            )
            if not path:
                raise MissionStrategyRequired(
                    "could not connect the lab bank to the live power network"
                )
            for point in path[1:]:
                selected = Position(
                    math.floor(point.x) + 0.5,
                    math.floor(point.y) + 0.5,
                )
                add_pole(selected, "science-lab-power-chain")

        connect_pole_chain(power_anchor, local_poles[0])
        for position in local_poles:
            add_pole(position, "science-lab-local-power")

        used_inputs: list[InputEndpoint] = []
        source_inserters: list[tuple[Position, str]] = []

        def route_inputs(item: str, item_endpoints: tuple[InputEndpoint, ...]) -> None:
            network_targets = list(port_networks[item])
            endpoint_escape_tiles: dict[str, set[tuple[int, int]]] = {}
            for endpoint in endpoints:
                if (
                    endpoint.egress_inserter_position is not None
                    and endpoint.egress_belt_position is not None
                ):
                    direction = (
                        endpoint.egress_direction
                        if endpoint.egress_direction is not None
                        else endpoint.direction
                    )
                    dx, dy = {
                        Direction.NORTH: (0, -1),
                        Direction.EAST: (1, 0),
                        Direction.SOUTH: (0, 1),
                        Direction.WEST: (-1, 0),
                    }.get(direction, (1, 0))
                    escape_lane = {
                        _position_tile(
                            endpoint.position.offset(
                                dx * distance,
                                dy * distance,
                            )
                        )
                        for distance in range(1, 5)
                    }
                    endpoint_escape_tiles[endpoint.id] = {
                        (tile[0] + offset_x, tile[1] + offset_y)
                        for tile in escape_lane
                        for offset_x, offset_y in (
                            (0, 0),
                            (1, 0),
                            (-1, 0),
                            (0, 1),
                            (0, -1),
                        )
                    }
                else:
                    endpoint_escape_tiles[endpoint.id] = {
                        _position_tile(endpoint.position.offset(dx, dy))
                        for axis_x, axis_y in (
                            (1, 0),
                            (-1, 0),
                            (0, 1),
                            (0, -1),
                        )
                        for distance in (1, 2)
                        for dx, dy in (
                            (axis_x * distance, axis_y * distance),
                        )
                    }
            all_endpoint_escapes = {
                tile
                for tiles in endpoint_escape_tiles.values()
                for tile in tiles
            }
            for endpoint in item_endpoints:
                selected_route = None
                source_specs = [
                    (
                        endpoint.position.offset(1, 0),
                        endpoint.position.offset(2, 0),
                        Direction.WEST,
                    ),
                    (
                        endpoint.position.offset(-1, 0),
                        endpoint.position.offset(-2, 0),
                        Direction.EAST,
                    ),
                    (
                        endpoint.position.offset(0, 1),
                        endpoint.position.offset(0, 2),
                        Direction.NORTH,
                    ),
                    (
                        endpoint.position.offset(0, -1),
                        endpoint.position.offset(0, -2),
                        Direction.SOUTH,
                    ),
                ]
                if (
                    endpoint.egress_inserter_position is not None
                    and endpoint.egress_belt_position is not None
                ):
                    outward_direction = (
                        endpoint.egress_direction
                        if endpoint.egress_direction is not None
                        else endpoint.direction
                    )
                    source_specs.insert(
                        0,
                        (
                            endpoint.egress_inserter_position,
                            endpoint.egress_belt_position,
                            {
                                Direction.NORTH: Direction.SOUTH,
                                Direction.EAST: Direction.WEST,
                                Direction.SOUTH: Direction.NORTH,
                                Direction.WEST: Direction.EAST,
                            }.get(outward_direction, Direction.WEST),
                        ),
                    )
                for inserter_position, start, direction in tuple(
                    dict.fromkeys(source_specs)
                ):
                    if (
                        _position_tile(inserter_position)
                        in blocked_world | occupied | belt_tiles
                        or _position_tile(start)
                        in blocked_world | occupied | belt_tiles
                    ):
                        continue
                    for merge_target in sorted(
                        network_targets,
                        key=lambda value: (
                            _distance_squared(start, value),
                            value.y,
                            value.x,
                        ),
                    ):
                        route_blocked = (
                            blocked_world
                            | occupied
                            | belt_tiles
                            | (
                                all_endpoint_escapes
                                - endpoint_escape_tiles[endpoint.id]
                            )
                            | {_position_tile(inserter_position)}
                        ) - {_position_tile(merge_target)}
                        route_limit = _maximum_route_tiles(
                            start,
                            merge_target,
                        )
                        path = _bounded_path(
                            start,
                            merge_target,
                            route_blocked,
                            route_limit,
                        )
                        route_steps = (
                            tuple(
                                BeltRouteStep(position)
                                for position in path
                            )
                            if path
                            else ()
                        )
                        if (
                            not route_steps
                            and "underground-belt" in capabilities.entities
                            and self.catalog.entities.get(
                                "underground-belt"
                            ) is not None
                        ):
                            underground_route = (
                                _bounded_path_with_underground(
                                    start,
                                    merge_target,
                                    route_blocked,
                                    route_limit,
                                    tunnel_occupancy=underground_tunnels,
                                )
                            )
                            route_steps = (
                                underground_route.steps
                                if underground_route is not None
                                else ()
                            )
                        if route_steps and len(route_steps) <= route_limit:
                            selected_route = (
                                inserter_position,
                                direction,
                                route_steps,
                            )
                            break
                    if selected_route is not None:
                        break
                if selected_route is None:
                    raise MissionStrategyRequired(
                        f"no crossing-free lab route connects endpoint {endpoint.id}"
                    )
                inserter_position, direction, route_steps = selected_route
                underground_tunnels.update(
                    _underground_tunnel_occupancy(route_steps)
                )
                source_action = add_build(
                    "inserter",
                    inserter_position,
                    direction,
                    f"science-source:{item}",
                    f"science-source-{endpoint.id}",
                )
                source_inserters.append((inserter_position, endpoint.id))
                previous = source_action
                added_points: list[Position] = []
                for index, route_step in enumerate(route_steps[:-1]):
                    following = route_steps[index + 1]
                    point = route_step.position
                    normalized = Position(
                        math.floor(point.x) + 0.5,
                        math.floor(point.y) + 0.5,
                    )
                    previous = add_build(
                        route_step.entity,
                        normalized,
                        (
                            route_step.direction
                            if route_step.direction is not None
                            else _direction_between(
                                _position_tile(point),
                                _position_tile(following.position),
                            )
                        ),
                        f"science-route:{item}",
                        f"science-route-{endpoint.id}",
                        depends_on=(previous,),
                        belt_to_ground_type=(
                            route_step.belt_to_ground_type
                        ),
                    )
                    if route_step.entity == "transport-belt":
                        added_points.append(normalized)
                network_targets.extend(added_points)
                used_inputs.append(endpoint)

        for item in science_items:
            route_inputs(item, endpoint_groups[item])

        def is_powered(position: Position) -> bool:
            return any(
                abs(position.x - pole.x) <= supply_range
                and abs(position.y - pole.y) <= supply_range
                for pole in pole_positions
            )

        for inserter_position, endpoint_id in source_inserters:
            if is_powered(inserter_position):
                continue
            pole_candidate = None
            radius = max(1, math.floor(supply_range))
            for offset_x, offset_y in sorted(
                (
                    (offset_x, offset_y)
                    for offset_x in range(-radius, radius + 1)
                    for offset_y in range(-radius, radius + 1)
                ),
                key=lambda value: (
                    min(
                        _distance_squared(
                            pole,
                            inserter_position.offset(
                                value[0],
                                value[1],
                            ),
                        )
                        for pole in pole_positions
                    ),
                    value[0] * value[0] + value[1] * value[1],
                    value[1],
                    value[0],
                ),
            ):
                candidate = inserter_position.offset(offset_x, offset_y)
                tile = _position_tile(candidate)
                if (
                    tile not in blocked_world
                    and tile not in occupied
                    and tile not in belt_tiles
                ):
                    pole_candidate = candidate
                    break
            if pole_candidate is None:
                raise MissionStrategyRequired(
                    f"no power-pole position is open near endpoint {endpoint_id}"
                )
            nearest = min(
                pole_positions,
                key=lambda value: (
                    _distance_squared(value, pole_candidate),
                    value.y,
                    value.x,
                ),
            )
            connect_pole_chain(nearest, pole_candidate)

        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        contracts = [
            {
                "endpoint_id": endpoint.id,
                "item": endpoint.item,
                "rate_per_minute": endpoint.rate_per_minute,
                "position": endpoint.position.to_dict(),
            }
            for endpoint in used_inputs
        ]
        verification = VerificationSpec(
            "",
            0,
            0,
            warmup_ticks=0,
            window_ticks=0,
            deadline_ticks=0,
            domain="science-labs",
            contracts={
                "endpoints": contracts,
                "labs": [position.to_dict() for position in centers],
                "science_items": list(science_items),
            },
        )
        quote = {
            "materials": dict(required),
            "power_kw": lab_count * 60.0 + required["inserter"] * 13.0,
            "area_tiles": _area_for_previews(previews),
        }
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "A powered lab bank with dedicated science belts and a bounded "
                "registered-output fan-in."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every registered science output remains the approved input source.",
                "All labs and science inserters are connected to live power.",
                "Dedicated belts deliver every currently required science pack.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            planner_version=self.id,
            input_endpoints=tuple(used_inputs),
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=3,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _science_items(self) -> tuple[str, ...]:
        return tuple(
            str(value)
            for value in self.stage.verification.get("science_items", ())
            if str(value)
        )

    def _endpoints(self) -> tuple[InputEndpoint, ...]:
        return tuple(
            sorted(
                (
                    InputEndpoint.from_dict(value)
                    for value in self.snapshot.input_endpoints
                    if str(value.get("force", "")) == self.mission.spec.force
                    and str(value.get("surface", ""))
                    in self.mission.envelope.approved_surfaces
                ),
                key=lambda endpoint: (
                    endpoint.item,
                    endpoint.position.y,
                    endpoint.position.x,
                    endpoint.id,
                ),
            )
        )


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
        response = self.bridge.stage_mission(mission)
        canonical = MissionState.from_dict(
            dict(response.get("mission") or mission.to_dict())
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
        self.advance_mission(mission_id, reconsider=True)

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
            (
                value
                for value in mission.stages
                if value.id == mission.current_stage_id
            ),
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
        except (MissionEngineError, ResearchPlanError, MissingInputError, ValueError) as exc:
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
        sketch = self.strategist.plan_sketch(
            mission,
            stage,
            capabilities,
            technologies,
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
                        (
                            value
                            for value in previous_candidates
                            if value.supported
                        ),
                        None,
                    ),
                )
        if self.state_store:
            self.state_store.save_plan_sketch(sketch)
        snapshot = self._planning_snapshot(mission)
        catalog_payload = self.bridge.prototype_catalog(mission.spec.force)
        catalog = PrototypeCatalog.from_dict(catalog_payload)
        adapter = SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            snapshot,
            catalog,
            self.planner,
        )
        generic_adapter = GenericProductionCapabilityPlanner(
            mission,
            stage,
            snapshot,
            catalog,
            self.planner,
            catalog_payload,
        )
        registry = PlannerRegistry(
            (
                ObservationCapabilityPlanner(mission, stage, snapshot),
                MiningCapabilityPlanner(
                    mission,
                    stage,
                    snapshot,
                    catalog,
                ),
                ResearchTriggerCapabilityPlanner(
                    mission,
                    stage,
                    snapshot,
                    catalog,
                ),
                SmeltingCapabilityPlanner(
                    mission,
                    stage,
                    snapshot,
                    catalog,
                ),
                FluidChemistryCapabilityPlanner(
                    mission,
                    stage,
                    snapshot,
                    catalog,
                ),
                SulfuricElectronicsCapabilityPlanner(
                    mission,
                    stage,
                    snapshot,
                    catalog,
                ),
                WaterFedAssemblyCapabilityPlanner(
                    mission,
                    stage,
                    snapshot,
                    catalog,
                ),
                AdvancedOilComponentsCapabilityPlanner(
                    mission,
                    stage,
                    snapshot,
                    catalog,
                ),
                RocketPropellantCapabilityPlanner(
                    mission,
                    stage,
                    snapshot,
                    catalog,
                ),
                RocketConstructionCapabilityPlanner(
                    mission,
                    stage,
                    snapshot,
                    catalog,
                ),
                ScienceLabCapabilityPlanner(
                    mission,
                    stage,
                    snapshot,
                    catalog,
                ),
                RocketLaunchCapabilityPlanner(
                    mission,
                    stage,
                    snapshot,
                    catalog,
                ),
                RailOutpostCapabilityPlanner(
                    mission,
                    stage,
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
                    reason.startswith(domain_prefix)
                    and " is not " in reason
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
        plan = replace(
            plan,
            mission_quote={
                **plan.mission_quote,
                "strategy_id": selected.id,
                "capability_fingerprint": capabilities.fingerprint,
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
                                "nearby_entities": dict(
                                    player.nearby_entities
                                ),
                                "nearby_enemies": dict(
                                    player.nearby_enemies
                                ),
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
                        "input_endpoints": list(
                            snapshot.input_endpoints
                        ),
                        "fluid_endpoints": list(
                            snapshot.fluid_endpoints
                        ),
                        "site_context": dict(snapshot.site_context),
                    },
                    "reasons": list(reasons),
                },
            )
        )

    def _planning_snapshot(self, mission: MissionState) -> WorldSnapshot:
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
        survey_center = (
            player.position
            if player is not None
            else Position(0, 0)
        )
        survey_radius = 256
        zone = next(
            (
                value
                for value in mission.envelope.expansion_zones
                if str(value.get("surface", surface)) == surface
            ),
            None,
        )
        if zone is not None:
            bounds = dict(zone.get("area") or zone)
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
        inputs_reader = getattr(self.bridge, "inputs", None)
        fluid_inputs_reader = getattr(self.bridge, "fluid_inputs", None)
        site_reader = getattr(self.bridge, "site_context", None)
        endpoints = (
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


def _select_strategy_candidate(
    candidates: Iterable[StrategyCandidate],
    previous: StrategyCandidate | None,
    *,
    reconsider: bool,
) -> StrategyCandidate | None:
    supported = [candidate for candidate in candidates if candidate.supported]
    if not supported:
        return None
    best = supported[0]
    if previous is None:
        return best
    refreshed = next(
        (
            candidate
            for candidate in supported
            if candidate.planner_id == previous.planner_id
        ),
        None,
    )
    if refreshed is None:
        return best
    if not reconsider or best.planner_id == refreshed.planner_id:
        return refreshed
    return best if should_replan(previous, best) else refreshed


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


def _preview_area(plan: PlanRevision) -> float:
    positions = [
        Position.from_dict(preview.get("position"))
        for preview in plan.entity_previews
        if preview.get("position")
    ]
    if not positions:
        return 0.0
    return (
        max(position.x for position in positions)
        - min(position.x for position in positions)
        + 1
    ) * (
        max(position.y for position in positions)
        - min(position.y for position in positions)
        + 1
    )


def _area_for_previews(previews: Iterable[dict[str, Any]]) -> float:
    positions = [
        Position.from_dict(preview.get("position"))
        for preview in previews
        if preview.get("position")
    ]
    if not positions:
        return 0.0
    return (
        max(position.x for position in positions)
        - min(position.x for position in positions)
        + 1
    ) * (
        max(position.y for position in positions)
        - min(position.y for position in positions)
        + 1
    )


def _site_blocked_tiles(
    context: dict[str, Any],
    *,
    padding: int = 0,
) -> set[tuple[int, int]]:
    blocked: set[tuple[int, int]] = set()
    for value in (
        *context.get("blockers", []),
        *context.get("power_poles", []),
    ):
        position = Position.from_dict(value.get("position"))
        box = value.get("bounding_box") or {}
        left_top = box.get("left_top") or box.get("left-top")
        right_bottom = box.get("right_bottom") or box.get("right-bottom")
        if not isinstance(left_top, dict) or not isinstance(
            right_bottom,
            dict,
        ):
            center_x, center_y = _position_tile(position)
            blocked.update(
                (x, y)
                for x in range(center_x - padding, center_x + padding + 1)
                for y in range(center_y - padding, center_y + padding + 1)
            )
            continue
        minimum_x = math.floor(float(left_top.get("x", position.x))) - padding
        minimum_y = math.floor(float(left_top.get("y", position.y))) - padding
        maximum_x = (
            math.ceil(float(right_bottom.get("x", position.x))) - 1 + padding
        )
        maximum_y = (
            math.ceil(float(right_bottom.get("y", position.y))) - 1 + padding
        )
        blocked.update(
            (x, y)
            for x in range(minimum_x, maximum_x + 1)
            for y in range(minimum_y, maximum_y + 1)
        )
    return blocked


def _site_water_tiles(context: dict[str, Any]) -> set[tuple[int, int]]:
    rows = context.get("water_rows")
    if rows is not None:
        if not bool(context.get("water_coverage_complete", False)):
            raise MissionStrategyRequired(
                "the bounded water survey was truncated; inspect a smaller "
                "site before compiling fluid routes"
            )
        tiles: set[tuple[int, int]] = set()
        for row in rows:
            y = math.floor(float(row.get("y", 0)))
            start_x = math.floor(float(row.get("start_x", 0)))
            end_x = math.floor(float(row.get("end_x", start_x)))
            if end_x < start_x or end_x - start_x > 1024:
                raise MissionStrategyRequired(
                    "the bounded water survey contains an invalid row"
                )
            tiles.update((x, y) for x in range(start_x, end_x + 1))
        return tiles
    return {
        (
            math.floor(float(value.get("x", 0))),
            math.floor(float(value.get("y", 0))),
        )
        for value in context.get("water_samples", [])
    }


def _position_tile(position: Position) -> tuple[int, int]:
    return math.floor(position.x), math.floor(position.y)


def _distance_squared(left: Position, right: Position) -> float:
    return (left.x - right.x) ** 2 + (left.y - right.y) ** 2


def _position_in_zone(position: Position, zone: dict[str, Any]) -> bool:
    bounds = dict(zone.get("area") or zone)
    try:
        return (
            float(bounds["left_top_x"]) <= position.x
            <= float(bounds["right_bottom_x"])
            and float(bounds["left_top_y"]) <= position.y
            <= float(bounds["right_bottom_y"])
        )
    except (KeyError, TypeError, ValueError):
        return False


def _wire_chain_points(
    source: Position,
    destination: Position,
    forbidden: set[tuple[int, int]],
    wire_distance: float,
) -> tuple[Position, ...]:
    destination_tile = _position_tile(destination)
    if destination_tile in forbidden:
        return ()
    current = Position(
        math.floor(source.x) + 0.5,
        math.floor(source.y) + 0.5,
    )
    destination = Position(
        destination_tile[0] + 0.5,
        destination_tile[1] + 0.5,
    )
    result: list[Position] = []
    visited = {_position_tile(current)}
    jump = max(1, math.floor(wire_distance - 0.5))
    for _ in range(512):
        if math.sqrt(_distance_squared(current, destination)) <= wire_distance:
            result.append(destination)
            return tuple(result)
        current_distance = math.sqrt(
            _distance_squared(current, destination)
        )
        candidates = []
        current_tile = _position_tile(current)
        for offset_x in range(-jump, jump + 1):
            for offset_y in range(-jump, jump + 1):
                if offset_x == 0 and offset_y == 0:
                    continue
                candidate_tile = (
                    current_tile[0] + offset_x,
                    current_tile[1] + offset_y,
                )
                if (
                    candidate_tile in forbidden
                    or candidate_tile in visited
                ):
                    continue
                candidate = Position(
                    candidate_tile[0] + 0.5,
                    candidate_tile[1] + 0.5,
                )
                hop_distance = math.sqrt(
                    _distance_squared(current, candidate)
                )
                if hop_distance > wire_distance:
                    continue
                remaining = math.sqrt(
                    _distance_squared(candidate, destination)
                )
                if remaining >= current_distance - 0.25:
                    continue
                candidates.append(
                    (
                        remaining,
                        -hop_distance,
                        candidate.y,
                        candidate.x,
                        candidate,
                    )
                )
        if not candidates:
            return ()
        current = min(candidates)[-1]
        result.append(current)
        visited.add(_position_tile(current))
    return ()
