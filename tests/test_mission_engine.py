import math
import unittest
from dataclasses import replace

from factorio_companion.adapters.mission_coordinator import (
    MissionCoordinator as MissionEngine,
)
from factorio_companion.adapters.mission_services import (
    PreparePlanningSnapshot,
)
from factorio_companion.capabilities.advanced_oil import (
    AdvancedOilComponentsCapabilityPlanner,
)
from factorio_companion.capabilities.fish import FishGatheringCapabilityPlanner
from factorio_companion.capabilities.fluid_chemistry import (
    FluidChemistryCapabilityPlanner,
)
from factorio_companion.capabilities.mining import MiningCapabilityPlanner
from factorio_companion.capabilities.observation import ObservationCapabilityPlanner
from factorio_companion.capabilities.rocket_construction import (
    RocketConstructionCapabilityPlanner,
)
from factorio_companion.capabilities.rocket_launch import RocketLaunchCapabilityPlanner
from factorio_companion.capabilities.science_labs import ScienceLabCapabilityPlanner
from factorio_companion.capabilities.site_support import (
    approved_surface_zone,
    bind_explicit_power_connections,
    bounded_outside_corridor_path,
    mission_zone_boundary_tiles,
    planned_natural_clearances,
    resource_patch_blockers,
    site_transport_discharge_tiles,
)
from factorio_companion.capabilities.smelting import SmeltingCapabilityPlanner
from factorio_companion.capabilities.smelting_policy import input_requirements
from factorio_companion.capabilities.solid_assembly import (
    SolidAssemblyCapabilityPlanner,
)
from factorio_companion.capabilities.uranium import UraniumProcessingCapabilityPlanner
from factorio_companion.capabilities.water_assembly import (
    WaterFedAssemblyCapabilityPlanner,
)
from factorio_companion.contracts.errors import (
    MissionStrategyRequired,
    TopologyValidationError,
)
from factorio_companion.copilot_models import (
    CapabilitySnapshot,
    FluidEndpoint,
    GoalSpec,
    InputEndpoint,
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
    MissionStatus,
    PlanAction,
    PlanRevision,
    PlanSketch,
    ProductionBlock,
    RiskAssessment,
    StrategyCandidate,
    TechnologySpec,
    ValidationIssue,
    WorkPackage,
)
from factorio_companion.mission_blueprint import MissionBlueprintCompiler
from factorio_companion.mission_planner import select_strategy_candidate
from factorio_companion.mission_strategy import RuleBasedMissionStrategist
from factorio_companion.models import (
    BridgeEvent,
    PlayerSnapshot,
    Position,
    WorldSnapshot,
)
from factorio_companion.procedural_planner import (
    Direction,
    ProceduralPlanner,
    PrototypeCatalog,
)
from factorio_companion.reasoners import ReasonerDecision, RuleBasedReasoner


def capability() -> CapabilitySnapshot:
    return CapabilitySnapshot.create(
        "player",
        10,
        recipes=["automation-science-pack"],
        machines=["assembling-machine-2"],
        entities=[
            "assembling-machine-2",
            "transport-belt",
            "fast-inserter",
            "medium-electric-pole",
            "steel-chest",
        ],
        surfaces=["nauvis"],
        technologies=["automation"],
    )


def snapshot() -> WorldSnapshot:
    return WorldSnapshot(
        10,
        [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
        surfaces=["nauvis"],
    )


class FakeMissionBridge:
    def __init__(self):
        self.capability = capability()
        self.technology_list = [
            TechnologySpec("automation", True, True),
            TechnologySpec(
                "rocket-silo",
                False,
                True,
                prerequisites=("automation",),
                science_ingredients={"automation-science-pack": 1},
                unit_count=100,
            ),
        ]
        self.mission_store = {}
        self.messages = []
        self.queued = []
        self.staged_plans = []

    def capabilities(self, force="player"):
        return self.capability

    def technologies(self, force="player", page_size=100):
        return list(self.technology_list)

    def prototype_catalog(self, force="player"):
        return {
            "items": [
                {"name": "transport-belt", "stack_size": 100},
                {"name": "assembling-machine-2", "stack_size": 50},
            ]
        }

    def stage_mission(
        self,
        mission,
        research_plans=(),
        *,
        catalog_profile=None,
        module_templates=(),
    ):
        stored = MissionState.from_dict(
            {
                **mission.to_dict(),
                "status": "awaiting_approval",
            }
        )
        self.mission_store[stored.spec.id] = stored
        return {"ok": True, "status": "awaiting_approval", "mission": stored.to_dict()}

    def missions(self, **_):
        return list(self.mission_store.values())

    def mission_step(self, mission_id):
        return {"ok": True, "mission": self.mission_store[mission_id].to_dict()}

    def queue_research(self, mission_id, stage_id, plan, capability_fingerprint):
        self.queued.append((mission_id, stage_id, plan, capability_fingerprint))
        mission = self.mission_store[mission_id]
        self.mission_store[mission_id] = MissionState.from_dict(
            {**mission.to_dict(), "status": "active"}
        )
        return {"ok": True, "status": "queued"}

    def snapshot(self):
        return snapshot()

    def validate_plan(self, plan):
        return {"ok": True, "status": "valid"}

    def stage_plan(self, plan):
        self.staged_plans.append(plan)
        return {"ok": True, "status": "approved"}

    def say(self, message, player_index=None, idempotency_key=""):
        self.messages.append((player_index, message, idempotency_key))
        return {"ok": True}


class StubProceduralPlanner:
    def plan(self, goal, world, catalog=None):
        return PlanRevision(
            "temporary-plan",
            1,
            goal,
            goal.title,
            "Compiled solid layout.",
            (
                PlanAction(
                    "build-machine",
                    "build",
                    "Build assembler.",
                    {
                        "entity": "assembling-machine-2",
                        "item": "assembling-machine-2",
                        "recipe": "automation-science-pack",
                        "position": {"x": 16.5, "y": 0.5},
                    },
                ),
            ),
            entity_previews=(
                {
                    "name": "assembling-machine-2",
                    "position": {"x": 16.5, "y": 0.5},
                },
            ),
            required_items={"assembling-machine-2": 1},
            risk=RiskAssessment(),
            anchor=Position(16, 0),
            expected_metrics={"estimated_power_kw": 150},
            revision_schema=6,
        )


class MissionEngineTests(unittest.TestCase):
    def testsite_transport_discharge_tiles_follow_existing_belt_direction(self):
        context = {
            "blockers": [
                {
                    "name": "transport-belt",
                    "type": "transport-belt",
                    "position": {"x": 10.5, "y": 20.5},
                    "direction": Direction.WEST,
                },
                {
                    "name": "splitter",
                    "type": "splitter",
                    "position": {"x": 30, "y": 40.5},
                    "direction": Direction.SOUTH,
                    "bounding_box": {
                        "left_top": {"x": 29, "y": 40},
                        "right_bottom": {"x": 31, "y": 41},
                    },
                },
                {
                    "name": "legacy-belt",
                    "type": "transport-belt",
                    "position": {"x": 50.5, "y": 60.5},
                },
                {
                    "name": "steel-chest",
                    "type": "container",
                    "position": {"x": 70.5, "y": 80.5},
                },
            ]
        }

        discharge = site_transport_discharge_tiles(context)

        self.assertIn((9, 20), discharge)
        self.assertIn((29, 41), discharge)
        self.assertIn((30, 41), discharge)
        self.assertTrue(
            {
                (49, 60),
                (51, 60),
                (50, 59),
                (50, 61),
            }.issubset(discharge)
        )
        self.assertNotIn((70, 79), discharge)

    def testresource_patch_blockers_preserve_surveyed_expansion_space(self):
        blockers = resource_patch_blockers(
            {
                "input_endpoints": [
                    {
                        "item": "iron-ore",
                        "position": {"x": -130.5, "y": -700.5},
                    }
                ],
                "resource_patch_clusters": [
                    {
                        "name": "iron-ore",
                        "bounding_box": {
                            "left_top_x": -237.5,
                            "left_top_y": -764.5,
                            "right_bottom_x": -142.5,
                            "right_bottom_y": -694.5,
                        },
                    },
                    {
                        "name": "invalid",
                        "bounding_box": {},
                    },
                ]
            }
        )

        self.assertEqual(
            blockers,
            [
                {
                    "name": "iron-ore",
                    "type": "resource",
                    "position": {"x": -190.0, "y": -729.5},
                    "bounding_box": {
                        "left_top": {"x": -241, "y": -768},
                        "right_bottom": {"x": -139, "y": -691},
                    },
                }
            ],
        )

    def testresource_patch_blockers_reserve_service_margin_for_untouched_patch(self):
        blockers = resource_patch_blockers(
            {
                "resource_patch_clusters": [
                    {
                        "name": "iron-ore",
                        "bounding_box": {
                            "left_top_x": -237.5,
                            "left_top_y": -764.5,
                            "right_bottom_x": -142.5,
                            "right_bottom_y": -694.5,
                        },
                    }
                ]
            }
        )

        self.assertEqual(
            blockers,
            [
                {
                    "name": "iron-ore",
                    "type": "resource",
                    "position": {"x": -190.0, "y": -729.5},
                    "bounding_box": {
                        "left_top": {"x": -254, "y": -781},
                        "right_bottom": {"x": -126, "y": -678},
                    },
                }
            ],
        )

    def test_stocked_batch_supply_compiles_as_observation(self):
        spec = MissionSpec(
            "mission-stocked-supply",
            "Maintain lab stock.",
            "Maintain lab stock",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
        )
        stage = MissionStage(
            "lab-supply",
            spec.id,
            1,
            "construction",
            "Maintain lab stock.",
            verification={
                "domain": "solid-assembly",
                "target_item": "lab",
                "target_rate_per_minute": 6,
                "register_supply": True,
                "batch_production": True,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        world = replace(
            snapshot(),
            supply_chests={
                "player": [
                    {
                        "surface": "nauvis",
                        "inventory": {"lab": 20},
                    }
                ]
            },
        )

        class StockBridge(FakeMissionBridge):
            def snapshot(self):
                return world

        sketch = PlanSketch(
            "lab-sketch",
            spec.id,
            stage.id,
            stage.objective,
            ("nauvis",),
            strategy_preferences={"domain": "solid-assembly"},
            sketch_schema=2,
        )
        selected = MissionEngine(
            StockBridge()
        )._prefer_existing_supply_stock(mission, stage, sketch)
        self.assertEqual(
            selected.strategy_preferences["domain"],
            "supply-stock",
        )
        self.assertEqual(selected.strategy_preferences["minimum_count"], 6)
        self.assertEqual(selected.blocks, ())

        adapter = ObservationCapabilityPlanner(mission, stage, world)
        self.assertEqual(adapter.supports(selected, capability()), (True, ()))
        plan = adapter.compile(selected, capability())
        self.assertEqual(plan.actions, ())
        self.assertEqual(plan.verification.domain, "supply-stock")
        self.assertEqual(
            plan.verification.contracts,
            {"item": "lab", "minimum_count": 6},
        )

    def test_fish_gathering_compiles_physical_registered_input(self):
        spec = MissionSpec(
            "mission-fish",
            "Gather fish.",
            "Gather fish",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
            allowed_actions=(
                "construction",
                "configuration",
                "gathering",
            ),
        )
        stage = MissionStage(
            "gather-fish",
            spec.id,
            1,
            "construction",
            "Gather one fish.",
            verification={
                "domain": "fish-gathering",
                "target_item": "raw-fish",
                "amount": 1,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            recipes=(),
            machines=(),
            entities=("steel-chest",),
            surfaces=("nauvis",),
            technologies=(),
        )
        world = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            surfaces=["nauvis"],
            site_context={
                "gatherables": [
                    {
                        "id": "fish:8.500:0.500",
                        "name": "fish",
                        "unit_number": 42,
                        "position": {"x": 8.5, "y": 0.5},
                        "item": "raw-fish",
                        "shore_candidates": [
                            {
                                "chest_name": "steel-chest",
                                "position": {"x": 5.5, "y": 0.5},
                                "egress_direction": Direction.WEST,
                                "egress_inserter_position": {
                                    "x": 4.5,
                                    "y": 0.5,
                                },
                                "egress_belt_position": {
                                    "x": 3.5,
                                    "y": 0.5,
                                },
                            }
                        ],
                    }
                ]
            },
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [
                    {"name": "raw-fish", "stack_size": 100},
                    {"name": "steel-chest", "stack_size": 50},
                ],
                "entities": [
                    {
                        "name": "steel-chest",
                        "item": "steel-chest",
                        "type": "container",
                    }
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )
        planner = FishGatheringCapabilityPlanner(
            mission,
            stage,
            world,
            catalog,
        )

        self.assertEqual(planner.supports(sketch, capabilities), (True, ()))
        plan = planner.compile(sketch, capabilities)

        self.assertEqual(
            [action.type for action in plan.actions],
            ["build", "gather_resource", "register_input"],
        )
        self.assertEqual(plan.actions[1].depends_on, (plan.actions[0].id,))
        self.assertEqual(plan.actions[2].depends_on, (plan.actions[1].id,))
        self.assertEqual(
            plan.actions[1].payload["gatherable_unit_number"],
            42,
        )
        self.assertEqual(
            plan.verification.contracts["endpoint_id"],
            plan.actions[2].payload["endpoint_id"],
        )
        self.assertEqual(
            plan.work_packages[0].action_ids,
            tuple(action.id for action in plan.actions),
        )

    def test_unrelated_advanced_oil_planner_rejects_before_contract_checks(self):
        sketch = PlanSketch(
            "mining-sketch",
            "mission",
            "mining-stage",
            "Mine starter ore.",
            ("nauvis",),
            strategy_preferences={"domain": "mining"},
        )
        planner = AdvancedOilComponentsCapabilityPlanner.__new__(
            AdvancedOilComponentsCapabilityPlanner
        )

        supported, reasons = planner.supports(sketch, capability())

        self.assertFalse(supported)
        self.assertEqual(reasons, ("domain mining is not advanced oil components",))

    def test_outside_corridor_router_searches_both_sides(self):
        path = bounded_outside_corridor_path(
            Position(0, 0),
            Position(10, 10),
            {
                (-1, 0),
                (0, -1),
                (0, 1),
            },
            100,
        )

        self.assertTrue(path)
        self.assertEqual(path[1], Position(1, 0))
        self.assertEqual(path[-1], Position(10, 10))

    def test_mission_zone_boundary_is_closed_outside_the_grant(self):
        boundary = mission_zone_boundary_tiles(
            {
                "left_top_x": -2,
                "left_top_y": -1,
                "right_bottom_x": 3,
                "right_bottom_y": 2,
            }
        )

        self.assertEqual(
            boundary,
            {
                *((x, -2) for x in range(-3, 4)),
                *((x, 2) for x in range(-3, 4)),
                *((-3, y) for y in range(-1, 2)),
                *((3, y) for y in range(-1, 2)),
            },
        )
        self.assertNotIn((0, 0), boundary)

    def test_approved_surface_zone_selects_by_surface(self):
        spec = MissionSpec("zone-mission", "Build.", "Zone", 1, "player")
        mission = MissionState(
            spec,
            MissionEnvelope(
                spec.id,
                1,
                "player",
                ("nauvis",),
                (
                    {"surface": "orbit", "area": {"left_top_x": 10}},
                    {
                        "surface": "nauvis",
                        "area": {
                            "left_top_x": -4,
                            "left_top_y": -3,
                            "right_bottom_x": 8,
                            "right_bottom_y": 9,
                        },
                    },
                ),
            ),
            (),
        )

        zone = approved_surface_zone(mission, "nauvis")

        self.assertEqual(zone["left_top_x"], -4)
        with self.assertRaises(MissionStrategyRequired):
            approved_surface_zone(mission, "vulcanus")

    def test_power_actions_bind_sparse_approved_copper_parents(self):
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [
                    {"name": "medium-electric-pole", "stack_size": 50},
                ],
                "entities": [
                    {
                        "name": "medium-electric-pole",
                        "item": "medium-electric-pole",
                        "type": "electric-pole",
                        "max_wire_distance": 9,
                        "supply_area_distance": 3.5,
                    },
                ],
            }
        )
        first = PlanAction(
            "pole-1",
            "build",
            "Build first pole.",
            {
                "entity": "medium-electric-pole",
                "item": "medium-electric-pole",
                "position": {"x": 8.5, "y": 0.5},
            },
        )
        second = PlanAction(
            "pole-2",
            "build",
            "Build second pole.",
            {
                "entity": "medium-electric-pole",
                "item": "medium-electric-pole",
                "position": {"x": 16.5, "y": 0.5},
            },
            depends_on=(first.id,),
        )
        third = PlanAction(
            "pole-3",
            "build",
            "Build third pole from an explicit BlueprintIR parent.",
            {
                "entity": "medium-electric-pole",
                "item": "medium-electric-pole",
                "position": {"x": 24.5, "y": 0.5},
                "power_parent_position": second.payload["position"],
                "power_parent_entity": "medium-electric-pole",
            },
        )
        local_service = PlanAction(
            "pole-local-service",
            "build",
            "Build an unwired local service pole.",
            {
                "entity": "medium-electric-pole",
                "item": "medium-electric-pole",
                "position": {"x": 24.5, "y": 8.5},
            },
        )
        plan = PlanRevision(
            "power-plan",
            1,
            GoalSpec(
                "power-goal",
                "Power the line.",
                "Power",
                1,
                "player",
                "nauvis",
            ),
            "Powered line",
            "Build an explicitly wired pole line.",
            (first, second, third, local_service),
            work_packages=(
                WorkPackage(
                    "package-1",
                    (
                        local_service.id,
                        third.id,
                        second.id,
                        first.id,
                    ),
                    {"medium-electric-pole": 4},
                    (
                        (
                            local_service.id,
                            third.id,
                            second.id,
                            first.id,
                        ),
                    ),
                ),
            ),
        )

        bound = bind_explicit_power_connections(
            plan,
            catalog,
            {
                "power_producers": [{"electric_network_id": 2}],
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": 0.5, "y": 0.5},
                        "electric_network_id": 2,
                        "copper_connection_count": 5,
                    },
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": 1.5, "y": 0.5},
                        "electric_network_id": 2,
                        "copper_connection_count": 1,
                    },
                ],
            },
        )

        self.assertNotEqual(bound.revision_hash, plan.revision_hash)
        self.assertEqual(
            bound.actions[0].payload["power_parent_position"],
            {"x": 1.5, "y": 0.5},
        )
        self.assertEqual(
            bound.actions[1].payload["power_parent_action_id"],
            first.id,
        )
        self.assertEqual(
            bound.actions[1].payload["power_parent_position"],
            first.payload["position"],
        )
        self.assertEqual(
            bound.actions[2].payload["power_parent_action_id"],
            second.id,
        )
        self.assertIn(second.id, bound.actions[2].depends_on)
        self.assertEqual(
            bound.work_packages[0].action_ids,
            (
                first.id,
                second.id,
                third.id,
                local_service.id,
            ),
        )
        self.assertEqual(
            bound.work_packages[0].supply_batches,
            (
                (
                    first.id,
                    second.id,
                    third.id,
                    local_service.id,
                ),
            ),
        )
        self.assertEqual(
            bound.actions[3].payload["power_parent_action_id"],
            third.id,
        )

    def test_power_tree_is_owned_by_one_package_without_a_wait_cycle(self):
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [
                    {"name": "medium-electric-pole", "stack_size": 50},
                ],
                "entities": [
                    {
                        "name": "medium-electric-pole",
                        "item": "medium-electric-pole",
                        "type": "electric-pole",
                        "max_wire_distance": 9,
                        "supply_area_distance": 3.5,
                    },
                ],
            }
        )
        root = PlanAction(
            "root-pole",
            "build",
            "Build root pole.",
            {
                "entity": "medium-electric-pole",
                "item": "medium-electric-pole",
                "position": {"x": 8.5, "y": 0.5},
            },
        )
        trunk = PlanAction(
            "trunk-pole",
            "build",
            "Build trunk pole.",
            {
                "entity": "medium-electric-pole",
                "item": "medium-electric-pole",
                "position": {"x": 16.5, "y": 0.5},
            },
            depends_on=(root.id,),
        )
        service = PlanAction(
            "service-pole",
            "build",
            "Build local service pole.",
            {
                "entity": "medium-electric-pole",
                "item": "medium-electric-pole",
                "position": {"x": 16.5, "y": 8.5},
                "power_parent_position": trunk.payload["position"],
            },
        )
        package_one_work = PlanAction(
            "package-one-work",
            "set_recipe",
            "Configure package one.",
        )
        package_two_work = PlanAction(
            "package-two-work",
            "set_recipe",
            "Configure package two.",
        )
        plan = PlanRevision(
            "split-power-plan",
            1,
            GoalSpec(
                "split-power-goal",
                "Power both packages.",
                "Power both packages",
                1,
                "player",
                "nauvis",
            ),
            "Split power",
            "Bind one power tree across two work regions.",
            (
                root,
                trunk,
                service,
                package_one_work,
                package_two_work,
            ),
            work_packages=(
                WorkPackage(
                    "package-1",
                    (root.id, package_one_work.id),
                    {"medium-electric-pole": 1},
                    ((root.id, package_one_work.id),),
                ),
                WorkPackage(
                    "package-2",
                    (
                        service.id,
                        trunk.id,
                        package_two_work.id,
                    ),
                    {"medium-electric-pole": 2},
                    (
                        (
                            service.id,
                            trunk.id,
                            package_two_work.id,
                        ),
                    ),
                ),
            ),
        )

        bound = bind_explicit_power_connections(
            plan,
            catalog,
            {
                "power_producers": [{"electric_network_id": 2}],
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": 0.5, "y": 0.5},
                        "electric_network_id": 2,
                        "copper_connection_count": 1,
                    },
                ],
            },
        )

        package_by_action = {
            action_id: package.id
            for package in bound.work_packages
            for action_id in package.action_ids
        }
        self.assertEqual(
            {
                package_by_action[action.id]
                for action in (root, trunk, service)
            },
            {"package-2"},
        )
        self.assertEqual(
            package_by_action[package_one_work.id],
            "package-1",
        )
        self.assertEqual(
            package_by_action[package_two_work.id],
            "package-2",
        )

    def test_schema_two_topology_gets_at_most_three_repairs(self):
        class RepairStrategist:
            def __init__(self):
                self.repairs = []

            def plan_sketch(self, mission, stage, capabilities, technologies):
                return PlanSketch(
                    "draft-0",
                    mission.spec.id,
                    stage.id,
                    stage.objective,
                    ("nauvis",),
                    sketch_schema=2,
                )

            def repair_plan_sketch(
                self,
                mission,
                stage,
                capabilities,
                technologies,
                previous,
                issues,
                attempt,
            ):
                self.repairs.append((attempt, issues[0].code))
                return replace(previous, id=f"draft-{attempt}")

        class RejectingEngine(MissionEngine):
            def __post_init__(self):
                self.attempts = 0

            def _compile_construction_once(self, *args, **kwargs):
                self.attempts += 1
                raise TopologyValidationError(
                    (
                        ValidationIssue(
                            "route_blocked",
                            "The selected logistics route is blocked.",
                            repair_options=("revise_logistics",),
                        ),
                    )
                )

        strategist = RepairStrategist()
        engine = RejectingEngine(
            bridge=FakeMissionBridge(),
            strategist=strategist,
        )
        engine.attempts = 0
        spec = MissionSpec(
            "repair-mission",
            "Build a production chain.",
            "Production chain",
            1,
            "player",
        )
        stage = MissionStage(
            "production",
            spec.id,
            1,
            "construction",
            "Build a production chain.",
        )
        mission = MissionState(
            spec,
            MissionEnvelope(
                spec.id,
                1,
                "player",
                ("nauvis",),
                ({"id": "zone", "surface": "nauvis"},),
            ),
            (stage,),
        )
        with self.assertRaises(TopologyValidationError):
            engine._compile_construction(
                mission,
                stage,
                capability(),
                (),
            )
        self.assertEqual(engine.attempts, 4)
        self.assertEqual(
            strategist.repairs,
            [
                (1, "route_blocked"),
                (2, "route_blocked"),
                (3, "route_blocked"),
            ],
        )

    def test_planning_snapshot_surveys_the_approved_zone_center(self):
        class SurveyBridge(FakeMissionBridge):
            def __init__(self):
                super().__init__()
                self.survey = None

            def inputs(self, force, surface, player_index):
                return []

            def site_context(self, surface, force, center, radius):
                self.survey = (surface, force, center, radius)
                return {"blockers": []}

        bridge = SurveyBridge()
        spec = MissionSpec(
            "survey-mission",
            "Survey the approved area.",
            "Survey",
            1,
            "player",
        )
        mission = MissionState(
            spec,
            MissionEnvelope(
                spec.id,
                1,
                "player",
                ("nauvis",),
                (
                    {
                        "id": "offset-zone",
                        "surface": "nauvis",
                        "left_top_x": -128,
                        "left_top_y": -256,
                        "right_bottom_x": 384,
                        "right_bottom_y": 256,
                    },
                ),
            ),
        )
        planned = PreparePlanningSnapshot(bridge, ProceduralPlanner()).execute(mission)
        self.assertEqual(
            bridge.survey,
            (
                "nauvis",
                "player",
                {"x": 128.0, "y": 0.0},
                256,
            ),
        )

        self.assertEqual(planned.site_context, {"blockers": []})

    def test_planning_snapshot_recenters_on_live_material_sources(self):
        class SurveyBridge(FakeMissionBridge):
            def __init__(self):
                super().__init__()
                self.survey = None

            def inputs(self, force, surface, player_index):
                return [
                    InputEndpoint(
                        "iron-bank",
                        "iron-plate",
                        120,
                        101,
                        Position(-120, -192),
                        Direction.EAST,
                        force,
                        surface,
                        player_index,
                    )
                ]

            def site_context(self, surface, force, center, radius):
                self.survey = (surface, force, center, radius)
                return {
                    "center": center,
                    "radius": radius,
                    "blockers": [],
                }

        bridge = SurveyBridge()
        spec = MissionSpec(
            "source-survey",
            "Build gears.",
            "Gear production",
            1,
            "player",
            constraints={"planning_center": {"x": 0, "y": -512}},
        )
        stage = MissionStage(
            "gear-stage",
            spec.id,
            1,
            "construction",
            "Produce gears.",
            verification={
                "domain": "solid-assembly",
                "target_item": "iron-gear-wheel",
                "target_rate_per_minute": 60,
            },
        )
        mission = MissionState(
            spec,
            MissionEnvelope(
                spec.id,
                1,
                "player",
                ("nauvis",),
                (
                    {
                        "id": "large-zone",
                        "surface": "nauvis",
                        "left_top_x": -1024,
                        "left_top_y": -2560,
                        "right_bottom_x": 1024,
                        "right_bottom_y": 512,
                    },
                ),
            ),
            (stage,),
        )
        sketch = PlanSketch(
            "gear-sketch",
            spec.id,
            stage.id,
            stage.objective,
            surfaces=("nauvis",),
            strategy_preferences={
                "domain": "solid-assembly",
                "target_item": "iron-gear-wheel",
                "target_rate_per_minute": 60,
            },
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "iron-gear-wheel",
                        "energy": 0.5,
                        "categories": ["crafting"],
                        "ingredients": [
                            {"name": "iron-plate", "amount": 2},
                        ],
                        "products": [
                            {"name": "iron-gear-wheel", "amount": 1},
                        ],
                    }
                ],
                "machines": [
                    {
                        "name": "assembling-machine-2",
                        "item": "assembling-machine-2",
                        "crafting_speed": 0.75,
                        "categories": ["crafting"],
                    }
                ],
            }
        )

        PreparePlanningSnapshot(bridge, ProceduralPlanner()).execute(
            mission,
            sketch=sketch,
            catalog=catalog,
        )

        self.assertEqual(
            bridge.survey,
            (
                "nauvis",
                "player",
                {"x": -64, "y": -192},
                256,
            ),
        )

        legacy_mission = replace(
            mission,
            spec=replace(
                spec,
                constraints={
                    **spec.constraints,
                    "mission_kind": "legacy_catalog_campaign",
                },
            ),
        )
        PreparePlanningSnapshot(bridge, ProceduralPlanner()).execute(
            legacy_mission,
            sketch=sketch,
            catalog=catalog,
        )

        self.assertEqual(
            bridge.survey,
            (
                "nauvis",
                "player",
                {"x": 224, "y": -544},
                384,
            ),
        )

    def test_legacy_mining_snapshot_includes_collector_routing_margin(self):
        class SurveyBridge(FakeMissionBridge):
            def __init__(self):
                super().__init__()
                self.survey = None

            def inputs(self, force, surface, player_index):
                return []

            def site_context(self, surface, force, center, radius):
                self.survey = (surface, force, center, radius)
                return {"center": center, "radius": radius, "blockers": []}

        bridge = SurveyBridge()
        spec = MissionSpec(
            "mining-survey",
            "Expand mining.",
            "Mining",
            1,
            "player",
            constraints={
                "planning_center": {"x": 0, "y": -512},
                "mission_kind": "legacy_catalog_campaign",
            },
        )
        stage = MissionStage(
            "capacity-mining",
            spec.id,
            1,
            "construction",
            "Expand mining.",
            verification={
                "domain": "mining",
                "output_rates": {"iron-ore": 3300},
            },
        )
        mission = MissionState(
            spec,
            MissionEnvelope(
                spec.id,
                1,
                "player",
                ("nauvis",),
                (
                    {
                        "id": "large-zone",
                        "surface": "nauvis",
                        "left_top_x": -1024,
                        "left_top_y": -2560,
                        "right_bottom_x": 1024,
                        "right_bottom_y": 512,
                    },
                ),
            ),
            (stage,),
        )
        sketch = PlanSketch(
            "mining-sketch",
            spec.id,
            stage.id,
            stage.objective,
            surfaces=("nauvis",),
            strategy_preferences={"domain": "mining"},
        )

        PreparePlanningSnapshot(bridge, ProceduralPlanner()).execute(
            mission,
            sketch=sketch,
            catalog=PrototypeCatalog.from_dict({}),
        )

        self.assertEqual(
            bridge.survey,
            (
                "nauvis",
                "player",
                {"x": 0.0, "y": -512.0},
                384,
            ),
        )

    def test_legacy_rail_snapshot_surveys_the_reserved_remote_window(self):
        class SurveyBridge(FakeMissionBridge):
            def __init__(self):
                super().__init__()
                self.survey = None

            def inputs(self, force, surface, player_index):
                return []

            def site_context(self, surface, force, center, radius):
                self.survey = (surface, force, center, radius)
                return {"center": center, "radius": radius, "blockers": []}

        bridge = SurveyBridge()
        spec = MissionSpec(
            "rail-survey",
            "Establish remote ore rail service.",
            "Remote rail",
            1,
            "player",
            constraints={
                "planning_center": {"x": 0, "y": -512},
                "mission_kind": "legacy_catalog_campaign",
            },
        )
        stage = MissionStage(
            "remote-rail",
            spec.id,
            1,
            "construction",
            "Build remote rail.",
            verification={
                "domain": "rail-deliveries",
                "output_rates": {
                    "copper-ore": 3825,
                    "iron-ore": 4600,
                },
            },
        )
        mission = MissionState(
            spec,
            MissionEnvelope(
                spec.id,
                1,
                "player",
                ("nauvis",),
                (
                    {
                        "id": "large-zone",
                        "surface": "nauvis",
                        "left_top_x": -1024,
                        "left_top_y": -2560,
                        "right_bottom_x": 1024,
                        "right_bottom_y": 512,
                    },
                ),
            ),
            (stage,),
        )
        sketch = PlanSketch(
            "rail-sketch",
            spec.id,
            stage.id,
            stage.objective,
            surfaces=("nauvis",),
            strategy_preferences={"domain": "rail-deliveries"},
        )

        PreparePlanningSnapshot(bridge, ProceduralPlanner()).execute(
            mission,
            sketch=sketch,
            catalog=PrototypeCatalog.from_dict({}),
        )

        self.assertEqual(
            bridge.survey,
            (
                "nauvis",
                "player",
                {"x": 0.0, "y": -768.0},
                384,
            ),
        )

    def test_legacy_smelting_snapshot_includes_factory_routing_margin(self):
        class SurveyBridge(FakeMissionBridge):
            def __init__(self):
                super().__init__()
                self.survey = None

            def inputs(self, force, surface, player_index):
                return []

            def site_context(self, surface, force, center, radius):
                self.survey = (surface, force, center, radius)
                return {"center": center, "radius": radius, "blockers": []}

        bridge = SurveyBridge()
        spec = MissionSpec(
            "smelting-survey",
            "Expand smelting.",
            "Smelting",
            1,
            "player",
            constraints={
                "planning_center": {"x": 0, "y": -512},
                "mission_kind": "legacy_catalog_campaign",
            },
        )
        stage = MissionStage(
            "capacity-smelting",
            spec.id,
            1,
            "construction",
            "Expand smelting.",
            verification={
                "domain": "smelting",
                "output_rates": {"iron-plate": 3300},
            },
        )
        mission = MissionState(
            spec,
            MissionEnvelope(
                spec.id,
                1,
                "player",
                ("nauvis",),
                (
                    {
                        "id": "large-zone",
                        "surface": "nauvis",
                        "left_top_x": -1024,
                        "left_top_y": -2560,
                        "right_bottom_x": 1024,
                        "right_bottom_y": 512,
                    },
                ),
            ),
            (stage,),
        )
        sketch = PlanSketch(
            "smelting-sketch",
            spec.id,
            stage.id,
            stage.objective,
            surfaces=("nauvis",),
            strategy_preferences={"domain": "smelting"},
        )

        PreparePlanningSnapshot(bridge, ProceduralPlanner()).execute(
            mission,
            sketch=sketch,
            catalog=PrototypeCatalog.from_dict({}),
        )

        self.assertEqual(
            bridge.survey,
            (
                "nauvis",
                "player",
                {"x": 0.0, "y": -512.0},
                384,
            ),
        )

    def test_planning_snapshot_recenters_science_labs_on_pack_outputs(self):
        class SurveyBridge(FakeMissionBridge):
            def __init__(self):
                super().__init__()
                self.survey = None

            def inputs(self, force, surface, player_index):
                return [
                    InputEndpoint(
                        "automation-bank",
                        "automation-science-pack",
                        60,
                        101,
                        Position(320, -640),
                        Direction.NORTH,
                        force,
                        surface,
                        player_index,
                        available_rate_per_minute=0,
                    ),
                    InputEndpoint(
                        "logistic-bank",
                        "logistic-science-pack",
                        60,
                        102,
                        Position(96, -960),
                        Direction.NORTH,
                        force,
                        surface,
                        player_index,
                    )
                ]

            def site_context(self, surface, force, center, radius):
                self.survey = (surface, force, center, radius)
                return {"center": center, "radius": radius, "blockers": []}

        bridge = SurveyBridge()
        spec = MissionSpec(
            "science-source-survey",
            "Run research.",
            "Science labs",
            1,
            "player",
            constraints={
                "planning_center": {"x": 0, "y": -512},
                "mission_kind": "legacy_catalog_campaign",
            },
        )
        stage = MissionStage(
            "science-labs",
            spec.id,
            1,
            "construction",
            "Feed automation science to labs.",
            verification={
                "domain": "science-labs",
                "science_items": (
                    "automation-science-pack",
                    "logistic-science-pack",
                ),
            },
        )
        mission = MissionState(
            spec,
            MissionEnvelope(
                spec.id,
                1,
                "player",
                ("nauvis",),
                (
                    {
                        "id": "large-zone",
                        "surface": "nauvis",
                        "left_top_x": -1024,
                        "left_top_y": -2560,
                        "right_bottom_x": 1024,
                        "right_bottom_y": 512,
                    },
                ),
            ),
            (stage,),
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capability(),
            (),
        )

        PreparePlanningSnapshot(bridge, ProceduralPlanner()).execute(
            mission,
            sketch=sketch,
            catalog=PrototypeCatalog.from_dict({}),
        )

        self.assertEqual(
            bridge.survey,
            (
                "nauvis",
                "player",
                {"x": 448, "y": -992},
                384,
            ),
        )

    def test_strategy_reconsideration_requires_material_improvement_threshold(self):
        previous = StrategyCandidate(
            "old-a",
            "planner-a",
            "old-sketch",
            True,
            material_quote={"transport-belt": 100},
        )
        refreshed = StrategyCandidate(
            "new-a",
            "planner-a",
            "new-sketch",
            True,
            material_quote={"transport-belt": 100},
        )
        modest = StrategyCandidate(
            "new-b",
            "planner-b",
            "new-sketch",
            True,
            material_quote={"transport-belt": 90},
        )
        improved = StrategyCandidate(
            "better-b",
            "planner-b",
            "newer-sketch",
            True,
            material_quote={"transport-belt": 75},
        )
        self.assertEqual(
            select_strategy_candidate(
                (modest, refreshed),
                previous,
                reconsider=True,
            ),
            refreshed,
        )
        self.assertEqual(
            select_strategy_candidate(
                (improved, refreshed),
                previous,
                reconsider=True,
            ),
            improved,
        )

    def test_rule_reasoner_promotes_rocket_outcome_to_mission(self):
        event = BridgeEvent.from_dict(
            {
                "id": 7,
                "type": "user_order",
                "player_index": 1,
                "text": "launch a rocket for me",
            }
        )
        decision = RuleBasedReasoner().decide(event, snapshot(), [])
        self.assertEqual(decision.intent, "create_mission")
        self.assertEqual(decision.mission_kind, "rocket_launch")
        self.assertEqual(decision.completion_target, "rocket-launch")

    def test_rule_reasoner_promotes_north_deposit_rail_request_to_mission(self):
        event = BridgeEvent.from_dict(
            {
                "id": 71,
                "type": "user_order",
                "player_index": 1,
                "text": (
                    "We have large copper and iron deposits up north. "
                    "Set up a railroad depot and mine to collect them."
                ),
            }
        )
        decision = RuleBasedReasoner().decide(event, snapshot(), [])
        self.assertEqual(decision.intent, "create_mission")
        self.assertEqual(decision.mission_kind, "rail_outpost")
        self.assertTrue(decision.allow_research)

    def test_rail_blueprint_researches_only_locked_capabilities_then_builds(self):
        decision = ReasonerDecision(
            "create_mission",
            "",
            "",
            "North ore rail outpost",
            mission_kind="rail_outpost",
            mission_objective="Mine northern iron and copper by rail.",
        )
        technologies = (
            TechnologySpec("railway", False, True),
            TechnologySpec(
                "automated-rail-transportation",
                False,
                True,
                prerequisites=("railway",),
            ),
            TechnologySpec("fast-inserter", True, True),
        )
        mission = MissionBlueprintCompiler().compile(
            decision,
            BridgeEvent.from_dict(
                {"id": 72, "type": "user_order", "player_index": 1}
            ),
            snapshot(),
            capability(),
            technologies,
            {
                "items": [
                    {"name": name}
                    for name in (
                        "rail",
                        "train-stop",
                        "locomotive",
                        "cargo-wagon",
                        "electric-mining-drill",
                        "transport-belt",
                        "fast-inserter",
                        "medium-electric-pole",
                        "steel-chest",
                        "coal",
                    )
                ]
            },
        )
        self.assertEqual(
            mission.spec.constraints["allowed_technologies"],
            (
                "railway",
                "automated-rail-transportation",
                "fast-inserter",
            ),
        )
        self.assertIn("rail", mission.envelope.material_budget)
        self.assertEqual(mission.envelope.max_risk.value, "medium")
        by_id = {stage.id: stage for stage in mission.stages}
        research = by_id["stage-010-research-rail-logistics"]
        construction = by_id["stage-020-north-ore-rail-outpost"]
        self.assertEqual(
            research.required_capabilities,
            ("railway", "automated-rail-transportation"),
        )
        self.assertEqual(construction.dependencies, (research.id,))
        self.assertEqual(
            construction.verification["domain"],
            "rail-deliveries",
        )
        self.assertEqual(
            construction.verification["output_rates"],
            {"iron-ore": 900.0, "copper-ore": 900.0},
        )

    def test_blueprint_routes_fluid_recipes_to_the_mixed_planner(self):
        def recipe(name, *ingredients):
            return {
                "name": name,
                "category": "crafting",
                "enabled": True,
                "energy": 1,
                "ingredients": [
                    {"name": item, "type": kind, "amount": 1}
                    for item, kind in ingredients
                ],
                "products": [{"name": name, "type": "item", "amount": 1}],
            }

        catalog = {
            "recipes": [
                recipe("iron-gear-wheel", ("iron-plate", "item")),
                recipe("engine-unit", ("iron-gear-wheel", "item")),
                recipe(
                    "electric-engine-unit",
                    ("engine-unit", "item"),
                    ("lubricant", "fluid"),
                ),
                recipe("robot-frame", ("electric-engine-unit", "item")),
            ]
        }

        def domain(target, registered=()):
            world = replace(
                snapshot(),
                input_endpoints=[{"item": item} for item in registered],
            )
            decision = ReasonerDecision(
                "create_mission",
                "",
                "",
                f"Produce {target}",
                mission_kind="production",
                completion_target=target,
                completion_amount=6,
            )
            mission = MissionBlueprintCompiler().compile(
                decision,
                BridgeEvent.from_dict(
                    {"id": 9, "type": "user_order", "player_index": 1}
                ),
                world,
                capability(),
                (),
                catalog,
            )
            return mission.stages[0].verification["domain"]

        self.assertEqual(domain("engine-unit"), "solid-assembly")
        self.assertEqual(domain("electric-engine-unit"), "generic-production-v1")
        # A fluid recipe deeper in the tree still needs pipes.
        self.assertEqual(domain("robot-frame"), "generic-production-v1")
        # A registered input is taken as it is, so its recipe does not count.
        self.assertEqual(
            domain("robot-frame", registered=("electric-engine-unit",)),
            "solid-assembly",
        )

    def test_blueprint_binds_live_surface_budget_and_progression_stages(self):
        decision = ReasonerDecision(
            "create_mission",
            "",
            "",
            "Launch a rocket",
            mission_kind="rocket_launch",
            mission_objective="Launch one rocket.",
            completion_target="rocket-launch",
            completion_amount=1,
        )
        event = BridgeEvent.from_dict(
            {"id": 8, "type": "user_order", "player_index": 1}
        )
        mission = MissionBlueprintCompiler().compile(
            decision,
            event,
            snapshot(),
            capability(),
            (
                TechnologySpec("automation", True, True),
                TechnologySpec("rocket-silo", False, True),
            ),
            {
                "items": [
                    {"name": "transport-belt"},
                    {"name": "rocket-silo"},
                ]
            },
        )
        self.assertEqual(mission.envelope.approved_surfaces, ("nauvis",))
        self.assertEqual(
            mission.envelope.material_budget,
            {"rocket-silo": 2, "transport-belt": 12000},
        )
        self.assertIn(
            "stage-130-research-rocket-silo",
            {stage.id for stage in mission.stages},
        )
        by_id = {stage.id: stage for stage in mission.stages}
        self.assertTrue(
            by_id["stage-036-transport-belt-supply"].verification[
                "register_supply"
            ]
        )
        self.assertTrue(
            by_id["stage-037-inserter-supply"].verification[
                "register_supply"
            ]
        )
        self.assertFalse(
            by_id["stage-036-transport-belt-supply"].verification.get(
                "batch_production",
                False,
            )
        )
        self.assertFalse(
            by_id["stage-037-inserter-supply"].verification.get(
                "batch_production",
                False,
            )
        )
        self.assertTrue(
            by_id["stage-044-lab-supply"].verification[
                "register_supply"
            ]
        )
        self.assertTrue(
            by_id["stage-039-stone-furnace-supply"].verification[
                "register_supply"
            ]
        )
        self.assertEqual(
            by_id["stage-039-stone-furnace-supply"].verification["target_item"],
            "stone-furnace",
        )
        self.assertEqual(
            by_id["stage-040-automation-science"].dependencies,
            ("stage-039-stone-furnace-supply",),
        )
        self.assertEqual(
            by_id["stage-030-mining"].verification["output_rates"],
            {
                "iron-ore": 720.0,
                "copper-ore": 240.0,
                "coal": 120.0,
                "stone": 60.0,
            },
        )
        self.assertEqual(
            by_id["stage-035-smelting"].verification["output_rates"],
            {
                "iron-plate": 720.0,
                "copper-plate": 240.0,
            },
        )
        self.assertFalse(mission.envelope.allow_deconstruction)

    def test_rocket_blueprint_decomposes_blue_science_into_fluid_and_solid_stages(self):
        decision = ReasonerDecision(
            "create_mission",
            "",
            "",
            "Launch a rocket",
            mission_kind="rocket_launch",
            mission_objective="Launch one rocket.",
            completion_target="rocket-launch",
            completion_amount=1,
        )
        mission = MissionBlueprintCompiler().compile(
            decision,
            BridgeEvent.from_dict(
                {"id": 81, "type": "user_order", "player_index": 1}
            ),
            snapshot(),
            capability(),
            (
                TechnologySpec("logistic-science-pack", False, True),
                TechnologySpec("chemical-science-pack", False, True),
                TechnologySpec(
                    "electric-energy-distribution-1",
                    False,
                    True,
                ),
                TechnologySpec("rocket-silo", False, True),
            ),
            {"items": [{"name": "transport-belt"}]},
        )
        by_id = {stage.id: stage for stage in mission.stages}
        self.assertTrue(
            by_id[
                "stage-051-electric-mining-drill-supply"
            ].verification["register_supply"]
        )
        self.assertTrue(
            by_id[
                "stage-057-assembling-machine-1-supply"
            ].verification["register_supply"]
        )
        self.assertEqual(
            by_id["stage-068-research-electric-distribution"].dependencies,
            ("stage-065-logistic-science-pack-labs",),
        )
        self.assertEqual(
            by_id["stage-071-oil-bootstrap-steel"].verification[
                "output_rates"
            ],
            {"steel-plate": 30.0},
        )
        self.assertTrue(
            by_id["stage-072-pumpjack-supply"].verification[
                "register_supply"
            ]
        )
        self.assertEqual(
            by_id["stage-073-trigger-oil-processing"].dependencies,
            ("stage-072-pumpjack-supply",),
        )
        self.assertEqual(
            by_id["stage-074-research-chemical-science-pack"].dependencies,
            ("stage-073-trigger-oil-processing",),
        )
        self.assertTrue(
            by_id["stage-074-assembling-machine-2-supply"].verification[
                "register_supply"
            ]
        )
        self.assertEqual(
            by_id["stage-074-assembling-machine-2-supply"].dependencies,
            ("stage-074-research-chemical-science-pack",),
        )
        for stage_id in (
            "stage-078-medium-electric-pole-supply",
            "stage-079-steel-chest-supply",
            "stage-081-oil-refinery-supply",
            "stage-082-chemical-plant-supply",
            "stage-083-pipe-supply",
        ):
            self.assertTrue(
                by_id[stage_id].verification["register_supply"],
                stage_id,
            )
        self.assertEqual(
            by_id["stage-086-chemical-precursors"].verification["domain"],
            "fluids-chemistry",
        )
        self.assertEqual(
            by_id["stage-086-chemical-precursors"].verification["output_rates"],
            {"plastic-bar": 180.0, "sulfur": 30.0},
        )
        self.assertEqual(
            by_id["stage-052-capacity-mining"].verification["output_rates"],
            {
                "iron-ore": 2700.0,
                "copper-ore": 1080.0,
                "coal": 600.0,
                "stone": 300.0,
            },
        )
        self.assertEqual(
            by_id["stage-056-capacity-smelting"].verification["output_rates"],
            {
                "iron-plate": 2700.0,
                "copper-plate": 900.0,
            },
        )
        self.assertEqual(
            by_id["stage-056-capacity-smelting"].dependencies,
            ("stage-052-capacity-mining",),
        )
        self.assertEqual(
            by_id["stage-051-electric-mining-drill-supply"].dependencies,
            ("stage-056-capacity-smelting",),
        )
        self.assertEqual(
            by_id["stage-057-rail-bootstrap-steel"].verification[
                "output_rates"
            ],
            {"steel-plate": 150.0},
        )
        self.assertEqual(
            by_id[
                "stage-076-campaign-plate-capacity"
            ].verification["output_rates"],
            {"iron-plate": 600.0, "copper-plate": 480.0},
        )
        self.assertEqual(
            by_id["stage-077-electronic-circuit"].dependencies,
            ("stage-075-chemical-smelting",),
        )
        self.assertEqual(
            by_id["stage-087-advanced-circuit"].dependencies,
            ("stage-086-chemical-precursors",),
        )
        self.assertEqual(
            by_id["stage-088-chemical-science-pack"].verification["domain"],
            "solid-assembly",
        )
        self.assertEqual(
            by_id["stage-088-chemical-science-pack"].dependencies,
            ("stage-087-advanced-circuit",),
        )
        self.assertEqual(
            by_id["stage-088-chemical-science-pack"].verification[
                "target_rate_per_minute"
            ],
            15.0,
        )

    def test_rocket_blueprint_adds_secondary_smelting_and_starter_advanced_rates(self):
        decision = ReasonerDecision(
            "create_mission",
            "",
            "",
            "Launch a rocket",
            mission_kind="rocket_launch",
            mission_objective="Launch one rocket.",
            completion_target="rocket-launch",
            completion_amount=1,
        )
        mission = MissionBlueprintCompiler().compile(
            decision,
            BridgeEvent.from_dict(
                {"id": 82, "type": "user_order", "player_index": 1}
            ),
            snapshot(),
            capability(),
            (
                TechnologySpec("production-science-pack", False, True),
                TechnologySpec("utility-science-pack", False, True),
            ),
            {"items": [{"name": "transport-belt"}]},
        )
        by_id = {stage.id: stage for stage in mission.stages}
        self.assertEqual(
            by_id["stage-095-advanced-smelting"].verification["output_rates"],
            {"steel-plate": 45.0, "stone-brick": 20.0},
        )
        self.assertEqual(
            by_id["stage-100-production-science-pack"].dependencies,
            ("stage-098-productivity-module",),
        )
        self.assertEqual(
            [
                by_id[f"stage-0{sequence}-{item}"].verification[
                    "target_rate_per_minute"
                ]
                for sequence, item in (
                    (96, "rail"),
                    (97, "electric-furnace"),
                    (98, "productivity-module"),
                )
            ],
            [45.0, 2.0, 2.0],
        )
        self.assertEqual(
            by_id["stage-100-production-science-pack"].verification[
                "target_rate_per_minute"
            ],
            4.0,
        )
        self.assertEqual(
            by_id["stage-120-utility-science-pack"].verification[
                "target_rate_per_minute"
            ],
            3.0,
        )

    def test_engine_stages_game_authoritative_mission(self):
        bridge = FakeMissionBridge()
        engine = MissionEngine(bridge=bridge)
        event = BridgeEvent.from_dict(
            {
                "id": 9,
                "type": "user_order",
                "player_index": 1,
                "text": "launch a rocket",
            }
        )
        decision = RuleBasedReasoner().decide(event, snapshot(), [])
        mission = engine.stage_from_decision(event, snapshot(), decision)
        self.assertEqual(mission.status, MissionStatus.AWAITING_APPROVAL)
        self.assertIn(mission.spec.id, bridge.mission_store)
        self.assertTrue(
            any("ready for review" in value[1] for value in bridge.messages)
        )

    def test_research_stage_uses_deterministic_prerequisite_closure(self):
        bridge = FakeMissionBridge()
        spec = MissionSpec("mission-1", "Research rocket silo.", "Rocket", 1, "player")
        envelope = MissionEnvelope(
            "mission-1",
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
            material_budget={"transport-belt": 10},
            power_budget_kw=1000,
            area_budget_tiles=1000,
        )
        stage = MissionStage(
            "research",
            "mission-1",
            1,
            "research",
            "Research rocket silo.",
            required_capabilities=("rocket-silo",),
        )
        bridge.mission_store[spec.id] = MissionState(
            spec,
            envelope,
            (stage,),
            status=MissionStatus.PAUSED_STRATEGY,
            current_stage_id=stage.id,
        )
        result = MissionEngine(bridge=bridge).advance_mission(spec.id)
        self.assertEqual(result.status, MissionStatus.ACTIVE)
        self.assertEqual(bridge.queued[0][2].technologies, ("rocket-silo",))

    def test_solid_adapter_binds_plan_to_mission_envelope(self):
        spec = MissionSpec("mission-2", "Build science.", "Science", 1, "player")
        envelope = MissionEnvelope(
            "mission-2",
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
            material_budget={"assembling-machine-2": 10},
            power_budget_kw=1000,
            area_budget_tiles=1000,
        )
        stage = MissionStage(
            "science",
            spec.id,
            1,
            "construction",
            "Build automation science.",
            verification={
                "domain": "solid-assembly",
                "target_item": "automation-science-pack",
                "target_rate_per_minute": 60,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capability(),
            (),
        )
        adapter = SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            snapshot(),
            PrototypeCatalog.from_dict(None),
            StubProceduralPlanner(),
        )
        plan = adapter.compile(sketch, capability())
        self.assertEqual(plan.revision_schema, 6)
        self.assertEqual(plan.mission_id, mission.spec.id)
        self.assertEqual(plan.mission_envelope_hash, envelope.envelope_hash)
        self.assertEqual(
            plan.mission_quote["materials"],
            {"assembling-machine-2": 1},
        )

    def test_solid_adapter_stays_inside_the_observed_site_context(self):
        class CapturingPlanner(StubProceduralPlanner):
            goal = None

            def plan(self, goal, world, catalog=None):
                self.goal = goal
                return super().plan(goal, world, catalog)

        spec = MissionSpec(
            "bounded-solid",
            "Build science.",
            "Science",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "large-zone",
                    "surface": "nauvis",
                    "left_top_x": -1024,
                    "left_top_y": -2560,
                    "right_bottom_x": 1024,
                    "right_bottom_y": 512,
                },
            ),
        )
        stage = MissionStage(
            "science",
            spec.id,
            1,
            "construction",
            "Build automation science.",
            verification={
                "domain": "solid-assembly",
                "target_item": "automation-science-pack",
                "target_rate_per_minute": 60,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capability(),
            (),
        )
        planner = CapturingPlanner()
        bounded_snapshot = replace(
            snapshot(),
            site_context={
                "center": {"x": 0, "y": -512},
                "radius": 256,
                "blockers": [],
            },
        )

        SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            bounded_snapshot,
            PrototypeCatalog.from_dict(None),
            planner,
        ).compile(sketch, capability())

        self.assertEqual(
            planner.goal.constraints["construction_bounds"],
            {
                "left_top_x": -256,
                "left_top_y": -768,
                "right_bottom_x": 256,
                "right_bottom_y": -256,
            },
        )

    def test_machine_supply_bootstraps_with_the_previous_assembler(self):
        class CapturingPlanner(StubProceduralPlanner):
            compiled_catalog = None

            def plan(self, goal, world, catalog=None):
                self.compiled_catalog = catalog
                return super().plan(goal, world, catalog)

        spec = MissionSpec(
            "mission-machine-supply",
            "Replenish assembling machines.",
            "Machine supply",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
        )
        stage = MissionStage(
            "assembling-machine-2-supply",
            spec.id,
            1,
            "construction",
            "Replenish assembling machine 2 units.",
            verification={
                "domain": "solid-assembly",
                "target_item": "assembling-machine-2",
                "target_rate_per_minute": 6,
                "register_supply": True,
            },
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "machines": [
                    {
                        "name": "assembling-machine-1",
                        "item": "assembling-machine-1",
                        "crafting_speed": 0.5,
                        "categories": ["crafting"],
                        "available": True,
                    },
                    {
                        "name": "assembling-machine-2",
                        "item": "assembling-machine-2",
                        "crafting_speed": 0.75,
                        "categories": ["crafting"],
                        "available": True,
                    },
                ]
            }
        )
        planner = CapturingPlanner()
        adapter = SolidAssemblyCapabilityPlanner(
            MissionState(spec, envelope, (stage,)),
            stage,
            snapshot(),
            catalog,
            planner,
        )
        adapter._compile_goal(
            GoalSpec(
                "machine-supply",
                stage.objective,
                stage.objective,
                1,
                "player",
                "nauvis",
                target_item="assembling-machine-2",
                target_rate=6,
            )
        )

        self.assertTrue(
            planner.compiled_catalog.machines[
                "assembling-machine-1"
            ].available
        )
        self.assertFalse(
            planner.compiled_catalog.machines[
                "assembling-machine-2"
            ].available
        )
        self.assertTrue(catalog.machines["assembling-machine-2"].available)

    def test_solid_adapter_falls_back_to_a_stocked_machine_tier(self):
        class StockSelectingPlanner:
            compiled_machines = []

            def plan(self, goal, world, catalog=None):
                machine = max(
                    (
                        value
                        for value in catalog.machines.values()
                        if value.available
                    ),
                    key=lambda value: (value.crafting_speed, value.name),
                )
                self.compiled_machines.append(machine.name)
                required = 8 if machine.name == "assembling-machine-2" else 13
                return PlanRevision(
                    "stock-aware-plan",
                    1,
                    goal,
                    goal.title,
                    "Compiled with stocked machinery.",
                    (),
                    required_items={machine.item: required},
                )

        spec = MissionSpec(
            "mission-stocked-machine",
            "Build logistic science.",
            "Stock-aware machines",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
        )
        stage = MissionStage(
            "logistic-science",
            spec.id,
            1,
            "construction",
            "Build logistic science.",
            verification={
                "domain": "solid-assembly",
                "target_item": "logistic-science-pack",
                "target_rate_per_minute": 60,
            },
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "machines": [
                    {
                        "name": "assembling-machine-1",
                        "item": "assembling-machine-1",
                        "crafting_speed": 0.5,
                        "categories": ["crafting"],
                        "available": True,
                    },
                    {
                        "name": "assembling-machine-2",
                        "item": "assembling-machine-2",
                        "crafting_speed": 0.75,
                        "categories": ["crafting"],
                        "available": True,
                    },
                ]
            }
        )
        planner = StockSelectingPlanner()
        stocked_snapshot = replace(
            snapshot(),
            supply_chests={
                "player": [
                    {
                        "surface": "nauvis",
                        "inventory": {
                            "assembling-machine-1": 40,
                            "assembling-machine-2": 6,
                        },
                    }
                ]
            },
        )

        plan = SolidAssemblyCapabilityPlanner(
            MissionState(spec, envelope, (stage,)),
            stage,
            stocked_snapshot,
            catalog,
            planner,
        )._compile_goal(
            GoalSpec(
                "stock-aware-goal",
                stage.objective,
                stage.objective,
                1,
                "player",
                "nauvis",
                target_item="logistic-science-pack",
                target_rate=60,
            )
        )

        self.assertEqual(
            planner.compiled_machines,
            ["assembling-machine-2", "assembling-machine-1"],
        )
        self.assertEqual(plan.required_items, {"assembling-machine-1": 13})
        self.assertTrue(catalog.machines["assembling-machine-2"].available)

    def test_batch_supply_is_not_registered_as_continuous_production(self):
        spec = MissionSpec(
            "mission-batch-supply",
            "Replenish belts.",
            "Belt supply",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
        )
        stage = MissionStage(
            "belt-supply",
            spec.id,
            1,
            "construction",
            "Replenish belts.",
            verification={
                "domain": "solid-assembly",
                "target_item": "transport-belt",
                "target_rate_per_minute": 120,
                "register_supply": True,
                "batch_production": True,
                "minimum_supply_count": 1000,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [{"name": "steel-chest", "stack_size": 50}],
                "entities": [
                    {
                        "name": "steel-chest",
                        "item": "steel-chest",
                        "type": "container",
                    }
                ],
            }
        )
        adapter = SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            snapshot(),
            catalog,
            StubProceduralPlanner(),
        )
        chest = PlanAction(
            "build-output-chest",
            "build",
            "Build output chest.",
            {
                "entity": "steel-chest",
                "item": "steel-chest",
                "position": {"x": 20.5, "y": 0.5},
                "block_id": "block-belts",
            },
        )
        base = PlanRevision(
            "batch-plan",
            1,
            GoalSpec(
                "batch-goal",
                "Replenish belts.",
                "Replenish belts.",
                1,
                "player",
                "nauvis",
                target_item="transport-belt",
                target_rate=120,
            ),
            "Belt supply",
            "Build a measured belt batch.",
            (chest,),
            production_blocks=(
                ProductionBlock(
                    "block-belts",
                    "transport-belt",
                    "assembling-machine-2",
                    1,
                    0,
                    Position(16.5, 0.5),
                    {"iron-plate": 180},
                    {"transport-belt": 120},
                    (),
                    (chest.id,),
                    {
                        "left_top_x": 16,
                        "left_top_y": -2,
                        "right_bottom_x": 21,
                        "right_bottom_y": 2,
                    },
                ),
            ),
        )

        plan = adapter._register_output_contracts(
            base,
            "transport-belt",
            120,
        )

        self.assertFalse(
            any(action.type == "register_input" for action in plan.actions)
        )
        supply = next(
            action for action in plan.actions if action.type == "register_supply"
        )
        self.assertEqual(supply.depends_on, (chest.id,))
        self.assertEqual(plan.verification.contracts["endpoints"], ())
        self.assertTrue(
            plan.verification.contracts[
                "pause_and_release_inputs_on_complete"
            ]
        )
        self.assertEqual(
            plan.verification.contracts["supply_item"],
            "transport-belt",
        )
        self.assertEqual(
            plan.verification.contracts["minimum_supply_count"],
            1000,
        )
        self.assertGreater(plan.verification.deadline_ticks, 21600)

        continuous_stage = replace(
            stage,
            verification={
                **stage.verification,
                "batch_production": False,
            },
        )
        continuous = SolidAssemblyCapabilityPlanner(
            replace(mission, stages=(continuous_stage,)),
            continuous_stage,
            snapshot(),
            catalog,
            StubProceduralPlanner(),
        )._register_output_contracts(
            base,
            "transport-belt",
            120,
        )
        self.assertTrue(
            any(action.type == "register_input" for action in continuous.actions)
        )
        self.assertFalse(
            continuous.verification.contracts[
                "pause_and_release_inputs_on_complete"
            ]
        )
        self.assertEqual(
            continuous.verification.contracts["minimum_supply_count"],
            1000,
        )

    def test_solid_output_registration_reserves_an_extraction_corridor(self):
        spec = MissionSpec(
            "mission-output-egress",
            "Build circuits.",
            "Circuit output",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
        )
        stage = MissionStage(
            "circuits",
            spec.id,
            1,
            "construction",
            "Build circuits.",
            verification={
                "domain": "solid-assembly",
                "target_item": "electronic-circuit",
                "target_rate_per_minute": 60,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [
                    {"name": "fast-inserter", "stack_size": 50},
                    {"name": "steel-chest", "stack_size": 50},
                ],
                "entities": [
                    {
                        "name": "fast-inserter",
                        "item": "fast-inserter",
                        "type": "inserter",
                    },
                    {
                        "name": "steel-chest",
                        "item": "steel-chest",
                        "type": "container",
                    },
                ],
            }
        )
        output_inserter = PlanAction(
            "output-inserter",
            "build",
            "Build output inserter.",
            {
                "entity": "fast-inserter",
                "item": "fast-inserter",
                "position": {"x": 19.5, "y": 0.5},
                "block_id": "block-circuits",
            },
        )
        chest = PlanAction(
            "output-chest",
            "build",
            "Build output chest.",
            {
                "entity": "steel-chest",
                "item": "steel-chest",
                "position": {"x": 20.5, "y": 0.5},
                "block_id": "block-circuits",
            },
            depends_on=(output_inserter.id,),
        )
        base = PlanRevision(
            "output-egress-plan",
            1,
            GoalSpec(
                "output-egress-goal",
                stage.objective,
                stage.objective,
                1,
                "player",
                "nauvis",
                target_item="electronic-circuit",
                target_rate=60,
            ),
            "Circuit output",
            "Build a circuit output.",
            (output_inserter, chest),
            production_blocks=(
                ProductionBlock(
                    "block-circuits",
                    "electronic-circuit",
                    "assembling-machine-2",
                    1,
                    0,
                    Position(16.5, 0.5),
                    {"iron-plate": 60},
                    {"electronic-circuit": 60},
                    (),
                    (output_inserter.id, chest.id),
                    {
                        "left_top_x": 16,
                        "left_top_y": -2,
                        "right_bottom_x": 21,
                        "right_bottom_y": 2,
                    },
                ),
            ),
        )

        plan = SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            snapshot(),
            catalog,
            StubProceduralPlanner(),
        )._register_output_contracts(
            base,
            "electronic-circuit",
            60,
        )

        register = next(
            action for action in plan.actions if action.type == "register_input"
        )
        self.assertEqual(register.payload["egress_direction"], Direction.EAST)
        self.assertEqual(
            register.payload["egress_inserter_position"],
            {"x": 21.5, "y": 0.5},
        )
        self.assertEqual(
            register.payload["egress_belt_position"],
            {"x": 22.5, "y": 0.5},
        )

    def test_solid_output_egress_respects_entity_collision_footprints(self):
        spec = MissionSpec(
            "mission-output-footprint",
            "Build circuits.",
            "Circuit output",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
        )
        stage = MissionStage(
            "circuits",
            spec.id,
            1,
            "construction",
            "Build circuits.",
            verification={
                "domain": "solid-assembly",
                "target_item": "electronic-circuit",
                "target_rate_per_minute": 60,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [
                    {"name": "assembling-machine-1", "stack_size": 50},
                    {"name": "fast-inserter", "stack_size": 50},
                    {"name": "steel-chest", "stack_size": 50},
                ],
                "entities": [
                    {
                        "name": "assembling-machine-1",
                        "item": "assembling-machine-1",
                        "type": "assembling-machine",
                        "collision_box": {
                            "left_top": {"x": -1.4, "y": -1.4},
                            "right_bottom": {"x": 1.4, "y": 1.4},
                        },
                    },
                    {
                        "name": "fast-inserter",
                        "item": "fast-inserter",
                        "type": "inserter",
                    },
                    {
                        "name": "steel-chest",
                        "item": "steel-chest",
                        "type": "container",
                    },
                ],
            }
        )
        output_inserter = PlanAction(
            "output-inserter",
            "build",
            "Build output inserter.",
            {
                "entity": "fast-inserter",
                "item": "fast-inserter",
                "position": {"x": 19.5, "y": 0.5},
                "block_id": "block-circuits",
            },
        )
        chest = PlanAction(
            "output-chest",
            "build",
            "Build output chest.",
            {
                "entity": "steel-chest",
                "item": "steel-chest",
                "position": {"x": 20.5, "y": 0.5},
                "block_id": "block-circuits",
            },
            depends_on=(output_inserter.id,),
        )
        adjacent_machine = PlanAction(
            "adjacent-machine",
            "build",
            "Build the neighboring machine.",
            {
                "entity": "assembling-machine-1",
                "item": "assembling-machine-1",
                "position": {"x": 23.5, "y": 0.5},
                "block_id": "block-circuits",
            },
        )
        base = PlanRevision(
            "output-footprint-plan",
            1,
            GoalSpec(
                "output-footprint-goal",
                stage.objective,
                stage.objective,
                1,
                "player",
                "nauvis",
                target_item="electronic-circuit",
                target_rate=60,
            ),
            "Circuit output",
            "Build a circuit output beside another machine.",
            (output_inserter, chest, adjacent_machine),
            production_blocks=(
                ProductionBlock(
                    "block-circuits",
                    "electronic-circuit",
                    "assembling-machine-1",
                    1,
                    0,
                    Position(16.5, 0.5),
                    {"iron-plate": 60},
                    {"electronic-circuit": 60},
                    (),
                    (
                        output_inserter.id,
                        chest.id,
                        adjacent_machine.id,
                    ),
                    {
                        "left_top_x": 16,
                        "left_top_y": -2,
                        "right_bottom_x": 25,
                        "right_bottom_y": 2,
                    },
                ),
            ),
        )

        plan = SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            snapshot(),
            catalog,
            StubProceduralPlanner(),
        )._register_output_contracts(
            base,
            "electronic-circuit",
            60,
        )

        register = next(
            action for action in plan.actions if action.type == "register_input"
        )
        self.assertEqual(
            register.payload["egress_direction"],
            Direction.SOUTH,
        )
        self.assertEqual(
            register.payload["egress_belt_position"],
            {"x": 20.5, "y": 2.5},
        )

    def test_planned_natural_clearance_binds_builds_and_output_runways(self):
        catalog = PrototypeCatalog.from_dict(
            {
                "entities": [
                    {
                        "name": "assembling-machine-1",
                        "item": "assembling-machine-1",
                        "type": "assembling-machine",
                        "collision_box": {
                            "left_top": {"x": -1.4, "y": -1.4},
                            "right_bottom": {"x": 1.4, "y": 1.4},
                        },
                    },
                    {
                        "name": "wooden-chest",
                        "item": "wooden-chest",
                        "type": "container",
                    },
                ],
            }
        )
        plan = PlanRevision(
            "natural-clearance-plan",
            1,
            GoalSpec(
                "natural-clearance-goal",
                "Build a compact cell.",
                "Build a compact cell.",
                1,
                "player",
                "nauvis",
            ),
            "Compact cell",
            "Build through approved natural terrain.",
            (
                PlanAction(
                    "build-machine",
                    "build",
                    "Build machine.",
                    {
                        "entity": "assembling-machine-1",
                        "position": {"x": 10.5, "y": 10.5},
                    },
                ),
                PlanAction(
                    "register-output",
                    "register_input",
                    "Register output.",
                    {
                        "entity": "wooden-chest",
                        "position": {"x": 20.5, "y": 20.5},
                        "egress_direction": Direction.EAST,
                    },
                ),
            ),
            entity_previews=(
                {
                    "name": "assembling-machine-1",
                    "position": {"x": 10.5, "y": 10.5},
                },
            ),
        )
        context = {
            "blockers": [
                {
                    "name": "tree-01",
                    "type": "tree",
                    "force": "neutral",
                    "unit_number": 101,
                    "position": {"x": 11.5, "y": 10.5},
                },
                {
                    "name": "rock-big",
                    "type": "simple-entity",
                    "force": "neutral",
                    "unit_number": 102,
                    "position": {"x": 24.5, "y": 20.5},
                },
                {
                    "name": "tree-02",
                    "type": "tree",
                    "force": "neutral",
                    "unit_number": 103,
                    "position": {"x": 40.5, "y": 40.5},
                },
                {
                    "name": "wooden-chest",
                    "type": "container",
                    "force": "player",
                    "unit_number": 104,
                    "position": {"x": 10.5, "y": 10.5},
                },
            ]
        }

        clearances = planned_natural_clearances(
            plan,
            context,
            catalog,
        )

        self.assertEqual(
            [value["unit_number"] for value in clearances],
            [101, 102],
        )

    def test_advanced_assembly_reports_an_unresolved_fluid_boundary(self):
        spec = MissionSpec(
            "mission-advanced",
            "Build utility science.",
            "Utility science",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -64,
                    "left_top_y": -64,
                    "right_bottom_x": 128,
                    "right_bottom_y": 128,
                },
            ),
        )
        stage = MissionStage(
            "utility",
            spec.id,
            1,
            "construction",
            "Build utility science.",
            verification={
                "domain": "advanced-assembly",
                "target_item": "utility-science-pack",
                "target_rate_per_minute": 6,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        advanced_capability = CapabilitySnapshot.create(
            "player",
            10,
            recipes=["utility-science-pack", "processing-unit"],
            machines=["assembling-machine-2"],
            entities=["assembling-machine-2"],
            surfaces=["nauvis"],
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "utility-science-pack",
                        "energy": 21,
                        "categories": ["crafting"],
                        "ingredients": [
                            {"name": "processing-unit", "amount": 2},
                            {"name": "flying-robot-frame", "amount": 1},
                            {"name": "low-density-structure", "amount": 3},
                        ],
                        "products": [
                            {"name": "utility-science-pack", "amount": 3}
                        ],
                    },
                    {
                        "name": "processing-unit",
                        "energy": 10,
                        "categories": ["electronics-with-fluid"],
                        "ingredients": [
                            {"name": "electronic-circuit", "amount": 20},
                            {"name": "advanced-circuit", "amount": 2},
                            {
                                "name": "sulfuric-acid",
                                "amount": 5,
                                "type": "fluid",
                            },
                        ],
                        "products": [{"name": "processing-unit", "amount": 1}],
                    },
                ],
                "machines": [
                    {
                        "name": "assembling-machine-2",
                        "item": "assembling-machine-2",
                        "crafting_speed": 0.75,
                        "categories": ["crafting", "electronics-with-fluid"],
                    }
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            advanced_capability,
            (),
        )
        adapter = SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            snapshot(),
            catalog,
            ProceduralPlanner(catalog),
        )
        supported, reasons = adapter.supports(sketch, advanced_capability)
        self.assertFalse(supported)
        self.assertTrue(
            any("fluid ingredients" in reason for reason in reasons),
            reasons,
        )

    def test_engine_binds_selected_strategy_and_capabilities_into_subplan(self):
        bridge = FakeMissionBridge()
        spec = MissionSpec("mission-strategy", "Build science.", "Science", 1, "player")
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
            material_budget={"assembling-machine-2": 10},
            power_budget_kw=1000,
            area_budget_tiles=1000,
        )
        stage = MissionStage(
            "science",
            spec.id,
            1,
            "construction",
            "Build automation science.",
            verification={
                "domain": "solid-assembly",
                "target_item": "automation-science-pack",
                "target_rate_per_minute": 60,
            },
        )
        mission = MissionState(
            spec,
            envelope,
            (stage,),
            status=MissionStatus.PAUSED_STRATEGY,
            current_stage_id=stage.id,
        )
        bridge.mission_store[spec.id] = mission
        MissionEngine(
            bridge=bridge,
            planner=StubProceduralPlanner(),
        )._compile_construction(
            mission,
            stage,
            bridge.capability,
            tuple(bridge.technology_list),
        )
        staged = bridge.staged_plans[0]
        self.assertEqual(
            staged.mission_quote["strategy_id"],
            f"{spec.id}-{stage.id}-sketch-{bridge.capability.fingerprint}:nauvis-solid-v3",
        )
        self.assertEqual(
            staged.mission_quote["capability_fingerprint"],
            bridge.capability.fingerprint,
        )

    def test_mining_compiler_creates_registered_outputs_in_two_packages(self):
        mining_capability = CapabilitySnapshot.create(
            "player",
            10,
            entities=[
                "electric-mining-drill",
                "steel-chest",
                "medium-electric-pole",
            ],
            surfaces=["nauvis"],
        )
        spec = MissionSpec("mission-3", "Mine ore.", "Mining", 1, "player")
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -64,
                    "left_top_y": -64,
                    "right_bottom_x": 128,
                    "right_bottom_y": 128,
                },
            ),
            material_budget={
                "electric-mining-drill": 10,
                "steel-chest": 10,
                "medium-electric-pole": 40,
            },
            power_budget_kw=1000,
            area_budget_tiles=40000,
        )
        stage = MissionStage(
            "mining",
            spec.id,
            1,
            "construction",
            "Mine ore.",
            verification={
                "domain": "mining",
                "output_rates": {"iron-ore": 60, "copper-ore": 30},
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        mining_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=[
                {
                    "id": "existing-iron-output",
                    "item": "iron-ore",
                    "rate_per_minute": 30,
                    "unit_number": 9001,
                    "position": {"x": -48.5, "y": -48.5},
                    "direction": Direction.EAST,
                    "force": "player",
                    "surface": "nauvis",
                    "owner_player": 1,
                }
            ],
            site_context={
                "resource_samples_by_name": {
                    "iron-ore": [
                        {"position": {"x": 24.5, "y": 0.5}},
                        {"position": {"x": 28.5, "y": 0.5}},
                        {"position": {"x": 32.5, "y": 0.5}},
                        {"position": {"x": 36.5, "y": 0.5}},
                        {"position": {"x": 80.5, "y": 0.5}},
                        {"position": {"x": 84.5, "y": 0.5}},
                        {"position": {"x": 88.5, "y": 0.5}},
                    ],
                    "copper-ore": [
                        {"position": {"x": 24.5, "y": 16.5}},
                        {"position": {"x": 28.5, "y": 16.5}},
                    ],
                    "uranium-ore": [
                        {"position": {"x": 28.5, "y": -1.5}},
                    ],
                },
                "resource_patches_by_name": {
                    "iron-ore": [
                        {
                            "id": "near-iron",
                            "bounding_box": {
                                "left_top_x": 20,
                                "left_top_y": -4,
                                "right_bottom_x": 40,
                                "right_bottom_y": 4,
                            },
                        },
                        {
                            "id": "preferred-iron",
                            "bounding_box": {
                                "left_top_x": 78,
                                "left_top_y": -4,
                                "right_bottom_x": 92,
                                "right_bottom_y": 4,
                            },
                        },
                    ],
                    "copper-ore": [
                        {
                            "id": "preferred-copper",
                            "bounding_box": {
                                "left_top_x": 20,
                                "left_top_y": 12,
                                "right_bottom_x": 32,
                                "right_bottom_y": 20,
                            },
                        },
                    ],
                },
                "power_poles": [
                    {"name": "medium-electric-pole", "position": {"x": 0.5, "y": 0.5}}
                ],
                "blockers": [
                    {
                        "name": "transport-belt",
                        "position": {"x": 22.5, "y": 0.5},
                        "bounding_box": {
                            "left_top": {"x": 22.1, "y": 0.1},
                            "right_bottom": {"x": 22.9, "y": 0.9},
                        },
                    }
                ],
            },
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            mining_capability,
            (),
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [
                    {"name": "electric-mining-drill", "stack_size": 50},
                    {"name": "steel-chest", "stack_size": 50},
                    {"name": "medium-electric-pole", "stack_size": 50},
                ],
                "entities": [
                    {"name": "electric-mining-drill", "type": "mining-drill"},
                    {"name": "steel-chest", "type": "container"},
                    {
                        "name": "medium-electric-pole",
                        "type": "electric-pole",
                        "max_wire_distance": 9,
                    },
                ],
            }
        )
        planner = MiningCapabilityPlanner(
            mission,
            stage,
            mining_snapshot,
            catalog,
        )
        supported, reasons = planner.supports(sketch, mining_capability)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, mining_capability)
        self.assertEqual(len(plan.work_packages), 2)
        package_action_counts = [
            len(package.action_ids)
            for package in plan.work_packages
        ]
        self.assertLess(
            max(package_action_counts),
            len(plan.actions) * 0.75,
        )
        self.assertNotIn(
            {"x": 24.5, "y": 0.5},
            [
                action.payload["position"]
                for action in plan.actions
                if action.payload.get("entity") == "electric-mining-drill"
            ],
        )
        self.assertNotIn(
            {"x": 28.5, "y": 0.5},
            [
                action.payload["position"]
                for action in plan.actions
                if action.payload.get("entity") == "electric-mining-drill"
            ],
        )
        self.assertEqual(
            len([action for action in plan.actions if action.type == "register_input"]),
            2,
        )
        self.assertEqual(
            plan.required_items["electric-mining-drill"],
            2,
        )
        self.assertTrue(
            all(
                action.depends_on
                for action in plan.actions
                if action.type == "register_input"
            )
        )
        actions_by_id = {
            action.id: action
            for action in plan.actions
        }
        for action in plan.actions:
            if action.payload.get("entity") != "electric-mining-drill":
                continue
            self.assertEqual(len(action.depends_on), 1)
            self.assertEqual(
                actions_by_id[action.depends_on[0]].payload.get("entity"),
                "transport-belt",
            )
        self.assertEqual(plan.required_items["steel-chest"], 2)
        build_tiles = {
            (
                math.floor(
                    Position.from_dict(action.payload["position"]).x
                ),
                math.floor(
                    Position.from_dict(action.payload["position"]).y
                ),
            )
            for action in plan.actions
            if action.type == "build"
        }
        for action in plan.actions:
            if action.type != "register_input":
                continue
            self.assertIn(
                action.payload["egress_direction"],
                (
                    Direction.NORTH,
                    Direction.EAST,
                    Direction.SOUTH,
                    Direction.WEST,
                ),
            )
            for key in (
                "egress_inserter_position",
                "egress_belt_position",
            ):
                position = Position.from_dict(action.payload[key])
                self.assertNotIn(
                    (math.floor(position.x), math.floor(position.y)),
                    build_tiles,
                )
            endpoint = Position.from_dict(action.payload["position"])
            direction = action.payload["egress_direction"]
            offset_x, offset_y = {
                Direction.NORTH: (0, -1),
                Direction.EAST: (1, 0),
                Direction.SOUTH: (0, 1),
                Direction.WEST: (-1, 0),
            }[direction]
            for distance in range(1, 17):
                self.assertNotIn(
                    (
                        math.floor(endpoint.x + offset_x * distance),
                        math.floor(endpoint.y + offset_y * distance),
                    ),
                    build_tiles,
                )
        self.assertEqual(plan.verification.domain, "mining-outputs")
        self.assertEqual(
            {
                target.item: target.minimum_rate_per_minute
                for target in plan.verification.targets
            },
            {"copper-ore": 27, "iron-ore": 27},
        )
        self.assertEqual(
            plan.verification.contracts["aggregate_rates"],
            {"copper-ore": 30, "iron-ore": 60},
        )

        local_sketch = replace(
            sketch,
            id=f"{sketch.id}-local",
            strategy_preferences={
                **sketch.strategy_preferences,
                "local_output_buffers": True,
            },
        )
        local_plan = MiningCapabilityPlanner(
            mission,
            stage,
            mining_snapshot,
            catalog,
        ).compile(local_sketch, mining_capability)
        self.assertNotIn("transport-belt", local_plan.required_items)
        self.assertNotIn("inserter", local_plan.required_items)
        self.assertEqual(local_plan.required_items["steel-chest"], 2)
        local_actions = {
            action.id: action for action in local_plan.actions
        }
        for action in local_plan.actions:
            if action.payload.get("entity") != "electric-mining-drill":
                continue
            self.assertEqual(len(action.depends_on), 1)
            self.assertEqual(
                local_actions[action.depends_on[0]].payload.get("entity"),
                "steel-chest",
            )
        self.assertEqual(
            len(
                [
                    action
                    for action in local_plan.actions
                    if action.type == "register_input"
                ]
            ),
            2,
        )
        preferred_sketch = replace(
            local_sketch,
            id=f"{local_sketch.id}-preferred-patches",
            strategy_preferences={
                **local_sketch.strategy_preferences,
                "preferred_resource_patch_ids": [
                    "preferred-iron",
                    "preferred-copper",
                ],
            },
        )
        preferred_plan = MiningCapabilityPlanner(
            mission,
            stage,
            mining_snapshot,
            catalog,
        ).compile(preferred_sketch, mining_capability)
        preferred_iron = [
            action
            for action in preferred_plan.actions
            if action.type == "register_input"
            and action.payload.get("item") == "iron-ore"
        ]
        self.assertTrue(preferred_iron)
        self.assertTrue(
            all(
                float(action.payload["position"]["x"]) >= 78
                for action in preferred_iron
            )
        )
        local_build_tiles = {
            (
                math.floor(
                    Position.from_dict(action.payload["position"]).x
                ),
                math.floor(
                    Position.from_dict(action.payload["position"]).y
                ),
            )
            for action in local_plan.actions
            if action.type == "build"
        }
        for action in local_plan.actions:
            if action.type != "register_input":
                continue
            self.assertEqual(
                action.payload["source_mode"],
                "local_output_buffer",
            )
            self.assertEqual(
                action.payload["source_entity"],
                "electric-mining-drill",
            )
            self.assertNotIn("egress_inserter_position", action.payload)
            self.assertNotIn("egress_belt_position", action.payload)
            source_position = Position.from_dict(
                action.payload["source_position"]
            )
            source_tile = (
                math.floor(source_position.x),
                math.floor(source_position.y),
            )
            self.assertIn(source_tile, local_build_tiles)

    def test_campaign_mining_uses_measured_safe_transfer_buffers(self):
        outputs = {
            "iron-ore": 1200,
            "copper-ore": 240,
            "coal": 120,
            "stone": 60,
        }
        capability = CapabilitySnapshot.create(
            "player",
            10,
            entities=[
                "electric-mining-drill",
                "steel-chest",
                "transport-belt",
                "inserter",
                "fast-inserter",
                "medium-electric-pole",
            ],
            surfaces=["nauvis"],
        )
        spec = MissionSpec(
            "mission-compact-mining",
            "Mine campaign inputs.",
            "Compact mining",
            1,
            "player",
            constraints={"planning_center": {"x": 0, "y": -96}},
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -128,
                    "left_top_y": -128,
                    "right_bottom_x": 256,
                    "right_bottom_y": 256,
                },
            ),
            material_budget={
                "electric-mining-drill": 100,
                "steel-chest": 100,
                "transport-belt": 1000,
                "inserter": 100,
                "fast-inserter": 100,
                "medium-electric-pole": 500,
            },
            power_budget_kw=10000,
            area_budget_tiles=200000,
        )
        stage = MissionStage(
            "compact-mining",
            spec.id,
            1,
            "construction",
            "Mine campaign inputs.",
            verification={
                "domain": "mining",
                "output_rates": outputs,
            },
        )

        def samples(
            center_x: float,
            center_y: float,
            columns: int,
            rows: int,
        ):
            return [
                {
                    "position": {
                        "x": (
                            center_x
                            - (columns - 1) * 2.5
                            + column * 5
                        ),
                        "y": (
                            center_y
                            - (rows - 1) * 2.5
                            + row * 5
                        ),
                    }
                }
                for row in range(rows)
                for column in range(columns)
            ]

        snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            site_context={
                "resource_samples_by_name": {
                    "iron-ore": samples(0, 0, 10, 4),
                    "copper-ore": samples(80, 60, 8, 3),
                    "coal": samples(140, 120, 6, 3),
                    "stone": samples(190, 170, 4, 2),
                },
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": 0.5, "y": -96.5},
                        "electric_network_id": 2,
                    },
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": 80.5, "y": 60.5},
                        "electric_network_id": 99,
                    },
                ],
                "power_producers": [
                    {
                        "name": "electric-energy-interface",
                        "position": {"x": 0, "y": -96},
                        "electric_network_id": 2,
                    },
                ],
                "blockers": [],
                "water_rows": [
                    {
                        "y": y,
                        "start_x": 40,
                        "end_x": 45,
                    }
                    for y in range(-20, 41)
                ],
                "water_coverage_complete": True,
            },
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [
                    {"name": name, "stack_size": 50}
                    for name in (
                        "electric-mining-drill",
                        "steel-chest",
                        "transport-belt",
                        "inserter",
                        "fast-inserter",
                        "medium-electric-pole",
                    )
                ],
                "entities": [
                    {"name": "electric-mining-drill", "type": "mining-drill"},
                    {"name": "steel-chest", "type": "container"},
                    {"name": "transport-belt", "type": "transport-belt"},
                    {"name": "inserter", "type": "inserter"},
                    {"name": "fast-inserter", "type": "inserter"},
                    {
                        "name": "medium-electric-pole",
                        "type": "electric-pole",
                        "max_wire_distance": 9,
                        "supply_area_distance": 3.5,
                    },
                ],
            }
        )
        mission = MissionState(spec, envelope, (stage,))
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capability,
            (),
        )
        plan = MiningCapabilityPlanner(
            mission,
            stage,
            snapshot,
            catalog,
        ).compile(sketch, capability)
        self.assertEqual(len(plan.actions), 822)
        self.assertEqual(
            plan.revision_hash,
            "25e99836ae1e60be315b3a4460c66b21ac36c4dd5fcd83847d184074523fddfc",
        )
        registered = [
            action
            for action in plan.actions
            if action.type == "register_input"
        ]
        self.assertEqual(len(registered), 28)
        self.assertTrue(
            all(
                action.payload["rate_per_minute"] <= 60
                for action in registered
            )
        )
        self.assertEqual(
            {
                item: sum(
                    action.payload["rate_per_minute"]
                    for action in registered
                    if action.payload["item"] == item
                )
                for item in outputs
            },
            outputs,
        )
        collector_blocks = {
            str(action.payload.get("block_id", ""))
            for action in plan.actions
            if "-collector-" in str(action.payload.get("block_id", ""))
        }
        self.assertEqual(len(collector_blocks), 6)
        actions_by_id = {action.id: action for action in plan.actions}
        collector_rates: dict[str, float] = {}
        for registration in registered:
            frontier = list(registration.depends_on)
            visited: set[str] = set()
            collector_id = ""
            while frontier and not collector_id:
                action_id = frontier.pop(0)
                if action_id in visited:
                    continue
                visited.add(action_id)
                dependency = actions_by_id[action_id]
                block_id = str(dependency.payload.get("block_id", ""))
                if "-collector-" in block_id:
                    collector_id = block_id
                    break
                frontier.extend(dependency.depends_on)
            self.assertTrue(collector_id)
            collector_rates[collector_id] = (
                collector_rates.get(collector_id, 0)
                + float(registration.payload["rate_per_minute"])
            )
        self.assertLessEqual(max(collector_rates.values()), 450)
        self.assertEqual(
            sorted(
                rate
                for collector, rate in collector_rates.items()
                if collector.startswith("mining-iron-ore-collector-")
            ),
            [300, 450, 450],
        )
        self.assertLess(
            plan.required_items["transport-belt"],
            600,
        )
        build_positions = [
            (
                action.payload["position"]["x"],
                action.payload["position"]["y"],
            )
            for action in plan.actions
            if action.type == "build"
        ]
        self.assertEqual(
            len(build_positions),
            len(set(build_positions)),
        )
        water_tiles = {
            (x, y)
            for x in range(40, 46)
            for y in range(-20, 41)
        }
        self.assertTrue(
            {
                (math.floor(x), math.floor(y))
                for x, y in build_positions
            }.isdisjoint(water_tiles)
        )
        build_position_set = set(build_positions)
        egress_offsets = {
            Direction.NORTH: (0, -1),
            Direction.EAST: (1, 0),
            Direction.SOUTH: (0, 1),
            Direction.WEST: (-1, 0),
        }
        for action in registered:
            chest = Position.from_dict(action.payload["position"])
            offset_x, offset_y = egress_offsets[
                action.payload["egress_direction"]
            ]
            for distance in range(1, 7):
                self.assertNotIn(
                    (
                        chest.x + offset_x * distance,
                        chest.y + offset_y * distance,
                    ),
                    build_position_set,
                    action.id,
                )
        self.assertEqual(plan.anchor, Position(0.5, -96.5))
        pole_positions = [
            Position(0.5, -96.5),
            *(
                Position.from_dict(action.payload["position"])
                for action in plan.actions
                if action.type == "build"
                and action.payload.get("entity")
                == "medium-electric-pole"
            ),
        ]
        for action in plan.actions:
            if action.type != "build" or action.payload.get(
                "entity"
            ) not in {"inserter", "fast-inserter"}:
                continue
            position = Position.from_dict(action.payload["position"])
            self.assertTrue(
                any(
                    abs(position.x - pole.x) <= 3.5
                    and abs(position.y - pole.y) <= 3.5
                    for pole in pole_positions
                ),
                action.id,
            )
        reachable = {pole_positions[0]}
        remaining = set(pole_positions[1:])
        while remaining:
            newly_reachable = {
                candidate
                for candidate in remaining
                if any(
                    math.hypot(
                        candidate.x - connected.x,
                        candidate.y - connected.y,
                    )
                    <= 8.5 + 1e-9
                    for connected in reachable
                )
            }
            self.assertTrue(
                newly_reachable,
                "disconnected planned poles: "
                f"{sorted(remaining, key=lambda value: (value.y, value.x))}",
            )
            reachable.update(newly_reachable)
            remaining.difference_update(newly_reachable)

    def test_productive_uranium_mining_compiles_shared_fluid_field(self):
        entity_names = (
            "electric-mining-drill",
            "steel-chest",
            "transport-belt",
            "underground-belt",
            "inserter",
            "fast-inserter",
            "bulk-inserter",
            "medium-electric-pole",
            "pipe",
            "pipe-to-ground",
        )
        entities = [
            {
                "name": "electric-mining-drill",
                "type": "mining-drill",
                "mining_speed": 0.5,
                "collision_box": {
                    "left_top": {"x": -1.4, "y": -1.4},
                    "right_bottom": {"x": 1.4, "y": 1.4},
                },
                "fluidboxes": [
                    {
                        "index": 1,
                        "production_type": "none",
                        "pipe_connections": [
                            {
                                "positions": [
                                    {"x": -1, "y": 0},
                                    {"x": 0, "y": -1},
                                    {"x": 1, "y": 0},
                                    {"x": 0, "y": 1},
                                ],
                                "direction": Direction.WEST,
                            },
                            {
                                "positions": [
                                    {"x": 1, "y": 0},
                                    {"x": 0, "y": 1},
                                    {"x": -1, "y": 0},
                                    {"x": 0, "y": -1},
                                ],
                                "direction": Direction.EAST,
                            },
                            {
                                "positions": [
                                    {"x": 0, "y": 1},
                                    {"x": -1, "y": 0},
                                    {"x": 0, "y": -1},
                                    {"x": 1, "y": 0},
                                ],
                                "direction": Direction.SOUTH,
                            },
                        ],
                    }
                ],
            },
            {
                "name": "medium-electric-pole",
                "type": "electric-pole",
                "max_wire_distance": 9,
                "supply_area_distance": 3.5,
            },
            *(
                {
                    "name": name,
                    "type": (
                        "container"
                        if name == "steel-chest"
                        else "underground-belt"
                        if name == "underground-belt"
                        else "inserter"
                        if "inserter" in name
                        else name
                    ),
                }
                for name in entity_names
                if name
                not in {
                    "electric-mining-drill",
                    "medium-electric-pole",
                }
            ),
        ]
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [
                    {"name": name, "stack_size": 100}
                    for name in (*entity_names, "uranium-ore")
                ],
                "entities": entities,
                "resources": [
                    {
                        "name": "uranium-ore",
                        "mining_time": 2,
                        "required_fluid": "sulfuric-acid",
                        "fluid_amount": 10,
                        "products": [
                            {"name": "uranium-ore", "amount": 1},
                        ],
                    }
                ],
            }
        )
        spec = MissionSpec(
            "mission-uranium-mining",
            "Mine uranium.",
            "Uranium mining",
            1,
            "player",
            constraints={
                "planning_center": {"x": -150, "y": -700},
            },
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "uranium-zone",
                    "surface": "nauvis",
                    "left_top_x": -256,
                    "left_top_y": -900,
                    "right_bottom_x": 256,
                    "right_bottom_y": -500,
                },
            ),
            power_budget_kw=10000,
            area_budget_tiles=205000,
        )
        stage = MissionStage(
            "uranium-mining",
            spec.id,
            1,
            "construction",
            "Mine 450 uranium ore per minute.",
            verification={
                "domain": "mining",
                "output_rates": {"uranium-ore": 450},
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        samples = [
            {
                "position": {
                    "x": -167.5 + column * 5,
                    "y": -715 + row * 5,
                }
            }
            for row in range(7)
            for column in range(8)
        ]
        uranium_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            fluid_endpoints=[
                FluidEndpoint(
                    "sulfuric-acid-source",
                    "sulfuric-acid",
                    4500,
                    9001,
                    Position(-200.5, -700.5),
                    Direction.EAST,
                    "player",
                    "nauvis",
                    1,
                    connection_position=Position(-199.5, -700.5),
                    connection_direction=Direction.EAST,
                )
            ],
            site_context={
                "resource_samples_by_name": {
                    "uranium-ore": samples,
                },
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -144.5, "y": -656.5},
                        "electric_network_id": 1,
                    }
                ],
                "power_producers": [
                    {
                        "name": "electric-energy-interface",
                        "position": {"x": -144.5, "y": -656.5},
                        "electric_network_id": 1,
                    }
                ],
                "blockers": [],
                "water_rows": [],
                "water_coverage_complete": True,
            },
        )
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            entities=entity_names,
            surfaces=["nauvis"],
            technologies=[
                "uranium-processing",
                "mining-productivity-3",
                "bulk-inserter",
            ],
            modifiers={
                "mining_drill_productivity_bonus": 0.3,
            },
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )

        plan = MiningCapabilityPlanner(
            mission,
            stage,
            uranium_snapshot,
            catalog,
        ).compile(sketch, capabilities)

        self.assertEqual(plan.required_items["electric-mining-drill"], 24)
        self.assertEqual(plan.required_items["bulk-inserter"], 5)
        self.assertEqual(len(plan.work_packages), 2)
        self.assertGreater(plan.required_items["pipe-to-ground"], 0)
        endpoint_contracts = plan.verification.contracts["endpoints"]
        self.assertEqual(len(endpoint_contracts), 5)
        self.assertEqual(
            sum(
                endpoint["rate_per_minute"]
                for endpoint in endpoint_contracts
            ),
            450,
        )
        self.assertTrue(
            all(
                endpoint["rate_per_minute"] <= 120
                for endpoint in endpoint_contracts
            )
        )
        fluid_routes = plan.verification.contracts["fluid_routes"]
        self.assertEqual(len(fluid_routes), 24)
        self.assertTrue(
            all(route["action_ids"] for route in fluid_routes)
        )

    def test_smelting_compiler_consumes_ore_contracts_and_registers_plates(self):
        smelting_capability = CapabilitySnapshot.create(
            "player",
            10,
            recipes=["iron-plate", "copper-plate"],
            machines=["stone-furnace"],
            entities=[
                "stone-furnace",
                "steel-chest",
                "transport-belt",
                "underground-belt",
                "inserter",
                "fast-inserter",
                "long-handed-inserter",
                "medium-electric-pole",
            ],
            surfaces=["nauvis"],
        )
        spec = MissionSpec("mission-4", "Smelt plates.", "Smelting", 1, "player")
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -128,
                    "left_top_y": -128,
                    "right_bottom_x": 256,
                    "right_bottom_y": 128,
                },
            ),
            material_budget={
                "stone-furnace": 100,
                "steel-chest": 100,
                "transport-belt": 5000,
                "underground-belt": 1000,
                "inserter": 500,
                "fast-inserter": 500,
                "long-handed-inserter": 500,
                "medium-electric-pole": 500,
            },
            power_budget_kw=10000,
            area_budget_tiles=100000,
        )
        stage = MissionStage(
            "smelting",
            spec.id,
            1,
            "construction",
            "Smelt plates.",
            verification={
                "domain": "smelting",
                "output_rates": {
                    "iron-plate": 600,
                    "copper-plate": 240,
                },
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        endpoints = []
        unit_number = 1
        for item, count, start_y in (
            ("iron-ore", 11, -60),
            ("copper-ore", 3, 20),
            ("coal", 1, 60),
        ):
            for index in range(count):
                endpoint = {
                    "id": f"{item}-{index}",
                    "item": item,
                    "rate_per_minute": {
                        "iron-ore": 60,
                        "copper-ore": 90,
                        "coal": 120,
                    }[item],
                    "unit_number": unit_number,
                    "position": {
                        "x": -48.5,
                        "y": start_y + index * 4 + 0.5,
                    },
                    "direction": 4,
                    "force": "player",
                    "surface": "nauvis",
                    "owner_player": 1,
                }
                if item == "coal":
                    endpoint.update(
                        {
                            "egress_direction": Direction.EAST,
                            "egress_inserter_position": {
                                "x": -47.5,
                                "y": 60.5,
                            },
                            "egress_belt_position": {
                                "x": -46.5,
                                "y": 60.5,
                            },
                        }
                    )
                endpoints.append(endpoint)
                unit_number += 1
        smelting_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {"name": "medium-electric-pole", "position": {"x": -64.5, "y": 0.5}}
                ],
                "blockers": [
                    {
                        "name": "steel-chest",
                        "type": "container",
                        "position": value["position"],
                    }
                    for value in endpoints
                ]
                + [
                    {
                        "name": "medium-electric-pole",
                        "type": "electric-pole",
                        "position": {"x": -24.5, "y": -2.5},
                    }
                ],
            },
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "iron-plate",
                        "energy": 3.2,
                        "categories": ["smelting"],
                        "ingredients": [{"name": "iron-ore", "amount": 1}],
                        "products": [{"name": "iron-plate", "amount": 1}],
                    },
                    {
                        "name": "copper-plate",
                        "energy": 3.2,
                        "categories": ["smelting"],
                        "ingredients": [{"name": "copper-ore", "amount": 1}],
                        "products": [{"name": "copper-plate", "amount": 1}],
                    },
                ],
                "machines": [
                    {
                        "name": "stone-furnace",
                        "item": "stone-furnace",
                        "crafting_speed": 1,
                        "categories": ["smelting"],
                        "entity_type": "furnace",
                    }
                ],
                "items": [
                    {"name": name, "stack_size": 50}
                    for name in (
                        "stone-furnace",
                        "steel-chest",
                        "transport-belt",
                        "underground-belt",
                        "inserter",
                        "fast-inserter",
                        "long-handed-inserter",
                        "medium-electric-pole",
                    )
                ],
                "entities": [
                    {"name": "stone-furnace", "type": "furnace"},
                    {"name": "steel-chest", "type": "container"},
                    {"name": "transport-belt", "type": "transport-belt"},
                    {
                        "name": "underground-belt",
                        "type": "underground-belt",
                        "max_distance": 4,
                    },
                    {"name": "inserter", "type": "inserter"},
                    {"name": "fast-inserter", "type": "inserter"},
                    {
                        "name": "long-handed-inserter",
                        "type": "inserter",
                    },
                    {
                        "name": "medium-electric-pole",
                        "type": "electric-pole",
                        "max_wire_distance": 9,
                    },
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            smelting_capability,
            (),
        )
        planner = SmeltingCapabilityPlanner(
            mission,
            stage,
            smelting_snapshot,
            catalog,
        )
        supported, reasons = planner.supports(sketch, smelting_capability)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, smelting_capability)
        self.assertEqual(len(plan.actions), 1316)
        self.assertEqual(
            plan.revision_hash,
            "08ca6a639c25d63b3225785fc0b199913dfeba185ae3dba64b3da9e20869461c",
        )
        self.assertEqual(len(plan.work_packages), 2)
        self.assertEqual(plan.verification.domain, "smelting-outputs")
        compact_stage = replace(
            stage,
            id="smelting-compact",
            verification={
                "domain": "smelting",
                "output_rates": {
                    "iron-plate": 60,
                    "copper-plate": 30,
                },
            },
        )
        compact_mission = replace(mission, stages=(compact_stage,))
        compact_sketch = replace(
            sketch,
            id="smelting-compact-sketch",
            stage_id=compact_stage.id,
            strategy_preferences={
                **sketch.strategy_preferences,
                "source_aligned_rows": True,
                "compact_direct_outputs": True,
            },
        )
        compact_plan = SmeltingCapabilityPlanner(
            compact_mission,
            compact_stage,
            smelting_snapshot,
            catalog,
        ).compile(compact_sketch, smelting_capability)
        self.assertEqual(len(compact_plan.actions), 258)
        self.assertEqual(
            compact_plan.revision_hash,
            "c4c2e095cecf42bf179e2e76f9c1b2d0c250335d5e74f5766621fe2e367e0f37",
        )
        compact_furnaces = [
            action
            for action in compact_plan.actions
            if action.type == "build"
            and action.payload.get("entity") == "stone-furnace"
        ]
        compact_chests = [
            action
            for action in compact_plan.actions
            if action.type == "build"
            and action.payload.get("entity") == "steel-chest"
        ]
        compact_rows = sorted(
            {
                math.floor(
                    Position.from_dict(action.payload["position"]).y
                )
                for action in compact_furnaces
            }
        )
        self.assertEqual(len(compact_furnaces), 6)
        self.assertEqual(len(compact_chests), len(compact_furnaces))
        self.assertEqual(len(compact_rows), 2)
        self.assertGreaterEqual(compact_rows[1] - compact_rows[0], 60)
        self.assertFalse(
            any(
                action.type == "build"
                and action.payload.get("block_id", "").startswith(
                    "smelting-output-"
                )
                for action in compact_plan.actions
            )
        )
        self.assertGreater(plan.verification.warmup_ticks, 3600)
        self.assertGreaterEqual(
            plan.verification.deadline_ticks,
            plan.verification.warmup_ticks + 14400,
        )
        self.assertGreater(
            plan.mission_quote["internal_distribution_ticks"],
            0,
        )
        self.assertEqual(
            plan.verification.warmup_ticks,
            plan.mission_quote["input_transit_ticks"]
            + plan.mission_quote["internal_distribution_ticks"]
            + 7200,
        )
        register_actions = [
            action
            for action in plan.actions
            if action.type == "register_input"
        ]
        self.assertEqual(len(register_actions), 12)
        for action in register_actions:
            chest = Position.from_dict(action.payload["position"])
            self.assertEqual(
                action.payload["egress_direction"],
                Direction.SOUTH,
            )
            self.assertEqual(
                Position.from_dict(
                    action.payload["egress_inserter_position"]
                ),
                chest.offset(0, 1),
            )
            self.assertEqual(
                Position.from_dict(action.payload["egress_belt_position"]),
                chest.offset(0, 2),
            )
        self.assertEqual(
            {
                item: sum(
                    float(action.payload["rate_per_minute"])
                    for action in register_actions
                    if action.payload["item"] == item
                )
                for item in ("iron-plate", "copper-plate")
            },
            {"iron-plate": 600, "copper-plate": 240},
        )
        self.assertTrue(
            all(
                float(action.payload["rate_per_minute"]) <= 75
                for action in register_actions
            )
        )
        self.assertEqual(
            sorted(
                float(action.payload["rate_per_minute"])
                for action in register_actions
                if action.payload["item"] == "copper-plate"
            ),
            [56.25, 56.25, 56.25, 71.25],
        )
        for output_item in ("iron-plate", "copper-plate"):
            output_tiles = {
                (
                    math.floor(
                        Position.from_dict(action.payload["position"]).x
                    ),
                    math.floor(
                        Position.from_dict(action.payload["position"]).y
                    ),
                )
                for action in plan.actions
                if action.type == "build"
                and action.payload.get("entity") == "transport-belt"
                and action.payload.get("block_id")
                == f"smelting-output-{output_item}"
            }
            components: list[set[tuple[int, int]]] = []
            remaining = set(output_tiles)
            while remaining:
                pending = [remaining.pop()]
                component: set[tuple[int, int]] = set()
                while pending:
                    tile = pending.pop()
                    component.add(tile)
                    for neighbor in (
                        (tile[0] + 1, tile[1]),
                        (tile[0] - 1, tile[1]),
                        (tile[0], tile[1] + 1),
                        (tile[0], tile[1] - 1),
                    ):
                        if neighbor in remaining:
                            remaining.remove(neighbor)
                            pending.append(neighbor)
                components.append(component)
            item_registers = [
                action
                for action in register_actions
                if action.payload["item"] == output_item
            ]
            self.assertEqual(len(components), len(item_registers))
            collector_components = []
            for action in item_registers:
                chest = Position.from_dict(action.payload["position"])
                collector_tile = (
                    math.floor(chest.x),
                    math.floor(chest.y - 2),
                )
                matching = [
                    index
                    for index, component in enumerate(components)
                    if collector_tile in component
                ]
                self.assertEqual(len(matching), 1)
                collector_components.append(matching[0])
            self.assertEqual(
                len(set(collector_components)),
                len(item_registers),
            )
        self.assertEqual(
            {endpoint.item for endpoint in plan.input_endpoints},
            {"iron-ore", "copper-ore", "coal"},
        )
        coal_sources = [
            action
            for action in plan.actions
            if action.type == "build"
            and action.payload.get("block_id") == "source-coal-0"
        ]
        self.assertEqual(len(coal_sources), 1)
        self.assertEqual(
            len(
                {
                    (
                        action.payload["position"]["x"],
                        action.payload["position"]["y"],
                    )
                    for action in coal_sources
                }
            ),
            1,
        )
        self.assertIn(
            {"x": -47.5, "y": 60.5},
            [action.payload["position"] for action in coal_sources],
        )
        endpoints_by_id = {
            endpoint["id"]: endpoint
            for endpoint in endpoints
        }
        source_inserters = [
            action
            for action in plan.actions
            if action.type == "build"
            and action.payload.get("entity")
            in {"inserter", "fast-inserter"}
            and str(action.payload.get("block_id", "")).startswith(
                "source-"
            )
        ]
        for action in source_inserters:
            endpoint_id = str(action.payload["block_id"]).removeprefix(
                "source-"
            )
            endpoint = endpoints_by_id[endpoint_id]
            position = Position.from_dict(action.payload["position"])
            delta_x = position.x - float(endpoint["position"]["x"])
            delta_y = position.y - float(endpoint["position"]["y"])
            expected_direction = (
                Direction.WEST
                if delta_x > 0
                else Direction.EAST
                if delta_x < 0
                else Direction.NORTH
                if delta_y > 0
                else Direction.SOUTH
            )
            self.assertEqual(
                action.payload["direction"],
                expected_direction,
                action.id,
            )
        for action in plan.actions:
            if (
                action.type != "build"
                or action.payload.get("entity")
                not in {
                    "inserter",
                    "fast-inserter",
                    "long-handed-inserter",
                }
            ):
                continue
            block_id = str(action.payload.get("block_id", ""))
            if block_id.startswith("smelting-coal-feed-"):
                self.assertEqual(
                    action.payload["direction"],
                    Direction.EAST,
                    action.id,
                )
            elif any(
                marker in action.description
                for marker in (
                    " for feed:",
                    " for fuel:",
                    " for output:",
                    " for collect:",
                )
            ):
                self.assertEqual(
                    action.payload["direction"],
                    Direction.NORTH,
                    action.id,
                )
        coal_trunk = [
            action
            for action in plan.actions
            if action.payload.get("block_id") == "smelting-coal-trunk"
        ]
        self.assertEqual(len(coal_trunk), 17)
        self.assertEqual(
            len(
                [
                    action
                    for action in plan.actions
                    if str(action.payload.get("block_id", "")).startswith(
                        "smelting-coal-feed-"
                    )
                ]
            ),
            2,
        )
        furnaces = [
            action
            for action in plan.actions
            if action.type == "build"
            and action.payload.get("entity") == "stone-furnace"
        ]
        fuel_inserters = [
            action
            for action in plan.actions
            if action.type == "build"
            and action.payload.get("entity") == "long-handed-inserter"
            and " for fuel:coal." in action.description
        ]
        self.assertEqual(len(fuel_inserters), len(furnaces))
        self.assertFalse(
            any(
                "mixed-input:" in action.description
                for action in plan.actions
            )
        )
        actions_by_id = {action.id: action for action in plan.actions}
        for action in plan.actions:
            if action.type != "register_input":
                continue
            chest = Position.from_dict(action.payload["position"])
            source_position = Position.from_dict(
                action.payload["source_position"]
            )
            self.assertEqual(
                action.payload["source_mode"],
                "managed_output_buffer",
            )
            self.assertEqual(
                action.payload["source_direction"],
                Direction.NORTH,
            )
            self.assertEqual(source_position.offset(0, 1), chest)
            source_action = next(
                candidate
                for candidate in plan.actions
                if candidate.type == "build"
                and candidate.payload.get("entity")
                == action.payload["source_entity"]
                and candidate.payload.get("position")
                == action.payload["source_position"]
            )
            self.assertEqual(
                source_action.payload["direction"],
                action.payload["source_direction"],
            )
            output_chest_action = actions_by_id[action.depends_on[0]]
            self.assertIn(source_action.id, output_chest_action.depends_on)
            self.assertEqual(
                Position.from_dict(
                    action.payload["egress_inserter_position"]
                ),
                chest.offset(0, 1),
            )
            self.assertEqual(
                Position.from_dict(action.payload["egress_belt_position"]),
                chest.offset(0, 2),
            )
        self.assertNotIn(
            (-25, -3),
            {
                (
                    math.floor(
                        Position.from_dict(action.payload["position"]).x
                    ),
                    math.floor(
                        Position.from_dict(action.payload["position"]).y
                    ),
                )
                for action in plan.actions
                if action.type == "build"
            },
        )
        powered_positions = [Position(-64.5, 0.5)]
        protected_endpoint_egress = set()
        for endpoint in endpoints:
            if endpoint.get("egress_inserter_position"):
                protected_endpoint_egress.update(
                    {
                        (
                            math.floor(endpoint[key]["x"]),
                            math.floor(endpoint[key]["y"]),
                        )
                        for key in (
                            "egress_inserter_position",
                            "egress_belt_position",
                        )
                    }
                )
                continue
            protected_endpoint_egress.update(
                {
                    (
                        math.floor(endpoint["position"]["x"]) + offset_x,
                        math.floor(endpoint["position"]["y"]) + offset_y,
                    )
                    for axis_x, axis_y in (
                        (1, 0),
                        (-1, 0),
                        (0, 1),
                        (0, -1),
                    )
                    for distance in (1, 2)
                    for offset_x, offset_y in (
                        (axis_x * distance, axis_y * distance),
                    )
                }
            )
        for action in plan.actions:
            if (
                action.type == "build"
                and action.payload.get("entity") == "medium-electric-pole"
            ):
                position = Position.from_dict(action.payload["position"])
                self.assertNotIn(
                    (math.floor(position.x), math.floor(position.y)),
                    protected_endpoint_egress,
                )
                self.assertLessEqual(
                    min(
                        (position.x - pole.x) ** 2
                        + (position.y - pole.y) ** 2
                        for pole in powered_positions
                    ),
                    8.5**2,
                )
                powered_positions.append(position)
        inserter_positions = [
            Position.from_dict(action.payload["position"])
            for action in plan.actions
            if action.type == "build"
            and action.payload.get("entity")
            in {"inserter", "long-handed-inserter"}
        ]
        self.assertGreater(len(inserter_positions), 23)
        for position in inserter_positions:
            self.assertTrue(
                any(
                    abs(position.x - pole.x) <= 2.5
                    and abs(position.y - pole.y) <= 2.5
                    for pole in powered_positions
                ),
                f"inserter at {position} has no planned pole coverage",
            )
        belts_by_tile = {}
        for action in plan.actions:
            if (
                action.type != "build"
                or action.payload.get("entity") != "transport-belt"
            ):
                continue
            role = action.description.rsplit(" for ", 1)[-1].rstrip(".")
            item = role.split(":", 1)[-1]
            position = Position.from_dict(action.payload["position"])
            belts_by_tile[
                (math.floor(position.x), math.floor(position.y))
            ] = (item, int(action.payload["direction"]))
        for tile, (item, direction) in belts_by_tile.items():
            for neighbor in (
                (tile[0] + 1, tile[1]),
                (tile[0] - 1, tile[1]),
                (tile[0], tile[1] + 1),
                (tile[0], tile[1] - 1),
            ):
                neighbor_belt = belts_by_tile.get(neighbor)
                if neighbor_belt is None or neighbor_belt[0] == item:
                    continue
                neighbor_item, neighbor_direction = neighbor_belt
                vectors = {
                    Direction.NORTH: (0, -1),
                    Direction.EAST: (1, 0),
                    Direction.SOUTH: (0, 1),
                    Direction.WEST: (-1, 0),
                }
                vector = vectors[direction]
                neighbor_vector = vectors[neighbor_direction]
                self.assertNotEqual(
                    (tile[0] + vector[0], tile[1] + vector[1]),
                    neighbor,
                    f"{item} belt at {tile} discharges into "
                    f"{neighbor_item} at {neighbor}",
                )
                self.assertNotEqual(
                    (
                        neighbor[0] + neighbor_vector[0],
                        neighbor[1] + neighbor_vector[1],
                    ),
                    tile,
                    f"{neighbor_item} belt at {neighbor} discharges into "
                    f"{item} at {tile}",
                )

        input_rows: dict[int, list[int]] = {}
        for action in plan.actions:
            if (
                action.type != "build"
                or action.payload.get("entity") != "transport-belt"
                or "input-belt:" not in action.description
            ):
                continue
            position = Position.from_dict(action.payload["position"])
            input_rows.setdefault(math.floor(position.y), []).append(
                math.floor(position.x)
            )
        retry_blockers = [
            {
                "name": "rock-huge",
                "type": "simple-entity",
                "position": {
                    "x": min(columns) + 2.5,
                    "y": row_y + 0.5,
                },
            }
            for row_y, columns in sorted(input_rows.items())
        ]
        retry_context = dict(smelting_snapshot.site_context)
        retry_context["blockers"] = [
            *retry_context["blockers"],
            *retry_blockers,
        ]
        retry_plan = SmeltingCapabilityPlanner(
            mission,
            stage,
            replace(smelting_snapshot, site_context=retry_context),
            catalog,
        ).compile(sketch, smelting_capability)
        self.assertEqual(len(retry_plan.actions), 1319)
        self.assertEqual(
            retry_plan.revision_hash,
            "69833ae938dfb07e126e26ccc829db32f574f1ef34109f34d0b5839aa991244c",
        )
        initial_furnace_rows = {
            math.floor(Position.from_dict(action.payload["position"]).y)
            for action in plan.actions
            if action.type == "build"
            and action.payload.get("entity") == "stone-furnace"
        }
        retry_furnace_rows = {
            math.floor(Position.from_dict(action.payload["position"]).y)
            for action in retry_plan.actions
            if action.type == "build"
            and action.payload.get("entity") == "stone-furnace"
        }
        self.assertNotEqual(retry_furnace_rows, initial_furnace_rows)

        water_rows = [
            {
                "y": row_y,
                "start_x": min(columns),
                "end_x": max(columns),
            }
            for row_y, columns in sorted(input_rows.items())
        ]
        water_context = dict(smelting_snapshot.site_context)
        water_context.update(
            {
                "water_rows": water_rows,
                "water_coverage_complete": True,
            }
        )
        water_plan = SmeltingCapabilityPlanner(
            mission,
            stage,
            replace(smelting_snapshot, site_context=water_context),
            catalog,
        ).compile(sketch, smelting_capability)
        self.assertEqual(len(water_plan.actions), 1346)
        self.assertEqual(
            water_plan.revision_hash,
            "7947cc4fccd97c36e676e94e66e69753ba959063f93aa32506d374a3255378f1",
        )
        water_tiles = {
            (x, int(row["y"]))
            for row in water_rows
            for x in range(
                int(row["start_x"]),
                int(row["end_x"]) + 1,
            )
        }
        build_tiles = {
            (
                math.floor(
                    Position.from_dict(action.payload["position"]).x
                ),
                math.floor(
                    Position.from_dict(action.payload["position"]).y
                ),
            )
            for action in water_plan.actions
            if action.type == "build"
        }
        self.assertTrue(build_tiles.isdisjoint(water_tiles))

    def test_secondary_smelting_sizes_live_steel_and_brick_recipes(self):
        spec = MissionSpec(
            "mission-secondary-smelting",
            "Smelt steel and brick.",
            "Secondary smelting",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -64,
                    "left_top_y": -64,
                    "right_bottom_x": 128,
                    "right_bottom_y": 128,
                },
            ),
        )
        stage = MissionStage(
            "secondary-smelting",
            spec.id,
            1,
            "construction",
            "Smelt steel and brick.",
            verification={
                "domain": "smelting",
                "output_rates": {
                    "steel-plate": 60,
                    "stone-brick": 30,
                },
            },
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "steel-plate",
                        "energy": 16,
                        "categories": ["smelting"],
                        "ingredients": [{"name": "iron-plate", "amount": 5}],
                        "products": [{"name": "steel-plate", "amount": 1}],
                    },
                    {
                        "name": "stone-brick",
                        "energy": 3.2,
                        "categories": ["smelting"],
                        "ingredients": [{"name": "stone", "amount": 2}],
                        "products": [{"name": "stone-brick", "amount": 1}],
                    },
                ],
                "machines": [
                    {
                        "name": "stone-furnace",
                        "item": "stone-furnace",
                        "crafting_speed": 1,
                        "categories": ["smelting"],
                        "entity_type": "furnace",
                    }
                ],
            }
        )
        planner = SmeltingCapabilityPlanner(
            MissionState(spec, envelope, (stage,)),
            stage,
            snapshot(),
            catalog,
        )
        requirements = input_requirements(
            planner.stage,
            planner.catalog,
            "stone-furnace",
        )
        self.assertEqual(requirements["iron-plate"], 300)
        self.assertEqual(requirements["stone"], 60)
        self.assertAlmostEqual(requirements["coal"], 24.3)

    def test_fluid_compiler_uses_live_ports_and_registers_precursors(self):
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            recipes=[
                "basic-oil-processing",
                "plastic-bar",
                "sulfur",
            ],
            machines=["oil-refinery", "chemical-plant"],
            entities=[
                "pumpjack",
                "oil-refinery",
                "chemical-plant",
                "offshore-pump",
                "pipe",
                "pipe-to-ground",
                "transport-belt",
                "inserter",
                "steel-chest",
                "medium-electric-pole",
            ],
            surfaces=["nauvis"],
        )
        spec = MissionSpec(
            "mission-fluid",
            "Make chemical precursors.",
            "Fluid chemistry",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -256,
                    "left_top_y": -256,
                    "right_bottom_x": 256,
                    "right_bottom_y": 256,
                },
            ),
            material_budget={
                "pumpjack": 20,
                "oil-refinery": 20,
                "chemical-plant": 20,
                "offshore-pump": 5,
                "pipe": 2000,
                "pipe-to-ground": 500,
                "transport-belt": 1000,
                "inserter": 100,
                "steel-chest": 100,
                "medium-electric-pole": 500,
            },
            power_budget_kw=10000,
            area_budget_tiles=250000,
        )
        stage = MissionStage(
            "fluid-chemistry",
            spec.id,
            1,
            "construction",
            "Produce plastic and sulfur.",
            verification={
                "domain": "fluids-chemistry",
                "output_rates": {"plastic-bar": 180, "sulfur": 30},
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        coal_endpoint = {
            "id": "coal-output",
            "item": "coal",
            "rate_per_minute": 120,
            "unit_number": 101,
            "position": {"x": -180.5, "y": 80.5},
            "direction": 4,
            "force": "player",
            "surface": "nauvis",
            "owner_player": 1,
            "egress_direction": Direction.EAST,
            "egress_inserter_position": {"x": -179.5, "y": 80.5},
            "egress_belt_position": {"x": -178.5, "y": 80.5},
        }
        exhausted_coal_endpoint = {
            **coal_endpoint,
            "id": "coal-exhausted",
            "unit_number": 100,
            "position": {"x": -220.5, "y": 80.5},
            "available_rate_per_minute": 0,
            "egress_direction": Direction.EAST,
            "egress_inserter_position": {"x": -219.5, "y": 80.5},
            "egress_belt_position": {"x": -218.5, "y": 80.5},
        }
        fluid_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=[exhausted_coal_endpoint, coal_endpoint],
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -200.5, "y": -100.5},
                    }
                ],
                "resource_samples_by_name": {
                    "crude-oil": [
                        {
                            "position": {
                                "x": -180.5 + (index % 5) * 8,
                                "y": -72.5 + (index // 5) * 8,
                            }
                        }
                        for index in range(15)
                    ]
                },
                "offshore_pump_placements": [
                    {
                        "position": {"x": -210.5, "y": -124.5},
                        "direction": 0,
                    }
                ],
                "blockers": [
                    {
                        "name": "steel-chest",
                        "type": "container",
                        "position": coal_endpoint["position"],
                    },
                    {
                        "name": "electric-mining-drill",
                        "type": "mining-drill",
                        "position": {"x": -176.5, "y": 80.5},
                        "bounding_box": {
                            "left_top": {"x": -177.9, "y": 79.1},
                            "right_bottom": {
                                "x": -175.1,
                                "y": 81.9,
                            },
                        },
                    },
                    {
                        "name": "steel-chest",
                        "type": "container",
                        "position": exhausted_coal_endpoint["position"],
                    },
                    *[
                        {
                            "name": "transport-belt",
                            "type": "transport-belt",
                            "position": {
                                "x": -220.5 + offset_x,
                                "y": 80.5 + offset_y,
                            },
                        }
                        for offset_x, offset_y in (
                            (1, 0),
                            (2, 0),
                            (-1, 0),
                            (-2, 0),
                            (0, 1),
                            (0, 2),
                            (0, -1),
                            (0, -2),
                        )
                    ],
                ],
            },
        )
        chemical_input_one = {
            "positions": [
                {"x": -1, "y": -1},
                {"x": 1, "y": -1},
                {"x": 1, "y": 1},
                {"x": -1, "y": 1},
            ],
            "direction": 0,
        }
        chemical_input_two = {
            "positions": [
                {"x": 1, "y": -1},
                {"x": 1, "y": 1},
                {"x": -1, "y": 1},
                {"x": -1, "y": -1},
            ],
            "direction": 0,
        }
        refinery_input_one = {
            "positions": [
                {"x": -1, "y": 2},
                {"x": -2, "y": -1},
                {"x": 1, "y": -2},
                {"x": 2, "y": 1},
            ],
            "direction": 8,
        }
        refinery_input_two = {
            "positions": [
                {"x": 1, "y": 2},
                {"x": -2, "y": 1},
                {"x": -1, "y": -2},
                {"x": 2, "y": -1},
            ],
            "direction": 8,
        }
        refinery_output_one = {
            "positions": [
                {"x": -2, "y": -2},
                {"x": 2, "y": -2},
                {"x": 2, "y": 2},
                {"x": -2, "y": 2},
            ],
            "direction": 0,
        }
        refinery_output_two = {
            "positions": [
                {"x": 0, "y": -2},
                {"x": 2, "y": 0},
                {"x": 0, "y": 2},
                {"x": -2, "y": 0},
            ],
            "direction": 0,
        }
        refinery_output_three = {
            "positions": [
                {"x": 2, "y": -2},
                {"x": 2, "y": 2},
                {"x": -2, "y": 2},
                {"x": -2, "y": -2},
            ],
            "direction": 0,
        }
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "basic-oil-processing",
                        "energy": 5,
                        "categories": ["oil-processing"],
                        "ingredients": [
                            {
                                "name": "crude-oil",
                                "amount": 100,
                                "type": "fluid",
                                "fluidbox_index": 2,
                            }
                        ],
                        "products": [
                            {
                                "name": "petroleum-gas",
                                "amount": 45,
                                "type": "fluid",
                                "fluidbox_index": 3,
                            }
                        ],
                    },
                    {
                        "name": "plastic-bar",
                        "energy": 1,
                        "categories": ["chemistry"],
                        "ingredients": [
                            {"name": "coal", "amount": 1},
                            {
                                "name": "petroleum-gas",
                                "amount": 20,
                                "type": "fluid",
                            },
                        ],
                        "products": [{"name": "plastic-bar", "amount": 2}],
                    },
                    {
                        "name": "sulfur",
                        "energy": 1,
                        "categories": ["chemistry"],
                        "ingredients": [
                            {"name": "water", "amount": 30, "type": "fluid"},
                            {
                                "name": "petroleum-gas",
                                "amount": 30,
                                "type": "fluid",
                            },
                        ],
                        "products": [{"name": "sulfur", "amount": 2}],
                    },
                ],
                "machines": [
                    {
                        "name": "oil-refinery",
                        "item": "oil-refinery",
                        "crafting_speed": 1,
                        "categories": ["oil-processing"],
                        "entity_type": "assembling-machine",
                        "collision_box": {
                            "left_top": {"x": -2.4, "y": -2.4},
                            "right_bottom": {"x": 2.4, "y": 2.4},
                        },
                        "energy_usage_kw": 420,
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "input",
                                "pipe_connections": [refinery_input_one],
                            },
                            {
                                "index": 2,
                                "production_type": "input",
                                "pipe_connections": [refinery_input_two],
                            },
                            {
                                "index": 3,
                                "production_type": "output",
                                "pipe_connections": [refinery_output_one],
                            },
                            {
                                "index": 4,
                                "production_type": "output",
                                "pipe_connections": [refinery_output_two],
                            },
                            {
                                "index": 5,
                                "production_type": "output",
                                "pipe_connections": [refinery_output_three],
                            },
                        ],
                    },
                    {
                        "name": "chemical-plant",
                        "item": "chemical-plant",
                        "crafting_speed": 1,
                        "categories": ["chemistry"],
                        "energy_usage_kw": 210,
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "input",
                                "pipe_connections": [chemical_input_one],
                            },
                            {
                                "index": 2,
                                "production_type": "input",
                                "pipe_connections": [chemical_input_two],
                            },
                        ],
                    },
                ],
                "items": [
                    {"name": name, "stack_size": 50}
                    for name in (
                        "pumpjack",
                        "oil-refinery",
                        "chemical-plant",
                        "offshore-pump",
                        "pipe",
                        "pipe-to-ground",
                        "transport-belt",
                        "inserter",
                        "steel-chest",
                        "medium-electric-pole",
                    )
                ],
                "entities": [
                    {
                        "name": "pumpjack",
                        "type": "mining-drill",
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "output",
                                "pipe_connections": [
                                    {
                                        "positions": [
                                            {"x": 1, "y": -1},
                                            {"x": 1, "y": -1},
                                            {"x": -1, "y": 1},
                                            {"x": -1, "y": 1},
                                        ],
                                        "direction": 0,
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "name": "offshore-pump",
                        "type": "offshore-pump",
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "output",
                                "pipe_connections": [
                                    {
                                        "positions": [
                                            {"x": 0, "y": 0},
                                            {"x": 0, "y": 0},
                                            {"x": 0, "y": 0},
                                            {"x": 0, "y": 0},
                                        ],
                                        "direction": 8,
                                    }
                                ],
                            }
                        ],
                    },
                    {"name": "oil-refinery", "type": "assembling-machine"},
                    {"name": "chemical-plant", "type": "assembling-machine"},
                    {"name": "pipe", "type": "pipe"},
                    {"name": "pipe-to-ground", "type": "pipe-to-ground"},
                    {"name": "transport-belt", "type": "transport-belt"},
                    {"name": "inserter", "type": "inserter"},
                    {"name": "steel-chest", "type": "container"},
                    {
                        "name": "medium-electric-pole",
                        "type": "electric-pole",
                        "supply_area_distance": 3.5,
                        "max_wire_distance": 9,
                    },
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )
        planner = FluidChemistryCapabilityPlanner(
            mission,
            stage,
            fluid_snapshot,
            catalog,
        )
        refinery = catalog.machines["oil-refinery"]
        refinery_recipe = catalog.recipes["basic-oil-processing"]
        self.assertEqual(
            planner.infrastructure.recipe_fluid_connection(
                refinery,
                refinery_recipe,
                "crude-oil",
                Position(0.5, 0.5),
                production_type="input",
                prefer="west",
                direction=Direction.EAST,
            )[0],
            Position(-2.5, 1.5),
        )
        self.assertEqual(
            planner.infrastructure.recipe_fluid_connection(
                refinery,
                refinery_recipe,
                "petroleum-gas",
                Position(0.5, 0.5),
                production_type="output",
                prefer="east",
                direction=Direction.EAST,
            )[0],
            Position(3.5, 2.5),
        )
        supported, reasons = planner.supports(sketch, capabilities)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(
            {endpoint.id for endpoint in plan.input_endpoints},
            {"coal-output"},
        )
        coal_source = next(
            action
            for action in plan.actions
            if action.payload.get("block_id") == "source-coal-output"
        )
        self.assertEqual(
            coal_source.payload["position"],
            coal_endpoint["egress_inserter_position"],
        )
        self.assertEqual(
            coal_source.payload["direction"],
            Direction.WEST,
        )
        self.assertEqual(
            [
                action.id
                for action in plan.actions
                if action.type == "build"
                and action.payload.get("position")
                == coal_source.payload["position"]
            ],
            [coal_source.id],
        )
        self.assertEqual(plan.verification.domain, "fluid-chemistry-outputs")
        self.assertEqual(
            {
                action.payload["item"]
                for action in plan.actions
                if action.type == "register_input"
            },
            {"plastic-bar", "sulfur"},
        )
        for action in plan.actions:
            if action.type != "register_input":
                continue
            chest_position = Position.from_dict(action.payload["position"])
            self.assertEqual(
                action.payload["egress_direction"],
                Direction.EAST,
            )
            self.assertEqual(
                Position.from_dict(
                    action.payload["egress_inserter_position"]
                ),
                chest_position.offset(1, 0),
            )
            self.assertEqual(
                Position.from_dict(action.payload["egress_belt_position"]),
                chest_position.offset(2, 0),
            )
        self.assertEqual(plan.required_items["oil-refinery"], 6)
        self.assertEqual(plan.required_items["chemical-plant"], 3)
        self.assertEqual(plan.required_items["pumpjack"], 12)
        self.assertGreater(plan.required_items["pipe-to-ground"], 0)
        self.assertEqual(len(plan.work_packages), 2)
        deferred_machines = [
            action
            for action in plan.actions
            if action.type == "build"
            and action.payload.get("entity")
            in {"oil-refinery", "chemical-plant"}
        ]
        commissioning = [
            action
            for action in plan.actions
            if action.type == "set_recipe"
        ]
        self.assertTrue(deferred_machines)
        self.assertTrue(
            all(action.payload.get("defer_recipe") for action in deferred_machines)
        )
        self.assertEqual(len(commissioning), len(deferred_machines))
        infrastructure_terminals = {
            action.id
            for action in plan.actions
            if not action.id.startswith("commission-")
        } - {
            dependency
            for action in plan.actions
            if not action.id.startswith("commission-")
            for dependency in action.depends_on
        }
        self.assertTrue(infrastructure_terminals)
        self.assertTrue(
            all(
                set(action.depends_on) == infrastructure_terminals
                for action in commissioning
            )
        )
        pipe_fluids = {
            action.payload["fluid"]
            for action in plan.actions
            if action.payload.get("entity") == "pipe"
        }
        self.assertEqual(
            pipe_fluids,
            {"crude-oil", "petroleum-gas", "water"},
        )
        coal_trunk = [
            action
            for action in plan.actions
            if action.payload.get("block_id") == "chemistry-input-coal"
            and action.payload.get("entity") == "transport-belt"
        ]
        self.assertGreater(len(coal_trunk), 1)
        self.assertEqual(
            {action.payload["direction"] for action in coal_trunk},
            {Direction.NORTH},
        )
        pole_positions = [
            Position(-200.5, -100.5),
            *(
                Position.from_dict(action.payload["position"])
                for action in plan.actions
                if action.payload.get("entity") == "medium-electric-pole"
            ),
        ]
        for action in plan.actions:
            if not str(action.payload.get("entity", "")).endswith("inserter"):
                continue
            position = Position.from_dict(action.payload["position"])
            self.assertTrue(
                any(
                    abs(position.x - pole.x) <= 3.5
                    and abs(position.y - pole.y) <= 3.5
                    for pole in pole_positions
                ),
                action.id,
            )
        action_by_id = {action.id: action for action in plan.actions}
        for route in plan.verification.contracts["fluid_routes"]:
            route_actions = [
                action_by_id[action_id]
                for action_id in route["action_ids"]
            ]
            for left_action, right_action in zip(
                route_actions,
                route_actions[1:], strict=False,
            ):
                left = Position.from_dict(left_action.payload["position"])
                right = Position.from_dict(right_action.payload["position"])
                distance = abs(left.x - right.x) + abs(left.y - right.y)
                if distance == 1:
                    continue
                self.assertEqual(
                    {
                        left_action.payload["entity"],
                        right_action.payload["entity"],
                    },
                    {"pipe-to-ground"},
                    route["id"],
                )
                self.assertLessEqual(distance, 10, route["id"])
        # A plain "90 plastic per minute" order, with no petroleum gas
        # registered, is this planner's job too: it starts from the crude.
        order = replace(
            stage,
            id="production",
            verification={
                "domain": "generic-production-v1",
                "target_item": "plastic-bar",
                "target_rate_per_minute": 90.0,
            },
        )
        dry_site = {
            key: value
            for key, value in fluid_snapshot.site_context.items()
            if key != "offshore_pump_placements"
        }
        dry_capabilities = replace(
            capabilities,
            entities=tuple(
                value for value in capabilities.entities if value != "offshore-pump"
            ),
        )

        def order_planner(world):
            order_mission = MissionState(spec, envelope, (order,))
            return (
                FluidChemistryCapabilityPlanner(order_mission, order, world, catalog),
                RuleBasedMissionStrategist().plan_sketch(
                    order_mission, order, dry_capabilities, ()
                ),
            )

        dry_world = replace(fluid_snapshot, site_context=dry_site)
        order_plan_owner, order_sketch = order_planner(dry_world)
        supported, reasons = order_plan_owner.supports(order_sketch, dry_capabilities)
        self.assertTrue(supported, reasons)
        order_plan = order_plan_owner.compile(order_sketch, dry_capabilities)
        self.assertEqual(order_plan.required_items["chemical-plant"], 1)
        self.assertEqual(order_plan.required_items["oil-refinery"], 2)
        self.assertEqual(order_plan.required_items["pumpjack"], 4)
        self.assertNotIn("offshore-pump", order_plan.required_items)
        self.assertEqual(
            {
                action.payload["fluid"]
                for action in order_plan.actions
                if action.type == "register_fluid"
            },
            {"crude-oil", "petroleum-gas"},
        )
        self.assertEqual(
            [
                (target.item, target.target_rate_per_minute)
                for target in order_plan.verification.targets
            ],
            [("plastic-bar", 90.0)],
        )

        # With a gas supply registered the mixed planner pipes it in instead.
        piped, _ = order_planner(
            replace(
                dry_world,
                fluid_endpoints=[{"id": "gas", "fluid": "petroleum-gas"}],
            )
        )
        supported, reasons = piped.supports(order_sketch, dry_capabilities)
        self.assertFalse(supported)
        self.assertIn("is not fluid chemistry", reasons[0])

        # No crude in reach is a refusal that says what is missing.
        barren, _ = order_planner(
            replace(
                dry_world,
                site_context={**dry_site, "resource_samples_by_name": {}},
            )
        )
        supported, reasons = barren.supports(order_sketch, dry_capabilities)
        self.assertFalse(supported)
        self.assertIn("needs 4 crude-oil wells within reach", " ".join(reasons))
        self.assertEqual(
            [action.to_dict() for action in plan.actions],
            [
                action.to_dict()
                for action in planner.compile(sketch, capabilities).actions
            ],
        )

    def test_water_fed_assembly_compiles_concrete_from_live_contracts(self):
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            recipes=["concrete"],
            machines=["assembling-machine-2"],
            entities=[
                "assembling-machine-2",
                "offshore-pump",
                "pipe",
                "pipe-to-ground",
                "transport-belt",
                "fast-inserter",
                "long-handed-inserter",
                "steel-chest",
                "medium-electric-pole",
            ],
            surfaces=["nauvis"],
        )
        spec = MissionSpec(
            "mission-concrete",
            "Produce concrete.",
            "Concrete",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -160,
                    "left_top_y": -160,
                    "right_bottom_x": 256,
                    "right_bottom_y": 160,
                },
            ),
            material_budget={
                "assembling-machine-2": 20,
                "offshore-pump": 5,
                "pipe": 1000,
                "pipe-to-ground": 100,
                "transport-belt": 1000,
                "fast-inserter": 100,
                "long-handed-inserter": 100,
                "steel-chest": 40,
                "medium-electric-pole": 200,
            },
            power_budget_kw=10000,
            area_budget_tiles=100000,
        )
        stage = MissionStage(
            "concrete",
            spec.id,
            1,
            "construction",
            "Produce 60 concrete per minute.",
            verification={
                "domain": "water-fed-assembly",
                "output_rates": {"concrete": 60.0},
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        endpoints = [
            {
                "id": "iron-ore-input",
                "item": "iron-ore",
                "rate_per_minute": 120,
                "unit_number": 101,
                "position": {"x": -48.5, "y": 0.5},
                "direction": 4,
                "force": "player",
                "surface": "nauvis",
                "owner_player": 1,
            },
            {
                "id": "brick-input",
                "item": "stone-brick",
                "rate_per_minute": 120,
                "unit_number": 102,
                "position": {"x": -48.5, "y": 32.5},
                "direction": 4,
                "force": "player",
                "surface": "nauvis",
                "owner_player": 1,
            },
        ]
        concrete_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -72.5, "y": -48.5},
                    }
                ],
                "blockers": [
                    {
                        "name": "steel-chest",
                        "type": "container",
                        "position": endpoint["position"],
                    }
                    for endpoint in endpoints
                ],
                "water_samples": [
                    {"x": -112, "y": -96, "tile": "water"}
                ],
                "offshore_pump_placements": [
                    {
                        "name": "offshore-pump",
                        "position": {"x": -108.5, "y": -92.5},
                        "direction": Direction.SOUTH,
                    }
                ],
            },
        )
        machine_input = {
            "positions": [
                {"x": 0, "y": -1},
                {"x": 1, "y": 0},
                {"x": 0, "y": 1},
                {"x": -1, "y": 0},
            ],
            "direction": Direction.NORTH,
        }
        offshore_output = {
            "positions": [
                {"x": 0, "y": 0},
                {"x": 0, "y": 0},
                {"x": 0, "y": 0},
                {"x": 0, "y": 0},
            ],
            "direction": Direction.SOUTH,
        }
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "concrete",
                        "energy": 10,
                        "categories": ["crafting-with-fluid"],
                        "ingredients": [
                            {"name": "iron-ore", "amount": 1},
                            {"name": "stone-brick", "amount": 5},
                            {"name": "water", "amount": 100, "type": "fluid"},
                        ],
                        "products": [{"name": "concrete", "amount": 10}],
                    }
                ],
                "machines": [
                    {
                        "name": "assembling-machine-2",
                        "item": "assembling-machine-2",
                        "crafting_speed": 0.75,
                        "categories": ["crafting-with-fluid"],
                        "energy_usage_kw": 150,
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "input",
                                "pipe_connections": [machine_input],
                            }
                        ],
                    }
                ],
                "items": [
                    {"name": name, "stack_size": 50}
                    for name in capabilities.entities
                ],
                "entities": [
                    {
                        "name": "assembling-machine-2",
                        "item": "assembling-machine-2",
                        "type": "assembling-machine",
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "input",
                                "pipe_connections": [machine_input],
                            }
                        ],
                    },
                    {
                        "name": "offshore-pump",
                        "type": "offshore-pump",
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "output",
                                "pipe_connections": [offshore_output],
                            }
                        ],
                    },
                    {"name": "pipe", "type": "pipe"},
                    {"name": "pipe-to-ground", "type": "pipe-to-ground"},
                    {"name": "transport-belt", "type": "transport-belt"},
                    {"name": "fast-inserter", "type": "inserter"},
                    {"name": "steel-chest", "type": "container"},
                    {
                        "name": "medium-electric-pole",
                        "type": "electric-pole",
                        "supply_area_distance": 3.5,
                        "max_wire_distance": 9,
                    },
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )
        planner = WaterFedAssemblyCapabilityPlanner(
            mission,
            stage,
            concrete_snapshot,
            catalog,
        )
        supported, reasons = planner.supports(sketch, capabilities)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(plan.verification.domain, "water-fed-assembly-outputs")
        self.assertEqual(
            {
                action.payload["item"]
                for action in plan.actions
                if action.type == "register_input"
            },
            {"concrete"},
        )
        self.assertEqual(
            {
                endpoint.item
                for endpoint in plan.input_endpoints
            },
            {"iron-ore", "stone-brick"},
        )
        self.assertEqual(
            {
                action.payload.get("fluid")
                for action in plan.actions
                if action.payload.get("entity") in {"pipe", "pipe-to-ground"}
            },
            {"water"},
        )
        self.assertEqual(len(plan.work_packages), 2)

    def test_science_lab_compiler_uses_current_poles_and_registered_outputs(self):
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            entities=[
                "lab",
                "transport-belt",
                "inserter",
                "small-electric-pole",
            ],
            surfaces=["nauvis"],
        )
        spec = MissionSpec("mission-5", "Run research.", "Labs", 1, "player")
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -1024,
                    "left_top_y": -2560,
                    "right_bottom_x": 1024,
                    "right_bottom_y": 512,
                },
            ),
            material_budget={
                "lab": 20,
                "transport-belt": 2000,
                "inserter": 200,
                "small-electric-pole": 200,
            },
            power_budget_kw=10000,
            area_budget_tiles=100000,
        )
        stage = MissionStage(
            "science-labs",
            spec.id,
            1,
            "construction",
            "Feed automation science to labs.",
            verification={
                "domain": "science-labs",
                "science_items": ("automation-science-pack",),
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        endpoint = {
            "id": "automation-output",
            "item": "automation-science-pack",
            "rate_per_minute": 60,
            "unit_number": 101,
            "position": {"x": 250.5, "y": -606.5},
            "direction": 4,
            "force": "player",
            "surface": "nauvis",
            "owner_player": 1,
        }
        lab_snapshot = WorldSnapshot(
            10,
            [
                PlayerSnapshot(
                    1,
                    "ted",
                    "player",
                    "nauvis",
                    Position(0, -512),
                )
            ],
            input_endpoints=[endpoint],
            site_context={
                "center": {"x": 0, "y": -512},
                "radius": 256,
                "power_poles": [
                    {
                        "name": "small-electric-pole",
                        "position": {"x": -64.5, "y": -632.5},
                    }
                ],
                "blockers": [
                    {
                        "name": "steel-chest",
                        "type": "container",
                        "position": endpoint["position"],
                    }
                ],
            },
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [
                    {"name": name, "stack_size": 50}
                    for name in (
                        "lab",
                        "transport-belt",
                        "inserter",
                        "small-electric-pole",
                    )
                ],
                "entities": [
                    {"name": "lab", "type": "lab"},
                    {"name": "transport-belt", "type": "transport-belt"},
                    {"name": "inserter", "type": "inserter"},
                    {
                        "name": "small-electric-pole",
                        "type": "electric-pole",
                        "supply_area_distance": 2.5,
                        "max_wire_distance": 7.5,
                    },
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )
        planner = ScienceLabCapabilityPlanner(
            mission,
            stage,
            lab_snapshot,
            catalog,
        )
        supported, reasons = planner.supports(sketch, capabilities)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(
            len(
                [
                    action
                    for action in plan.actions
                    if action.payload.get("entity") == "lab"
                ]
            ),
            8,
        )
        self.assertEqual(len(plan.work_packages), 2)
        self.assertEqual(plan.verification.domain, "science-labs")
        self.assertEqual(plan.verification.deadline_ticks, 21600)
        self.assertEqual(
            {endpoint.item for endpoint in plan.input_endpoints},
            {"automation-science-pack"},
        )
        source_inserters = [
            action
            for action in plan.actions
            if str(action.payload.get("role", "")).startswith("science-source:")
        ]
        self.assertTrue(source_inserters)
        self.assertTrue(
            all(
                action.payload.get("filter_item")
                == "automation-science-pack"
                for action in source_inserters
            )
        )
        science_belts = [
            action
            for action in plan.actions
            if action.payload.get("entity")
            in {"transport-belt", "underground-belt"}
            and str(action.payload.get("role", "")).startswith(
                ("science-belt:", "science-route:")
            )
        ]
        self.assertTrue(science_belts)
        self.assertTrue(
            all(
                action.payload.get("material_item")
                == "automation-science-pack"
                for action in science_belts
            )
        )
        local_belts = [
            action
            for action in science_belts
            if str(action.payload.get("role", "")).startswith("science-belt:")
        ]
        route_belts = [
            action
            for action in science_belts
            if str(action.payload.get("role", "")).startswith("science-route:")
        ]
        upstream_x = max(
            float(action.payload["position"]["x"]) for action in local_belts
        )
        self.assertTrue(
            all(
                action.payload["direction"] == Direction.WEST
                for action in local_belts
            )
        )
        self.assertTrue(
            any(
                abs(float(action.payload["position"]["x"]) - upstream_x) <= 1
                for action in route_belts
            )
        )
        build_positions = [
            Position.from_dict(action.payload["position"])
            for action in plan.actions
            if action.type == "build"
        ]
        self.assertTrue(build_positions)
        self.assertTrue(
            all(
                -255 <= position.x <= 255
                and -767 <= position.y <= -257
                for position in build_positions
            )
        )
        self.assertLess(abs(plan.anchor.y - endpoint["position"]["y"]), 200)

        compact_stage = replace(
            stage,
            verification={
                **stage.verification,
                "lab_count": 1,
            },
        )
        compact_mission = replace(
            mission,
            stages=(compact_stage,),
        )
        compact_sketch = RuleBasedMissionStrategist().plan_sketch(
            compact_mission,
            compact_stage,
            capabilities,
            (),
        )
        compact_plan = ScienceLabCapabilityPlanner(
            compact_mission,
            compact_stage,
            lab_snapshot,
            catalog,
        ).compile(compact_sketch, capabilities)
        self.assertEqual(
            sum(
                action.payload.get("entity") == "lab"
                for action in compact_plan.actions
            ),
            1,
        )
        self.assertEqual(compact_plan.mission_quote["power_kw"], 86.0)

    def test_rocket_launch_plan_binds_existing_silo_identity(self):
        spec = MissionSpec(
            "rocket-mission",
            "Launch one rocket.",
            "Rocket launch",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "launch-zone",
                    "surface": "nauvis",
                    "left_top_x": -64,
                    "left_top_y": -64,
                    "right_bottom_x": 128,
                    "right_bottom_y": 128,
                },
            ),
            material_budget={},
            power_budget_kw=1000,
            area_budget_tiles=10000,
        )
        stage = MissionStage(
            "rocket-launch",
            spec.id,
            1,
            "construction",
            "Launch one rocket.",
            verification={"domain": "rocket-launch"},
        )
        mission = MissionState(spec, envelope, (stage,))
        live_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            site_context={
                "blockers": [
                    {
                        "name": "rocket-silo",
                        "type": "rocket-silo",
                        "unit_number": 4242,
                        "force": "player",
                        "position": {"x": 24, "y": 0},
                    }
                ]
            },
        )
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            surfaces=["nauvis"],
            technologies=["rocket-silo"],
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )
        planner = RocketLaunchCapabilityPlanner(
            mission,
            stage,
            live_snapshot,
            PrototypeCatalog.from_dict({}),
        )
        supported, reasons = planner.supports(sketch, capabilities)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(len(plan.actions), 1)
        self.assertEqual(plan.actions[0].type, "launch_rocket")
        self.assertEqual(plan.actions[0].payload["unit_number"], 4242)
        self.assertEqual(plan.verification.domain, "rocket-launch")
        self.assertEqual(plan.verification.contracts["silo_unit_number"], 4242)
        self.assertEqual(plan.work_packages[0].action_ids, ("launch-rocket-0001",))
        self.assertEqual(plan.required_items, {})

    def test_rocket_construction_compiles_live_recipe_and_supply_handoff(self):
        spec = MissionSpec(
            "rocket-construction-mission",
            "Build and charge a rocket silo.",
            "Rocket construction",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "rocket-zone",
                    "surface": "nauvis",
                    "left_top_x": -256,
                    "left_top_y": -192,
                    "right_bottom_x": 256,
                    "right_bottom_y": 192,
                },
            ),
            material_budget={
                "rocket-silo": 1,
                "transport-belt": 2000,
                "fast-inserter": 100,
                "medium-electric-pole": 300,
            },
            power_budget_kw=10000,
            area_budget_tiles=200000,
        )
        stage = MissionStage(
            "rocket-construction",
            spec.id,
            1,
            "construction",
            "Build and charge a rocket silo.",
            verification={
                "domain": "rocket-construction",
                "rocket_part_rate_per_minute": 10,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        endpoints = [
            {
                "id": f"{item}-output",
                "item": item,
                "rate_per_minute": rate,
                "unit_number": 200 + index,
                "position": {"x": -112.5, "y": -72.5 + index * 28},
                "direction": Direction.EAST,
                "force": "player",
                "surface": "nauvis",
                "owner_player": 1,
            }
            for index, (item, rate) in enumerate(
                (
                    ("processing-unit", 20),
                    ("low-density-structure", 15),
                    ("rocket-fuel", 10),
                    ("rocket-silo", 0.1),
                )
            )
        ]
        live_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -96.5, "y": -112.5},
                    }
                ],
                "blockers": [
                    {
                        "name": "steel-chest",
                        "type": "container",
                        "position": endpoint["position"],
                    }
                    for endpoint in endpoints
                ],
            },
        )
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            recipes=["rocket-part"],
            machines=["rocket-silo"],
            entities=[
                "rocket-silo",
                "transport-belt",
                "fast-inserter",
                "medium-electric-pole",
            ],
            surfaces=["nauvis"],
            technologies=["rocket-silo"],
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "rocket-part",
                        "energy": 3,
                        "categories": ["rocket-building"],
                        "ingredients": [
                            {"name": "processing-unit", "amount": 1},
                            {
                                "name": "low-density-structure",
                                "amount": 1,
                            },
                            {"name": "rocket-fuel", "amount": 1},
                        ],
                        "products": [
                            {"name": "rocket-part", "amount": 1}
                        ],
                    }
                ],
                "machines": [
                    {
                        "name": "rocket-silo",
                        "item": "rocket-silo",
                        "crafting_speed": 1,
                        "categories": ["rocket-building"],
                        "energy_usage_kw": 250,
                        "entity_type": "rocket-silo",
                        "collision_box": {
                            "left_top": {"x": -4.4, "y": -4.4},
                            "right_bottom": {"x": 4.4, "y": 4.4},
                        },
                        "rocket_parts_required": 100,
                    }
                ],
                "items": [
                    {"name": "rocket-silo", "stack_size": 1},
                    {"name": "transport-belt", "stack_size": 100},
                    {"name": "fast-inserter", "stack_size": 50},
                    {
                        "name": "medium-electric-pole",
                        "stack_size": 50,
                    },
                ],
                "entities": [
                    {
                        "name": "rocket-silo",
                        "item": "rocket-silo",
                        "type": "rocket-silo",
                    },
                    {
                        "name": "transport-belt",
                        "item": "transport-belt",
                        "type": "transport-belt",
                    },
                    {
                        "name": "fast-inserter",
                        "item": "fast-inserter",
                        "type": "inserter",
                    },
                    {
                        "name": "medium-electric-pole",
                        "item": "medium-electric-pole",
                        "type": "electric-pole",
                        "supply_area_distance": 3.5,
                        "max_wire_distance": 9,
                    },
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )
        planner = RocketConstructionCapabilityPlanner(
            mission,
            stage,
            live_snapshot,
            catalog,
        )
        supported, reasons = planner.supports(sketch, capabilities)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(plan.verification.domain, "rocket-construction")
        self.assertEqual(
            plan.verification.contracts["required_parts"],
            100,
        )
        self.assertEqual(
            {flow.item for flow in plan.material_flows},
            {
                "processing-unit",
                "low-density-structure",
                "rocket-fuel",
            },
        )
        self.assertEqual(len(plan.production_blocks), 1)
        self.assertEqual(
            plan.production_blocks[0].recipe,
            "rocket-part",
        )
        self.assertEqual(
            {endpoint.item for endpoint in plan.input_endpoints},
            {
                "processing-unit",
                "low-density-structure",
                "rocket-fuel",
                "rocket-silo",
            },
        )
        silo_action = next(
            action
            for action in plan.actions
            if action.payload.get("entity") == "rocket-silo"
        )
        self.assertEqual(silo_action.payload["recipe"], "rocket-part")
        self.assertEqual(plan.required_items["rocket-silo"], 1)
        self.assertEqual(len(plan.work_packages), 2)
        self.assertIn(
            (silo_action.id,),
            {
                batch
                for package in plan.work_packages
                for batch in package.supply_batches
            },
        )
        self.assertEqual(
            planner.compile(sketch, capabilities).revision_hash,
            plan.revision_hash,
        )

    def test_uranium_processing_compiles_probabilistic_stock_contract(self):
        entity_names = (
            "centrifuge",
            "transport-belt",
            "underground-belt",
            "fast-inserter",
            "long-handed-inserter",
            "steel-chest",
            "medium-electric-pole",
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "uranium-processing",
                        "energy": 12,
                        "categories": ["centrifuging"],
                        "ingredients": [
                            {"name": "uranium-ore", "amount": 10},
                        ],
                        "products": [
                            {
                                "name": "uranium-235",
                                "amount": 1,
                                "probability": 0.007,
                            },
                            {
                                "name": "uranium-238",
                                "amount": 1,
                                "probability": 0.993,
                            },
                        ],
                    },
                ],
                "machines": [
                    {
                        "name": "centrifuge",
                        "item": "centrifuge",
                        "crafting_speed": 1,
                        "categories": ["centrifuging"],
                        "entity_type": "assembling-machine",
                        "width": 3,
                        "height": 3,
                        "energy_usage_kw": 350,
                    },
                ],
                "items": [
                    {"name": name, "stack_size": 50}
                    for name in (
                        *entity_names,
                        "uranium-ore",
                        "uranium-235",
                        "uranium-238",
                    )
                ],
                "entities": [
                    {
                        "name": "centrifuge",
                        "item": "centrifuge",
                        "type": "assembling-machine",
                        "collision_box": {
                            "left_top": {"x": -1.4, "y": -1.4},
                            "right_bottom": {"x": 1.4, "y": 1.4},
                        },
                    },
                    {
                        "name": "transport-belt",
                        "item": "transport-belt",
                        "type": "transport-belt",
                    },
                    {
                        "name": "underground-belt",
                        "item": "underground-belt",
                        "type": "underground-belt",
                        "max_underground_distance": 4,
                    },
                    {
                        "name": "fast-inserter",
                        "item": "fast-inserter",
                        "type": "inserter",
                    },
                    {
                        "name": "long-handed-inserter",
                        "item": "long-handed-inserter",
                        "type": "inserter",
                    },
                    {
                        "name": "steel-chest",
                        "item": "steel-chest",
                        "type": "container",
                    },
                    {
                        "name": "medium-electric-pole",
                        "item": "medium-electric-pole",
                        "type": "electric-pole",
                        "max_wire_distance": 9,
                        "supply_area_distance": 3.5,
                    },
                ],
            }
        )
        spec = MissionSpec(
            "mission-uranium",
            "Process uranium.",
            "Uranium processing",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -256,
                    "left_top_y": -256,
                    "right_bottom_x": 256,
                    "right_bottom_y": 256,
                },
            ),
            power_budget_kw=10000,
            area_budget_tiles=262144,
        )
        stage = MissionStage(
            "uranium",
            spec.id,
            1,
            "construction",
            "Process uranium into managed isotope stock.",
            verification={
                "domain": "uranium-processing",
                "ore_rate_per_minute": 450,
                "stock_targets": {
                    "uranium-235": 200,
                    "uranium-238": 200,
                },
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        uranium_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=[
                InputEndpoint(
                    f"uranium-ore-{index + 1}",
                    "uranium-ore",
                    75,
                    1000 + index,
                    Position(-180.5, -70.5 + index * 20),
                    Direction.EAST,
                    "player",
                    "nauvis",
                    1,
                )
                for index in range(6)
            ],
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -120.5, "y": 0.5},
                        "electric_network_id": 1,
                    },
                ],
                "blockers": [],
                "water_tiles": [],
            },
        )
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            recipes=["uranium-processing"],
            machines=["centrifuge"],
            entities=entity_names,
            surfaces=["nauvis"],
            technologies=["uranium-processing"],
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )
        planner = UraniumProcessingCapabilityPlanner(
            mission,
            stage,
            uranium_snapshot,
            catalog,
            ProceduralPlanner(catalog),
        )
        supported, reasons = planner.supports(sketch, capabilities)
        self.assertTrue(supported, reasons)

        plan = planner.compile(sketch, capabilities)

        self.assertEqual(
            sum(
                action.type == "build"
                and action.payload.get("entity") == "centrifuge"
                for action in plan.actions
            ),
            9,
        )
        self.assertEqual(len(plan.work_packages), 2)
        self.assertEqual(plan.verification.domain, "uranium-processing-stock")
        self.assertEqual(
            plan.verification.contracts["stock_targets"],
            {"uranium-235": 200, "uranium-238": 200},
        )
        self.assertGreaterEqual(plan.verification.deadline_ticks, 2_857_143)
        registered_items = {
            action.payload["item"]
            for action in plan.actions
            if action.type == "register_input"
        }
        self.assertEqual(registered_items, {"uranium-235", "uranium-238"})
        self.assertEqual(
            {
                record["item"]
                for record in plan.mission_quote["prestock_catalog_targets"]
            },
            {"uranium-235", "uranium-238"},
        )
        self.assertEqual(
            planner.compile(sketch, capabilities).revision_hash,
            plan.revision_hash,
        )


if __name__ == "__main__":
    unittest.main()
