import math
import time
import unittest
from unittest.mock import patch

from factorio_companion.copilot_models import (
    GoalSpec,
    InputEndpoint,
    MaterialFlow,
    PlanAction,
)
from factorio_companion.geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
    fluid_connection_positions,
)
from factorio_companion.geometry.routing import (
    bounded_path as _bounded_path,
)
from factorio_companion.geometry.routing import (
    bounded_path_via as _bounded_path_via,
)
from factorio_companion.geometry.routing import (
    bounded_path_with_underground as _bounded_path_with_underground,
)
from factorio_companion.geometry.routing import (
    bounded_path_with_underground_to_any as _bounded_path_with_underground_to_any,
)
from factorio_companion.geometry.routing import (
    bounded_wire_path as _bounded_wire_path,
)
from factorio_companion.geometry.routing import (
    direction_between as _direction_between,
)
from factorio_companion.geometry.routing import (
    emit_belt_route_steps,
)
from factorio_companion.geometry.routing import (
    maximum_route_tiles as _maximum_route_tiles,
)
from factorio_companion.geometry.routing import (
    site_belt_exit_tiles as _site_belt_exit_tiles,
)
from factorio_companion.geometry.routing import (
    site_blocker_tiles as _site_blocker_tiles,
)
from factorio_companion.geometry.routing import (
    straight_pole_chain as _straight_pole_chain,
)
from factorio_companion.geometry.routing import (
    underground_tunnel_occupancy as _underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.planning.catalog import (
    MachineSpec,
    PrototypeCatalog,
)
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.planning.packages import (
    make_work_packages as _make_work_packages,
)
from factorio_companion.planning.packages import (
    order_actions_by_dependencies,
)
from factorio_companion.planning.packages import (
    validate_action_dependencies as _validate_action_dependencies,
)
from factorio_companion.planning.types import MissingInputError
from factorio_companion.planning.validation import (
    material_flow_verification_timing as _material_flow_verification_timing,
)
from factorio_companion.planning.validation import (
    measured_rate_per_minute,
)
from factorio_companion.planning.validation import (
    validate_dedicated_belt_connections as _validate_dedicated_belt_connections,
)
from factorio_companion.planning.validation import (
    validate_material_flows as _validate_material_flows,
)

CATALOG = {
    "recipes": [
        {
            "name": "iron-gear-wheel",
            "energy": 0.5,
            "categories": ["crafting"],
            "ingredients": [{"name": "iron-plate", "amount": 2}],
            "products": [{"name": "iron-gear-wheel", "amount": 1}],
        },
        {
            "name": "automation-science-pack",
            "energy": 5,
            "categories": ["crafting"],
            "ingredients": [
                {"name": "copper-plate", "amount": 1},
                {"name": "iron-gear-wheel", "amount": 1},
            ],
            "products": [{"name": "automation-science-pack", "amount": 1}],
        },
    ],
    "machines": [
        {
            "name": "assembling-machine-2",
            "item": "assembling-machine-2",
            "crafting_speed": 0.75,
            "categories": ["crafting"],
            "collision_box": {
                "left_top": {"x": -1.4, "y": -1.4},
                "right_bottom": {"x": 1.4, "y": 1.4},
            },
            "energy_usage_kw": 150,
        }
    ],
}

LOGISTIC_CATALOG = {
    **CATALOG,
    "machines": [
        {
            "name": "assembling-machine-1",
            "item": "assembling-machine-1",
            "crafting_speed": 0.5,
            "categories": ["crafting"],
            "collision_box": {
                "left_top": {"x": -1.4, "y": -1.4},
                "right_bottom": {"x": 1.4, "y": 1.4},
            },
            "energy_usage_kw": 75,
        },
        CATALOG["machines"][0],
    ],
    "recipes": [
        CATALOG["recipes"][0],
        {
            "name": "copper-cable",
            "energy": 0.5,
            "categories": ["crafting"],
            "ingredients": [{"name": "copper-plate", "amount": 1}],
            "products": [{"name": "copper-cable", "amount": 2}],
        },
        {
            "name": "electronic-circuit",
            "energy": 0.5,
            "categories": ["crafting"],
            "ingredients": [
                {"name": "iron-plate", "amount": 1},
                {"name": "copper-cable", "amount": 3},
            ],
            "products": [{"name": "electronic-circuit", "amount": 1}],
        },
        {
            "name": "transport-belt",
            "energy": 0.5,
            "categories": ["crafting"],
            "ingredients": [
                {"name": "iron-plate", "amount": 1},
                {"name": "iron-gear-wheel", "amount": 1},
            ],
            "products": [{"name": "transport-belt", "amount": 2}],
        },
        {
            "name": "inserter",
            "energy": 0.5,
            "categories": ["crafting"],
            "ingredients": [
                {"name": "iron-plate", "amount": 1},
                {"name": "iron-gear-wheel", "amount": 1},
                {"name": "electronic-circuit", "amount": 1},
            ],
            "products": [{"name": "inserter", "amount": 1}],
        },
        {
            "name": "logistic-science-pack",
            "energy": 6,
            "categories": ["crafting"],
            "ingredients": [
                {"name": "transport-belt", "amount": 1},
                {"name": "inserter", "amount": 1},
            ],
            "products": [{"name": "logistic-science-pack", "amount": 1}],
        },
    ],
}


class ProceduralPlannerTests(unittest.TestCase):
    def test_catalog_preserves_resource_fluid_contract(self):
        catalog = PrototypeCatalog.from_dict(
            {
                "resources": [
                    {
                        "name": "uranium-ore",
                        "category": "basic-solid",
                        "mining_time": 2,
                        "required_fluid": "sulfuric-acid",
                        "fluid_amount": 10,
                        "products": [{"name": "uranium-ore", "amount": 1}],
                    }
                ]
            }
        )

        resource = catalog.resources["uranium-ore"]
        self.assertEqual(resource.required_fluid, "sulfuric-acid")
        self.assertEqual(resource.fluid_amount, 10)

    def snapshot(self):
        return WorldSnapshot(
            tick=1,
            players=[PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
        )

    def test_production_graph_layout_is_deterministic_and_routed(self):
        goal = GoalSpec(
            "goal-1",
            "make 60 spm red science",
            "Red science",
            1,
            "player",
            "nauvis",
            4,
            "automation-science-pack",
            60,
        )
        planner = ProceduralPlanner(PrototypeCatalog.from_dict(CATALOG))
        first = planner.plan(goal, self.snapshot())
        second = planner.plan(goal, self.snapshot())
        self.assertEqual(first.revision_hash, second.revision_hash)
        names = {preview["name"] for preview in first.entity_previews}
        self.assertIn("assembling-machine-2", names)
        self.assertIn("transport-belt", names)
        self.assertIn("inserter", names)
        self.assertIn("small-electric-pole", names)
        self.assertGreater(first.required_items["assembling-machine-2"], 1)
        positions = [
            (preview["position"]["x"], preview["position"]["y"])
            for preview in first.entity_previews
        ]
        self.assertEqual(len(positions), len(set(positions)))

    def test_space_platform_strategy_omits_electric_poles(self):
        goal = GoalSpec(
            "goal-space",
            "make space science",
            "Space science",
            1,
            "player",
            "platform-1",
            5,
            "automation-science-pack",
            10,
        )
        plan = ProceduralPlanner(PrototypeCatalog.from_dict(CATALOG)).plan(
            goal,
            self.snapshot(),
        )
        self.assertNotIn(
            "small-electric-pole",
            {item["name"] for item in plan.entity_previews},
        )

    def test_shared_intermediate_demand_is_aggregated(self):
        catalog_data = {
            **CATALOG,
            "recipes": [
                {
                    "name": "shared",
                    "energy": 1,
                    "categories": ["crafting"],
                    "ingredients": [{"name": "ore", "amount": 1}],
                    "products": [{"name": "shared", "amount": 1}],
                },
                {
                    "name": "part-a",
                    "energy": 1,
                    "categories": ["crafting"],
                    "ingredients": [{"name": "shared", "amount": 1}],
                    "products": [{"name": "part-a", "amount": 1}],
                },
                {
                    "name": "part-b",
                    "energy": 1,
                    "categories": ["crafting"],
                    "ingredients": [{"name": "shared", "amount": 1}],
                    "products": [{"name": "part-b", "amount": 1}],
                },
                {
                    "name": "target",
                    "energy": 1,
                    "categories": ["crafting"],
                    "ingredients": [
                        {"name": "part-a", "amount": 1},
                        {"name": "part-b", "amount": 1},
                    ],
                    "products": [{"name": "target", "amount": 1}],
                },
            ],
        }
        catalog = PrototypeCatalog.from_dict(catalog_data)
        nodes = ProceduralPlanner(catalog)._production_graph(
            catalog,
            "target",
            60,
            "nauvis",
        )
        shared = next(node for node in nodes if node.recipe.name == "shared")
        self.assertEqual(shared.crafts_per_minute, 120)
        self.assertEqual(shared.machine_count, 3)

    def test_registered_inputs_compile_to_two_deterministic_work_packages(self):
        endpoints = [
            InputEndpoint(
                "iron",
                "iron-plate",
                120,
                10,
                Position(-20, 0),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict(),
            InputEndpoint(
                "copper",
                "copper-plate",
                60,
                11,
                Position(-20, 20),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict(),
        ]
        snapshot = WorldSnapshot(
            tick=1,
            players=[PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {"name": "medium-electric-pole", "position": {"x": -5, "y": -5}}
                ]
            },
        )
        goal = GoalSpec(
            "goal-connected",
            "make 60 spm red science",
            "Red science",
            1,
            "player",
            "nauvis",
            9,
            "automation-science-pack",
            60,
            constraints={"require_input_endpoints": True},
        )
        planner = ProceduralPlanner(PrototypeCatalog.from_dict(CATALOG))
        first = planner.plan(goal, snapshot)
        second = planner.plan(goal, snapshot)
        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertEqual(first.planner_version, "blueprint-modular-v1")
        self.assertEqual(first.revision_schema, 6)
        core = first.layout_contract.production_core_bounds
        self.assertLessEqual(core["right"] - core["left"], 32)
        self.assertLessEqual(core["bottom"] - core["top"], 32)
        self.assertEqual(len(first.work_packages), 2)
        self.assertEqual(
            set().union(*(set(package.action_ids) for package in first.work_packages)),
            {action.id for action in first.actions},
        )
        self.assertTrue(all(package.supply_batches for package in first.work_packages))
        self.assertEqual(first.verification.minimum_rate_per_minute, 54)
        self.assertEqual(
            {endpoint.item for endpoint in first.input_endpoints},
            {"iron-plate", "copper-plate"},
        )

    def test_existing_target_endpoint_does_not_replace_new_production(self):
        endpoints = [
            InputEndpoint(
                "iron",
                "iron-plate",
                120,
                10,
                Position(-20, 0),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict(),
            InputEndpoint(
                "copper",
                "copper-plate",
                60,
                11,
                Position(-20, 20),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict(),
            InputEndpoint(
                "existing-red-output",
                "automation-science-pack",
                20,
                12,
                Position(-20, 40),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict(),
        ]
        world = WorldSnapshot(
            tick=1,
            players=[
                PlayerSnapshot(
                    1,
                    "ted",
                    "player",
                    "nauvis",
                    Position(0, 0),
                )
            ],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -5, "y": -5},
                    }
                ]
            },
        )
        goal = GoalSpec(
            "goal-repeat-red",
            "add another 20 spm red science module",
            "Red science module",
            1,
            "player",
            "nauvis",
            10,
            "automation-science-pack",
            20,
            constraints={"require_input_endpoints": True},
        )

        plan = ProceduralPlanner(
            PrototypeCatalog.from_dict(CATALOG)
        ).plan(goal, world)

        self.assertTrue(plan.production_blocks)
        self.assertEqual(
            {endpoint.item for endpoint in plan.input_endpoints},
            {"iron-plate", "copper-plate"},
        )
        self.assertIn(
            "automation-science-pack",
            {block.recipe for block in plan.production_blocks},
        )

    def test_measured_rate_uses_factorio_ticks(self):
        self.assertEqual(measured_rate_per_minute(100, 208, 7200), 54)
        self.assertEqual(measured_rate_per_minute(10, 20, 0), 0)

    def test_direction_constants_match_factorio_two_point_zero(self):
        self.assertEqual(
            (Direction.NORTH, Direction.EAST, Direction.SOUTH, Direction.WEST),
            (0, 4, 8, 12),
        )

    def test_missing_or_undersized_input_contract_is_rejected(self):
        goal = GoalSpec(
            "goal-missing-input",
            "make 60 spm red science",
            "Red science",
            1,
            "player",
            "nauvis",
            10,
            "automation-science-pack",
            60,
            constraints={"require_input_endpoints": True},
        )
        snapshot = WorldSnapshot(
            tick=1,
            players=[PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=[
                InputEndpoint(
                    "iron",
                    "iron-plate",
                    119,
                    10,
                    Position(-20, 0),
                    Direction.EAST,
                    "player",
                    "nauvis",
                    1,
                ).to_dict()
            ],
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -5, "y": -5},
                    }
                ]
            },
        )
        with self.assertRaises(MissingInputError) as raised:
            ProceduralPlanner(PrototypeCatalog.from_dict(CATALOG)).plan(goal, snapshot)
        self.assertEqual(
            raised.exception.requirements,
            {"copper-plate": 60.0, "iron-plate": 120.0},
        )

    def test_live_catalog_never_invents_an_unavailable_machine(self):
        unavailable = {
            **CATALOG,
            "machines": [{**CATALOG["machines"][0], "available": False}],
        }
        catalog = PrototypeCatalog.from_dict(unavailable)
        with self.assertRaisesRegex(ValueError, "no currently available machine"):
            ProceduralPlanner(catalog)._production_graph(
                catalog,
                "automation-science-pack",
                60,
                "nauvis",
            )

    def test_bounded_astar_avoids_blockers_and_sets_cardinal_directions(self):
        blocked = {(1, -1), (1, 0), (1, 1)}
        first = _bounded_path(Position(0, 0), Position(3, 0), blocked, 20)
        second = _bounded_path(Position(0, 0), Position(3, 0), blocked, 20)
        self.assertEqual(first, second)
        self.assertTrue(first)
        self.assertFalse({_position_tile(item) for item in first} & blocked)
        directions = [
            _direction_between(_position_tile(left), _position_tile(right))
            for left, right in zip(first, first[1:], strict=False)
        ]
        self.assertTrue(
            set(directions)
            <= {Direction.NORTH, Direction.EAST, Direction.SOUTH, Direction.WEST}
        )

    def test_bounded_astar_rejects_an_impossible_route_budget(self):
        self.assertEqual(
            _bounded_path(
                Position(0, 0),
                Position(10, 0),
                set(),
                5,
            ),
            [],
        )

    def test_bounded_astar_uses_approved_detour_budget_beyond_fixed_margin(self):
        blocked = {
            (50, y)
            for y in range(-70, 71)
        }
        route = _bounded_path(
            Position(0, 0),
            Position(100, 0),
            blocked,
            300,
            prefer_goal=True,
        )

        self.assertTrue(route)
        self.assertLessEqual(len(route), 300)
        self.assertFalse(
            {_position_tile(position) for position in route} & blocked
        )
        self.assertTrue(
            any(abs(position.y) > 64 for position in route)
        )

    def test_underground_route_crosses_one_bounded_blocked_span(self):
        blocked = {(2, y) for y in range(-5, 6)}
        route = _bounded_path_with_underground(
            Position(-2, 0),
            Position(6, 0),
            blocked,
            20,
        )

        self.assertIsNotNone(route)
        assert route is not None
        underground = [
            step
            for step in route.steps
            if step.entity == "underground-belt"
        ]
        self.assertEqual(
            [step.position for step in underground],
            [Position(-2, 0), Position(3, 0)],
        )
        self.assertEqual(
            [step.belt_to_ground_type for step in underground],
            ["input", "output"],
        )
        self.assertEqual(
            [step.direction for step in underground],
            [Direction.EAST, Direction.EAST],
        )
        self.assertTrue(
            {
                (x, 0)
                for x in range(1, 4)
            }
            & blocked
        )

    def test_underground_route_search_handles_long_multi_wall_corridor(self):
        blocked = {
            (x, y)
            for x in (20, 40)
            for y in range(-5, 6)
        }

        route = _bounded_path_with_underground(
            Position(0, 0),
            Position(50, 0),
            blocked,
            _maximum_route_tiles(Position(0, 0), Position(50, 0)),
        )

        self.assertIsNotNone(route)
        assert route is not None
        self.assertTrue(
            any(
                step.entity == "underground-belt"
                for step in route.steps
            )
        )
        route_tiles = [
            (step.position.x, step.position.y)
            for step in route.steps
        ]
        self.assertEqual(len(route_tiles), len(set(route_tiles)))

    def test_underground_route_may_enter_directly_at_open_source(self):
        route = _bounded_path_with_underground(
            Position(0, 0),
            Position(-6, 0),
            {(-1, 0), (-2, 0), (-3, 0)},
            20,
        )

        self.assertIsNotNone(route)
        assert route is not None
        self.assertEqual(route.steps[0].entity, "underground-belt")
        self.assertEqual(route.steps[0].belt_to_ground_type, "input")
        self.assertEqual(route.steps[0].direction, Direction.WEST)

    def test_underground_route_can_escape_directly_from_boxed_endpoint(self):
        route = _bounded_path_with_underground(
            Position(0, 0),
            Position(8, 0),
            {
                (1, 0),
                (-1, 0),
                (0, 1),
                (0, -1),
            },
            20,
        )

        self.assertIsNotNone(route)
        assert route is not None
        self.assertEqual(route.steps[0].position, Position(0, 0))
        self.assertEqual(route.steps[0].entity, "underground-belt")
        self.assertEqual(route.steps[0].belt_to_ground_type, "input")
        self.assertEqual(route.steps[0].direction, Direction.EAST)
        self.assertEqual(route.steps[1].entity, "underground-belt")
        self.assertEqual(route.steps[1].belt_to_ground_type, "output")

    def test_underground_route_emitter_preserves_endpoint_types_and_dependencies(self):
        route = _bounded_path_with_underground(
            Position(0, 0),
            Position(7, 0),
            {(3, 0), (4, 0)},
            20,
        )
        self.assertIsNotNone(route)
        emitted = []

        def emit(step, direction, dependencies):
            action_id = f"belt-{len(emitted)}"
            emitted.append(
                (
                    action_id,
                    step.entity,
                    step.belt_to_ground_type,
                    direction,
                    dependencies,
                )
            )
            return action_id

        action_ids = emit_belt_route_steps(
            route.steps,
            emit,
            initial_dependency="source-inserter",
        )
        self.assertEqual(action_ids, tuple(value[0] for value in emitted))
        self.assertEqual(emitted[0][4], ("source-inserter",))
        self.assertTrue(
            all(
                current[4] == (previous[0],)
                for previous, current in zip(emitted, emitted[1:], strict=False)
            )
        )
        self.assertEqual(
            [
                (entity, endpoint_type)
                for _, entity, endpoint_type, _, _ in emitted
                if entity == "underground-belt"
            ],
            [
                ("underground-belt", "input"),
                ("underground-belt", "output"),
            ],
        )

    def test_underground_route_can_cross_multiple_separate_corridors(self):
        blocked = {
            (x, y)
            for x in (2, 7)
            for y in range(-5, 6)
        }
        route = _bounded_path_with_underground(
            Position(-2, 0),
            Position(12, 0),
            blocked,
            30,
        )

        self.assertIsNotNone(route)
        assert route is not None
        self.assertEqual(
            [
                step.belt_to_ground_type
                for step in route.steps
                if step.entity == "underground-belt"
            ],
            ["input", "output", "input", "output"],
        )
        for left, right in zip(route.steps, route.steps[1:], strict=False):
            self.assertFalse(
                left.belt_to_ground_type == "output"
                and right.belt_to_ground_type == "input"
            )

    def test_underground_route_entrances_have_aligned_approach_belts(self):
        route = _bounded_path_with_underground(
            Position(-5, 4),
            Position(8, -4),
            {
                (x, y)
                for x in range(-2, 4)
                for y in range(-1, 2)
            },
            40,
        )

        self.assertIsNotNone(route)
        assert route is not None
        for index, step in enumerate(route.steps):
            if (
                step.entity != "underground-belt"
                or step.belt_to_ground_type != "input"
            ):
                continue
            self.assertGreater(index, 0)
            entrance = _position_tile(step.position)
            approach = _position_tile(route.steps[index - 1].position)
            offset = {
                Direction.NORTH: (0, -1),
                Direction.EAST: (1, 0),
                Direction.SOUTH: (0, 1),
                Direction.WEST: (-1, 0),
            }[step.direction]
            self.assertEqual(
                approach,
                (entrance[0] - offset[0], entrance[1] - offset[1]),
            )

    def test_underground_route_avoids_reserved_collinear_tunnel_span(self):
        reserved = {
            (x, 0, 0)
            for x in range(-1, 5)
        }
        route = _bounded_path_with_underground(
            Position(-2, 0),
            Position(6, 0),
            {(2, y) for y in range(-5, 6)},
            14,
            tunnel_occupancy=reserved,
        )

        self.assertIsNotNone(route)
        assert route is not None
        route_tunnels = _underground_tunnel_occupancy(route.steps)
        self.assertTrue(route_tunnels)
        self.assertFalse(route_tunnels & reserved)

    def test_underground_route_allows_perpendicular_tunnel_crossing(self):
        reserved = {
            (x, 0, 0)
            for x in range(-5, 6)
        }
        route = _bounded_path_with_underground(
            Position(0, -2),
            Position(0, 6),
            {(x, 2) for x in range(-5, 6)},
            12,
            tunnel_occupancy=reserved,
        )

        self.assertIsNotNone(route)
        assert route is not None
        route_tunnels = _underground_tunnel_occupancy(route.steps)
        self.assertTrue(route_tunnels)
        self.assertFalse(route_tunnels & reserved)
        self.assertTrue(
            any(
                x == 0 and axis == 1
                for x, _y, axis in route_tunnels
            )
        )

    def test_underground_endpoint_reservation_allows_tunnel_interior_crossing(self):
        reserved_endpoint = {(1, 0, 0)}
        route = _bounded_path_with_underground(
            Position(-2, 0),
            Position(6, 0),
            {(2, y) for y in range(-5, 6)},
            14,
            endpoint_occupancy=reserved_endpoint,
        )

        self.assertIsNotNone(route)
        assert route is not None
        self.assertIn(
            (1, 0, 0),
            _underground_tunnel_occupancy(route.steps),
        )
        self.assertNotIn(
            (1, 0),
            {
                _position_tile(step.position)
                for step in route.steps
                if step.entity == "underground-belt"
            },
        )

    def test_underground_route_avoids_reserved_endpoint_position(self):
        route = _bounded_path_with_underground(
            Position(-2, 0),
            Position(6, 0),
            {(2, y) for y in range(-5, 6)},
            20,
            endpoint_occupancy={(3, 0, 0)},
        )

        self.assertIsNotNone(route)
        assert route is not None
        self.assertNotIn(
            (3, 0),
            {
                _position_tile(step.position)
                for step in route.steps
                if step.entity == "underground-belt"
            },
        )

    def test_underground_route_targets_any_bounded_ingress(self):
        route = _bounded_path_with_underground_to_any(
            Position(-2, 0),
            {(6, 0), (6, 4)},
            {(2, y) for y in range(-5, 6)},
            20,
        )

        self.assertIsNotNone(route)
        assert route is not None
        self.assertIn(
            _position_tile(route.steps[-1].position),
            {(6, 0), (6, 4)},
        )

    def test_material_flow_accepts_matching_underground_pair(self):
        actions = [
            PlanAction(
                "belt-before",
                "build",
                "Build belt.",
                {
                    "entity": "transport-belt",
                    "position": {"x": 0, "y": 0},
                    "direction": Direction.EAST,
                    "material_item": "iron-plate",
                },
            ),
            PlanAction(
                "underground-input",
                "build",
                "Build underground input.",
                {
                    "entity": "underground-belt",
                    "position": {"x": 1, "y": 0},
                    "direction": Direction.EAST,
                    "belt_to_ground_type": "input",
                    "material_item": "iron-plate",
                },
            ),
            PlanAction(
                "underground-output",
                "build",
                "Build underground output.",
                {
                    "entity": "underground-belt",
                    "position": {"x": 5, "y": 0},
                    "direction": Direction.EAST,
                    "belt_to_ground_type": "output",
                    "material_item": "iron-plate",
                },
            ),
            PlanAction(
                "belt-after",
                "build",
                "Build belt.",
                {
                    "entity": "transport-belt",
                    "position": {"x": 6, "y": 0},
                    "direction": Direction.EAST,
                    "material_item": "iron-plate",
                },
            ),
        ]
        flow = MaterialFlow(
            "iron-flow",
            "iron-plate",
            60,
            target_block_id="block-1",
            action_ids=tuple(action.id for action in actions),
        )

        _validate_material_flows(actions, [flow])

    def test_wire_path_jumps_blocked_corridor_between_clear_pole_sites(self):
        blocked = {(x, y) for x in range(2, 5) for y in range(-8, 9)}
        path = _bounded_wire_path(
            Position(0, 0),
            Position(8, 0),
            blocked,
            5.5,
            (-10, -10, 20, 10),
        )

        self.assertTrue(path)
        self.assertEqual(path[0], Position(0, 0))
        self.assertEqual(path[-1], Position(8, 0))
        self.assertFalse({_position_tile(value) for value in path} & blocked)
        self.assertTrue(
            all(
                math.hypot(right.x - left.x, right.y - left.y) <= 5.5
                for left, right in zip(path, path[1:], strict=False)
            )
        )

    def test_verification_timing_accounts_for_long_belt_transit(self):
        catalog = PrototypeCatalog.from_dict(
            {
                "entities": [
                    {
                        "name": "transport-belt",
                        "type": "transport-belt",
                        "belt_speed": 0.03125,
                    }
                ]
            }
        )
        actions = [
            PlanAction(
                f"belt-{index}",
                "build",
                "Build transport belt.",
                {
                    "entity": "transport-belt",
                    "position": {"x": x, "y": 0.5},
                    "direction": Direction.EAST,
                },
            )
            for index, x in enumerate((0.5, 235.5, 470.5))
        ]
        flow = MaterialFlow(
            "long-flow",
            "iron-plate",
            60,
            action_ids=tuple(action.id for action in actions),
        )

        warmup, deadline = _material_flow_verification_timing(
            actions,
            (flow,),
            catalog,
        )

        self.assertEqual(warmup, 15_672)
        self.assertEqual(deadline, 30_072)

    def test_dedicated_belts_reject_connections_between_different_materials(self):
        actions = [
            PlanAction(
                "copper-plate-belt",
                "build",
                "Build copper plate belt.",
                {
                    "entity": "transport-belt",
                    "item": "transport-belt",
                    "material_item": "copper-plate",
                    "position": {"x": 0.5, "y": 0.5},
                    "direction": Direction.EAST,
                },
            ),
            PlanAction(
                "copper-cable-belt",
                "build",
                "Build copper cable belt.",
                {
                    "entity": "transport-belt",
                    "item": "transport-belt",
                    "material_item": "copper-cable",
                    "position": {"x": 1.5, "y": 0.5},
                    "direction": Direction.EAST,
                },
            ),
        ]
        with self.assertRaisesRegex(ValueError, "mixes copper-plate with copper-cable"):
            _validate_dedicated_belt_connections(actions)

    def test_dedicated_belts_reject_incompatible_underground_mouths(self):
        actions = [
            PlanAction(
                "steel-feed",
                "build",
                "Build steel feed belt.",
                {
                    "entity": "transport-belt",
                    "item": "transport-belt",
                    "material_item": "steel-plate",
                    "position": {"x": 1.5, "y": 0.5},
                    "direction": Direction.WEST,
                },
            ),
            PlanAction(
                "engine-underground",
                "build",
                "Build engine underground entrance.",
                {
                    "entity": "underground-belt",
                    "item": "underground-belt",
                    "material_item": "engine-unit",
                    "position": {"x": 0.5, "y": 0.5},
                    "direction": Direction.SOUTH,
                    "belt_to_ground_type": "input",
                },
            ),
        ]

        with self.assertRaisesRegex(
            ValueError,
            "mixes steel-plate with engine-unit",
        ):
            _validate_dedicated_belt_connections(actions)

    def test_fluid_connections_resolve_to_adjacent_pipe_tiles_with_rotation(self):
        refinery = MachineSpec.from_dict(
            {
                "name": "oil-refinery",
                "categories": ["oil-processing"],
                "fluidboxes": [
                    {
                        "index": 1,
                        "production_type": "input",
                        "pipe_connections": [
                            {
                                "positions": [
                                    {"x": -1, "y": 2},
                                    {"x": -2, "y": -1},
                                    {"x": 1, "y": -2},
                                    {"x": 2, "y": 1},
                                ],
                                "direction": Direction.SOUTH,
                            }
                        ],
                    },
                    {
                        "index": 2,
                        "production_type": "output",
                        "pipe_connections": [
                            {
                                "positions": [
                                    {"x": -2, "y": -2},
                                    {"x": 2, "y": -2},
                                    {"x": 2, "y": 2},
                                    {"x": -2, "y": 2},
                                ],
                                "direction": Direction.NORTH,
                            }
                        ],
                    },
                ],
            }
        )
        self.assertEqual(
            fluid_connection_positions(
                refinery,
                Position(0.5, 0.5),
                production_type="input",
            ),
            (Position(-0.5, 3.5),),
        )
        self.assertEqual(
            fluid_connection_positions(
                refinery,
                Position(0.5, 0.5),
                direction=Direction.EAST,
                production_type="input",
            ),
            (Position(-2.5, -0.5),),
        )
        self.assertEqual(
            fluid_connection_positions(
                refinery,
                Position(0.5, 0.5),
                production_type="output",
            ),
            (Position(-1.5, -2.5),),
        )

    def test_fluid_pipe_routes_are_deterministic_branching_and_dedicated(self):
        routes = (
            FluidRouteRequest(
                "petroleum-main",
                "petroleum-gas",
                Position(0.5, 0.5),
                Position(6.5, 0.5),
                source_dependency="refinery",
                target_dependency="plastic-plant",
            ),
            FluidRouteRequest(
                "petroleum-branch",
                "petroleum-gas",
                Position(2.5, 0.5),
                Position(6.5, 2.5),
                source_dependency="refinery",
                target_dependency="sulfur-plant",
            ),
            FluidRouteRequest(
                "water-main",
                "water",
                Position(3.5, -3.5),
                Position(0.5, 4.5),
                source_dependency="offshore-pump",
                target_dependency="sulfur-plant",
            ),
        )
        first, first_routes = compile_fluid_pipe_routes(
            routes,
            owner_player=1,
            idempotency_prefix="mission-stage",
        )
        second, second_routes = compile_fluid_pipe_routes(
            routes,
            owner_player=1,
            idempotency_prefix="mission-stage",
        )
        self.assertEqual(
            [action.to_dict() for action in first],
            [action.to_dict() for action in second],
        )
        self.assertEqual(first_routes, second_routes)
        positions_by_fluid = {}
        for action in first:
            tile = _position_tile(Position.from_dict(action.payload["position"]))
            self.assertNotIn(tile, positions_by_fluid)
            positions_by_fluid[tile] = action.payload["fluid"]
        self.assertTrue(
            set(first_routes["petroleum-main"])
            & set(first_routes["petroleum-branch"])
        )
        action_by_id = {action.id: action for action in first}
        for action_ids in first_routes.values():
            route_positions = [
                Position.from_dict(action_by_id[action_id].payload["position"])
                for action_id in action_ids
            ]
            for left, right in zip(route_positions, route_positions[1:], strict=False):
                self.assertEqual(
                    abs(left.x - right.x) + abs(left.y - right.y),
                    1,
                )
        self.assertEqual(
            len(positions_by_fluid),
            len(first),
        )
        for tile, fluid in positions_by_fluid.items():
            for other, other_fluid in positions_by_fluid.items():
                if fluid == other_fluid:
                    continue
                self.assertGreater(
                    abs(tile[0] - other[0]) + abs(tile[1] - other[1]),
                    1,
                )

    def test_fluid_pipe_router_reports_a_blocked_source(self):
        with self.assertRaisesRegex(ValueError, "could not route water pipe"):
            compile_fluid_pipe_routes(
                (
                    FluidRouteRequest(
                        "water",
                        "water",
                        Position(0.5, 0.5),
                        Position(4.5, 0.5),
                    ),
                ),
                blocked_tiles={(1, 0), (-1, 0), (0, 1), (0, -1)},
            )

    def test_fluid_pipe_router_crosses_belts_with_aligned_underground_pair(self):
        belt_tiles = {(3, 0), (4, 0)}
        actions, routes = compile_fluid_pipe_routes(
            (
                FluidRouteRequest(
                    "water-crossing",
                    "water",
                    Position(0.5, 0.5),
                    Position(8.5, 0.5),
                ),
            ),
            blocked_tiles=belt_tiles,
            underground_crossing_tiles=belt_tiles,
        )
        action_by_id = {action.id: action for action in actions}
        route = [
            action_by_id[action_id]
            for action_id in routes["water-crossing"]
        ]
        self.assertFalse(
            belt_tiles
            & {
                _position_tile(
                    Position.from_dict(action.payload["position"])
                )
                for action in route
            }
        )
        underground = [
            action
            for action in route
            if action.payload["entity"] == "pipe-to-ground"
        ]
        self.assertEqual(len(underground), 2)
        self.assertEqual(
            [
                (
                    _position_tile(
                        Position.from_dict(action.payload["position"])
                    ),
                    action.payload["direction"],
                )
                for action in underground
            ],
            [
                ((2, 0), Direction.WEST),
                ((5, 0), Direction.EAST),
            ],
        )
        first_index = route.index(underground[0])
        second_index = route.index(underground[1])
        self.assertEqual(
            _position_tile(
                Position.from_dict(
                    route[first_index - 1].payload["position"]
                )
            ),
            (1, 0),
        )
        self.assertEqual(
            _position_tile(
                Position.from_dict(
                    route[second_index + 1].payload["position"]
                )
            ),
            (6, 0),
        )

    def test_fluid_pipe_router_compacts_long_runs_and_preserves_tees(self):
        routes = (
            FluidRouteRequest(
                "main",
                "light-oil",
                Position(0.5, 0.5),
                Position(30.5, 0.5),
                source_dependency="refinery",
                target_dependency="chemical-plant",
            ),
            FluidRouteRequest(
                "branch",
                "light-oil",
                Position(15.5, 0.5),
                Position(15.5, 10.5),
                source_dependency="refinery",
                target_dependency="rocket-fuel-assembler",
            ),
        )
        actions, action_ids_by_route = compile_fluid_pipe_routes(
            routes,
            compact_straight_runs=True,
        )
        self.assertLess(len(actions), 43)
        action_by_id = {action.id: action for action in actions}
        self.assertTrue(
            set(action_ids_by_route["main"])
            & set(action_ids_by_route["branch"])
        )
        tee = next(
            action
            for action in actions
            if _position_tile(
                Position.from_dict(action.payload["position"])
            )
            == (15, 0)
        )
        self.assertEqual(tee.payload["entity"], "pipe")
        self.assertGreater(
            sum(
                action.payload["entity"] == "pipe-to-ground"
                for action in actions
            ),
            2,
        )
        for action in actions:
            for dependency in action.depends_on:
                self.assertTrue(
                    dependency in action_by_id
                    or dependency
                    in {
                        "refinery",
                        "chemical-plant",
                        "rocket-fuel-assembler",
                    }
                )

    def test_pole_chain_respects_wire_spacing(self):
        points = _straight_pole_chain(Position(0, 0), Position(19, 0), 6)
        previous = Position(0, 0)
        for point in points:
            self.assertLessEqual(
                ((point.x - previous.x) ** 2 + (point.y - previous.y) ** 2) ** 0.5,
                6,
            )
            previous = point
        self.assertEqual(points[-1], Position(19, 0))

    def test_inventory_batching_uses_exported_stack_sizes(self):
        actions = [
            PlanAction(
                f"build-{index}",
                "build",
                "Build belt.",
                {
                    "entity": "transport-belt",
                    "item": "transport-belt",
                    "position": {"x": index, "y": 0},
                },
            )
            for index in range(81)
        ]
        catalog = PrototypeCatalog.from_dict(
            {"items": [{"name": "transport-belt", "stack_size": 1}]}
        )
        packages = _make_work_packages(actions, catalog, Position(0, 0), 1)
        self.assertEqual(
            [len(batch) for batch in packages[0].supply_batches],
            [40, 40, 1],
        )

    def test_actions_with_the_same_external_gate_share_a_supply_batch(self):
        actions = [
            PlanAction(
                "upstream",
                "build",
                "Build upstream entity.",
                {
                    "entity": "steel-chest",
                    "item": "steel-chest",
                    "position": {"x": 0, "y": 0},
                    "block_id": "block-a",
                },
            ),
            *(
                PlanAction(
                    f"downstream-{index}",
                    "build",
                    "Build downstream entity.",
                    {
                        "entity": "transport-belt",
                        "item": "transport-belt",
                        "position": {"x": 20 + index, "y": 0},
                        "block_id": "block-b",
                    },
                    depends_on=("upstream",),
                )
                for index in range(2)
            ),
        ]
        packages = _make_work_packages(
            actions,
            PrototypeCatalog.from_dict(
                {
                    "items": [
                        {"name": "steel-chest", "stack_size": 50},
                        {"name": "transport-belt", "stack_size": 100},
                    ]
                }
            ),
            Position(0, 0),
            2,
        )
        downstream = next(
            package
            for package in packages
            if "downstream-0" in package.action_ids
        )
        self.assertEqual(
            downstream.supply_batches,
            (("downstream-0", "downstream-1"),),
        )

    def test_distinct_external_gates_start_distinct_supply_batches(self):
        actions = [
            *(
                PlanAction(
                    f"upstream-{index}",
                    "build",
                    "Build upstream entity.",
                    {
                        "entity": "steel-chest",
                        "item": "steel-chest",
                        "position": {"x": index, "y": 0},
                        "block_id": "block-a",
                    },
                )
                for index in range(2)
            ),
            *(
                PlanAction(
                    f"downstream-{index}",
                    "build",
                    "Build downstream entity.",
                    {
                        "entity": "transport-belt",
                        "item": "transport-belt",
                        "position": {"x": 20 + index, "y": 0},
                        "block_id": "block-b",
                    },
                    depends_on=(f"upstream-{index}",),
                )
                for index in range(2)
            ),
        ]
        packages = _make_work_packages(
            actions,
            PrototypeCatalog.from_dict(
                {
                    "items": [
                        {"name": "steel-chest", "stack_size": 50},
                        {"name": "transport-belt", "stack_size": 100},
                    ]
                }
            ),
            Position(0, 0),
            2,
        )
        downstream = next(
            package
            for package in packages
            if "downstream-0" in package.action_ids
        )
        self.assertEqual(
            downstream.supply_batches,
            (("downstream-0",), ("downstream-1",)),
        )

    def test_ready_flow_cohorts_do_not_thrash_between_external_gates(self):
        actions = [
            *(
                PlanAction(
                    f"upstream-{index}",
                    "build",
                    "Build upstream entity.",
                    {
                        "entity": "steel-chest",
                        "item": "steel-chest",
                        "position": {"x": index, "y": 0},
                        "block_id": "upstream",
                    },
                )
                for index in range(2)
            ),
            PlanAction(
                "flow-a-0",
                "build",
                "Build first A segment.",
                {
                    "entity": "pipe",
                    "item": "pipe",
                    "position": {"x": 20, "y": 0},
                    "block_id": "downstream",
                    "flow_id": "flow-a",
                },
                depends_on=("upstream-0",),
            ),
            PlanAction(
                "flow-a-1",
                "build",
                "Build second A segment.",
                {
                    "entity": "pipe",
                    "item": "pipe",
                    "position": {"x": 21, "y": 0},
                    "block_id": "downstream",
                    "flow_id": "flow-a",
                },
                depends_on=("flow-a-0", "upstream-0"),
            ),
            PlanAction(
                "flow-b-0",
                "build",
                "Build first B segment.",
                {
                    "entity": "pipe",
                    "item": "pipe",
                    "position": {"x": 20, "y": 2},
                    "block_id": "downstream",
                    "flow_id": "flow-b",
                },
                depends_on=("upstream-1",),
            ),
            PlanAction(
                "flow-b-1",
                "build",
                "Build second B segment.",
                {
                    "entity": "pipe",
                    "item": "pipe",
                    "position": {"x": 21, "y": 2},
                    "block_id": "downstream",
                    "flow_id": "flow-b",
                },
                depends_on=("flow-b-0", "upstream-1"),
            ),
        ]
        packages = _make_work_packages(
            actions,
            PrototypeCatalog.from_dict(
                {
                    "items": [
                        {"name": "steel-chest", "stack_size": 50},
                        {"name": "pipe", "stack_size": 100},
                    ]
                }
            ),
            Position(0, 0),
            2,
        )
        downstream = next(
            package
            for package in packages
            if "flow-a-0" in package.action_ids
        )

        self.assertEqual(
            downstream.supply_batches,
            (
                ("flow-a-0", "flow-a-1"),
                ("flow-b-0", "flow-b-1"),
            ),
        )

    def test_cross_package_dependency_chain_has_deadlock_free_order(self):
        def build(
            action_id: str,
            block_id: str,
            x: int,
            depends_on: tuple[str, ...] = (),
        ) -> PlanAction:
            return PlanAction(
                action_id,
                "build",
                "Build dependency fixture.",
                {
                    "entity": "steel-chest",
                    "item": "steel-chest",
                    "position": {"x": x, "y": 0},
                    "block_id": block_id,
                },
                depends_on=depends_on,
            )

        actions = [
            build("a-0", "block-a", 0),
            build("b-0", "block-b", 20, ("a-0",)),
            build("a-1", "block-a", 1, ("b-0",)),
            build("b-1", "block-b", 19, ("a-1",)),
            build("a-2", "block-a", 2, ("b-1",)),
            build("a-3", "block-a", 3, ("b-1",)),
        ]
        packages = _make_work_packages(
            actions,
            PrototypeCatalog.from_dict(
                {"items": [{"name": "steel-chest", "stack_size": 50}]}
            ),
            Position(0, 0),
            2,
        )

        action_by_id = {action.id: action for action in actions}
        package_batches = [list(package.supply_batches) for package in packages]
        completed: set[str] = set()
        while any(package_batches):
            progressed = False
            for pending in package_batches:
                if not pending:
                    continue
                batch = pending[0]
                earlier: set[str] = set()
                ready = True
                for action_id in batch:
                    action = action_by_id[action_id]
                    if not all(
                        dependency in completed or dependency in earlier
                        for dependency in action.depends_on
                    ):
                        ready = False
                        break
                    earlier.add(action_id)
                if ready:
                    completed.update(batch)
                    pending.pop(0)
                    progressed = True
            self.assertTrue(progressed, package_batches)
        self.assertEqual(completed, {action.id for action in actions})

    def test_dependency_ordering_preserves_stability_around_prerequisites(self):
        actions = [
            PlanAction(
                "dependent",
                "build",
                "Build dependent.",
                {
                    "entity": "transport-belt",
                    "position": {"x": 1, "y": 0},
                },
                depends_on=("prerequisite",),
            ),
            PlanAction(
                "prerequisite",
                "build",
                "Build prerequisite.",
                {
                    "entity": "transport-belt",
                    "position": {"x": 0, "y": 0},
                },
            ),
            PlanAction(
                "later",
                "build",
                "Build later independent action.",
                {
                    "entity": "transport-belt",
                    "position": {"x": 2, "y": 0},
                },
            ),
        ]

        self.assertEqual(
            [
                action.id
                for action in order_actions_by_dependencies(actions)
            ],
            ["prerequisite", "dependent", "later"],
        )

    def test_weighted_package_partition_keeps_blocks_contiguous_and_balanced(
        self,
    ):
        actions = [
            PlanAction(
                f"{block_id}-{index}",
                "build",
                "Build belt.",
                {
                    "entity": "transport-belt",
                    "item": "transport-belt",
                    "position": {
                        "x": block_x,
                        "y": index,
                    },
                    "block_id": block_id,
                },
            )
            for block_id, block_x, action_count in (
                ("block-a", 0, 8),
                ("block-b", 10, 8),
                ("block-c", 20, 1),
                ("block-d", 30, 1),
            )
            for index in range(action_count)
        ]
        packages = _make_work_packages(
            actions,
            PrototypeCatalog.from_dict(
                {
                    "items": [
                        {
                            "name": "transport-belt",
                            "stack_size": 100,
                        }
                    ]
                }
            ),
            Position(0, 0),
            2,
        )
        self.assertEqual(
            [len(package.action_ids) for package in packages],
            [8, 10],
        )
        package_by_action = {
            action_id: package.id
            for package in packages
            for action_id in package.action_ids
        }
        for block_id, _, action_count in (
            ("block-a", 0, 8),
            ("block-b", 10, 8),
            ("block-c", 20, 1),
            ("block-d", 30, 1),
        ):
            self.assertEqual(
                {
                    package_by_action[f"{block_id}-{index}"]
                    for index in range(action_count)
                },
                {
                    package_by_action[f"{block_id}-0"],
                },
            )

    def test_configuration_actions_follow_builds_without_entering_manifest(self):
        actions = [
            PlanAction(
                "build-buffer",
                "build",
                "Build output chest.",
                {
                    "entity": "steel-chest",
                    "item": "steel-chest",
                    "position": {"x": 0, "y": 0},
                    "block_id": "smelting-output",
                },
            ),
            PlanAction(
                "register-buffer",
                "register_input",
                "Register plate output.",
                {
                    "entity": "steel-chest",
                    "item": "iron-plate",
                    "rate_per_minute": 120,
                    "position": {"x": 0, "y": 0},
                    "block_id": "smelting-output",
                },
                depends_on=("build-buffer",),
            ),
            PlanAction(
                "register-fluid-buffer",
                "register_fluid",
                "Register water output.",
                {
                    "entity": "pipe",
                    "fluid": "water",
                    "rate_per_minute": 120,
                    "position": {"x": 1, "y": 0},
                    "block_id": "smelting-output",
                },
                depends_on=("build-buffer",),
            ),
        ]
        packages = _make_work_packages(
            actions,
            PrototypeCatalog.from_dict(
                {"items": [{"name": "steel-chest", "stack_size": 50}]}
            ),
            Position(0, 0),
            1,
        )
        self.assertEqual(
            set(packages[0].action_ids),
            {"build-buffer", "register-buffer", "register-fluid-buffer"},
        )
        self.assertEqual(packages[0].required_items, {"steel-chest": 1})

    def test_seeded_site_contracts_produce_byte_identical_plans(self):
        planner = ProceduralPlanner(PrototypeCatalog.from_dict(CATALOG))
        for seed in range(8):
            endpoints = [
                InputEndpoint(
                    f"iron-{seed}",
                    "iron-plate",
                    120,
                    100 + seed,
                    Position(-40 - seed, -4),
                    Direction.EAST,
                    "player",
                    "nauvis",
                    1,
                ).to_dict(),
                InputEndpoint(
                    f"copper-{seed}",
                    "copper-plate",
                    60,
                    200 + seed,
                    Position(-40 - seed, 28),
                    Direction.EAST,
                    "player",
                    "nauvis",
                    1,
                ).to_dict(),
            ]
            snapshot = WorldSnapshot(
                tick=seed,
                players=[
                    PlayerSnapshot(
                        1,
                        "ted",
                        "player",
                        "nauvis",
                        Position(seed * 2, 0),
                    )
                ],
                input_endpoints=endpoints,
                site_context={
                    "power_poles": [
                        {
                            "name": "medium-electric-pole",
                            "position": {"x": -8 + seed, "y": -8},
                        }
                    ]
                },
            )
            goal = GoalSpec(
                f"goal-seed-{seed}",
                "make 60 spm red science",
                "Red science",
                1,
                "player",
                "nauvis",
                700 + seed,
                "automation-science-pack",
                60,
                constraints={"require_input_endpoints": True, "seed": seed},
            )
            self.assertEqual(
                planner.plan(goal, snapshot).to_dict(),
                planner.plan(goal, snapshot).to_dict(),
            )

    def test_logistic_science_compiler_builds_exact_graph_and_allocations(self):
        endpoints = [
            InputEndpoint(
                f"iron-{index}",
                "iron-plate",
                120,
                100 + index,
                Position(-47.5, y),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict()
            for index, y in enumerate(
                (-23.5, 0.5, 24.5),
                start=1,
            )
        ]
        endpoints.append(
            InputEndpoint(
                "copper-1",
                "copper-plate",
                90,
                200,
                Position(-47.5, 48.5),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict()
        )
        snapshot = WorldSnapshot(
            tick=1,
            players=[PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -5.5, "y": -5.5},
                    }
                ],
                "blockers": [
                    {
                        "name": "electric-energy-interface",
                        "position": {"x": -8, "y": -6},
                    },
                    *(
                        {
                            "name": "steel-chest",
                            "position": {"x": x, "y": -17.5},
                        }
                        for x in (-7.5, -3.5, 0.5, 4.5, 8.5, 12.5)
                    ),
                ],
            },
        )
        goal = GoalSpec(
            "goal-logistic",
            "make 60 spm logistic science",
            "Logistic science",
            1,
            "player",
            "nauvis",
            800,
            "logistic-science-pack",
            60,
            constraints={"require_input_endpoints": True},
        )
        planner = ProceduralPlanner(PrototypeCatalog.from_dict(LOGISTIC_CATALOG))
        first_started = time.monotonic()
        first = planner.plan(goal, snapshot)
        first_elapsed = time.monotonic() - first_started
        second_started = time.monotonic()
        second = planner.plan(goal, snapshot)
        second_elapsed = time.monotonic() - second_started
        self.assertLess(first_elapsed, 20)
        self.assertLess(second_elapsed, 20)
        self.assertEqual(first.to_dict(), second.to_dict())
        # A host where every clock reading is two seconds later than the last
        # used to hit the ten second cutoff before a candidate routed. The
        # search is counted now, so it must return the same plan.
        slow_clock = iter(range(0, 10_000, 2))

        class SlowTime:
            @staticmethod
            def monotonic() -> float:
                return float(next(slow_clock))

        with patch(
            "factorio_companion.planning.compact.compiler.time", SlowTime
        ):
            slow = planner.plan(goal, snapshot)
        self.assertEqual(first.to_dict(), slow.to_dict())
        self.assertEqual(first.planner_version, "blueprint-modular-v1")
        self.assertEqual(first.revision_schema, 6)
        core = first.layout_contract.production_core_bounds
        self.assertLessEqual(core["right"] - core["left"], 64)
        self.assertLessEqual(core["bottom"] - core["top"], 64)
        self.assertEqual(
            [
                (block.recipe, block.machine, block.machine_count)
                for block in first.production_blocks
            ],
            [
                ("copper-cable", "assembling-machine-2", 1),
                ("iron-gear-wheel", "assembling-machine-2", 1),
                ("electronic-circuit", "assembling-machine-1", 1),
                ("transport-belt", "assembling-machine-1", 1),
                ("inserter", "assembling-machine-1", 1),
                ("logistic-science-pack", "assembling-machine-2", 8),
            ],
        )
        self.assertEqual(
            {
                allocation.item: sum(
                    item.allocated_rate_per_minute
                    for item in first.input_allocations
                    if item.item == allocation.item
                )
                for allocation in first.input_allocations
            },
            {"copper-plate": 90, "iron-plate": 330},
        )
        self.assertEqual(len(first.work_packages), 2)
        self.assertTrue(first.material_flows)
        self.assertTrue(all(flow.action_ids for flow in first.material_flows))
        self.assertEqual(
            [
                (flow.target_block_id, flow.rate_per_minute)
                for flow in first.material_flows
                if flow.item == "iron-gear-wheel"
            ],
            [
                ("block-02-inserter", 60),
                ("block-01-transport-belt", 30),
            ],
        )
        iron_targets = []
        for flow in first.material_flows:
            if flow.item == "iron-plate" and flow.target_block_id not in iron_targets:
                iron_targets.append(flow.target_block_id)
        self.assertEqual(
            iron_targets,
            [
                "block-00-iron-gear-wheel",
                "block-01-electronic-circuit",
                "block-01-transport-belt",
                "block-02-inserter",
            ],
        )
        self.assertFalse(
            any(
                action.payload.get("entity")
                in {"transport-belt", "underground-belt"}
                and math.floor(action.payload["position"]["x"]) == -6
                and math.floor(action.payload["position"]["y"]) == -6
                for action in first.actions
            ),
            "material routing crossed the live power anchor",
        )
        pole_action_by_position = {
            (
                action.payload["position"]["x"],
                action.payload["position"]["y"],
            ): action
            for action in first.actions
            if action.payload.get("entity") == "medium-electric-pole"
        }
        self.assertTrue(
            all(
                action.payload.get("power_parent_position")
                for action in pole_action_by_position.values()
            ),
            "every planned pole must belong to the approved parent tree",
        )
        planned_parent_count = 0
        existing_parent_count = 0
        for action in first.actions:
            parent_position = action.payload.get("power_parent_position")
            if not parent_position:
                continue
            parent = pole_action_by_position.get(
                (parent_position["x"], parent_position["y"])
            )
            if parent is None:
                if action.payload.get("entity") == "medium-electric-pole":
                    existing_parent_count += 1
                continue
            planned_parent_count += 1
            self.assertIn(parent.id, action.depends_on)
            self.assertEqual(
                action.payload.get("power_parent_action_id"),
                parent.id,
            )
        self.assertGreater(planned_parent_count, 0)
        self.assertEqual(
            planned_parent_count + existing_parent_count,
            len(pole_action_by_position),
        )
        self.assertGreater(existing_parent_count, 0)
        power_access_edges = 0
        for pole in pole_action_by_position.values():
            pole_position = pole.payload["position"]
            for action in first.actions:
                if action.payload.get("entity", "").endswith(
                    "electric-pole"
                ):
                    continue
                position = action.payload.get("position")
                if not position:
                    continue
                if math.hypot(
                    position["x"] - pole_position["x"],
                    position["y"] - pole_position["y"],
                ) <= 12:
                    power_access_edges += 1
                    self.assertIn(pole.id, action.depends_on)
        self.assertGreater(power_access_edges, 0)
        underground_pair_count = 0
        action_by_id = {action.id: action for action in first.actions}
        for flow in first.material_flows:
            flow_actions = [
                action_by_id[action_id]
                for action_id in flow.action_ids
                if action_by_id[action_id].payload.get("entity")
                in {"transport-belt", "underground-belt"}
            ]
            for entrance, exit_action in zip(
                flow_actions,
                flow_actions[1:], strict=False,
            ):
                if (
                    entrance.payload.get("entity")
                    == "underground-belt"
                    and entrance.payload.get("belt_to_ground_type")
                    == "input"
                    and exit_action.payload.get("entity")
                    == "underground-belt"
                    and exit_action.payload.get("belt_to_ground_type")
                    == "output"
                ):
                    underground_pair_count += 1
                    self.assertIn(
                        entrance.id,
                        exit_action.depends_on,
                    )
        self.assertGreater(underground_pair_count, 0)
        underground_by_route: dict[str, list[PlanAction]] = {}
        for action in first.actions:
            route_id = str(action.payload.get("flow_id", ""))
            if (
                action.payload.get("entity") == "underground-belt"
                and route_id
            ):
                underground_by_route.setdefault(route_id, []).append(
                    action
                )
        tunnel_occupancy: set[tuple[int, int, int]] = set()
        for route_id, route_actions in sorted(
            underground_by_route.items()
        ):
            ordered_route = sorted(
                route_actions,
                key=lambda action: action.id,
            )
            for entrance, exit_action in zip(
                ordered_route,
                ordered_route[1:], strict=False,
            ):
                if (
                    entrance.payload.get("belt_to_ground_type")
                    != "input"
                    or exit_action.payload.get("belt_to_ground_type")
                    != "output"
                ):
                    continue
                start = entrance.payload["position"]
                end = exit_action.payload["position"]
                axis = 0 if start["y"] == end["y"] else 1
                fixed = start["y"] if axis == 0 else start["x"]
                minimum = math.floor(
                    min(
                        start["x"] if axis == 0 else start["y"],
                        end["x"] if axis == 0 else end["y"],
                    )
                )
                maximum = math.floor(
                    max(
                        start["x"] if axis == 0 else start["y"],
                        end["x"] if axis == 0 else end["y"],
                    )
                )
                occupied = {
                    (
                        value if axis == 0 else math.floor(fixed),
                        math.floor(fixed) if axis == 0 else value,
                        axis,
                    )
                    for value in range(minimum, maximum + 1)
                }
                self.assertFalse(
                    occupied & tunnel_occupancy,
                    f"route {route_id} overlaps a same-axis tunnel",
                )
                tunnel_occupancy.update(occupied)
        self.assertEqual(
            {
                target.item: target.minimum_rate_per_minute
                for target in first.verification.targets
            },
            {
                "logistic-science-pack": 54,
                "iron-gear-wheel": 72,
                "copper-cable": 144,
                "electronic-circuit": 48,
                "transport-belt": 48,
                "inserter": 48,
            },
        )
        _validate_action_dependencies(first.actions)
        _validate_dedicated_belt_connections(first.actions)
        endpoint_by_id = {endpoint.id: endpoint for endpoint in first.input_endpoints}
        for flow in first.material_flows:
            flow_actions = [action_by_id[action_id] for action_id in flow.action_ids]
            belts = [
                action
                for action in flow_actions
                if action.payload.get("entity") == "transport-belt"
            ]
            route_belts = [
                action
                for action in belts
                if action.payload.get("template_role")
                == "inter-port-route"
                and ":internal:"
                not in str(action.payload.get("flow_id", ""))
            ]
            route_groups: dict[str, list] = {}
            for action in route_belts:
                route_groups.setdefault(
                    str(action.payload.get("flow_id", "")),
                    [],
                ).append(action)
            for detour_belts in tuple(route_groups.values()) or (belts,):
                self.assertLessEqual(
                    len(detour_belts),
                    _maximum_route_tiles(
                        Position.from_dict(
                            detour_belts[0].payload["position"]
                        ),
                        Position.from_dict(
                            detour_belts[-1].payload["position"]
                        ),
                    ),
                    flow.id,
                )
            source_inserter = flow_actions[0]
            if source_inserter.payload.get("entity") not in {
                "fast-inserter",
                "long-handed-inserter",
            }:
                self.assertEqual(
                    source_inserter.payload.get("template_role"),
                    "output-belt",
                    flow.id,
                )
                continue
            source_position = (
                endpoint_by_id[flow.source_endpoint_id].position
                if flow.source_endpoint_id
                else Position.from_dict(
                    action_by_id[source_inserter.depends_on[0]].payload["position"]
                )
            )
            expected_source_direction = _direction_toward(
                Position.from_dict(source_inserter.payload["position"]),
                source_position,
            )
            self.assertEqual(
                source_inserter.payload["direction"],
                expected_source_direction,
                flow.id,
            )

        for action in first.actions:
            if (
                action.payload.get("entity")
                not in {"fast-inserter", "long-handed-inserter"}
                or action.payload.get("flow_id")
            ):
                continue
            dependencies = [action_by_id[action_id] for action_id in action.depends_on]
            machine = next(
                (
                    dependency
                    for dependency in dependencies
                    if dependency.payload.get("recipe")
                ),
                None,
            )
            if machine is None:
                continue
            expected_direction = _direction_toward(
                Position.from_dict(action.payload["position"]),
                Position.from_dict(machine.payload["position"]),
            )
            if action.payload.get("template_role") != "output-inserter":
                expected_direction = (expected_direction + 8) % 16
            self.assertEqual(
                action.payload["direction"],
                expected_direction,
                action.id,
            )
        for action in first.actions:
            if (
                action.payload.get("template_role")
                != "source-egress-inserter"
            ):
                continue
            source_buffer = next(
                action_by_id[action_id]
                for action_id in action.depends_on
                if action_by_id[action_id].payload.get("entity")
                == "steel-chest"
            )
            self.assertEqual(
                action.payload["direction"],
                _direction_toward(
                    Position.from_dict(action.payload["position"]),
                    Position.from_dict(
                        source_buffer.payload["position"]
                    ),
                ),
                action.id,
            )
        pole_actions = [
            action
            for action in first.actions
            if action.payload.get("entity") == "medium-electric-pole"
        ]
        pole_positions = [
            Position.from_dict(action.payload["position"])
            for action in pole_actions
        ]
        for action in first.actions:
            if action.payload.get("entity") not in {
                "assembling-machine-2",
                "fast-inserter",
                "long-handed-inserter",
            }:
                continue
            position = Position.from_dict(action.payload["position"])
            self.assertTrue(
                any(
                    abs(position.x - pole.x) <= 3.5
                    and abs(position.y - pole.y) <= 3.5
                    for pole in pole_positions
                ),
                f"{action.id} is outside electric-pole supply coverage",
            )
        connected_poles = [Position(-5.5, -5.5)]
        remaining_poles = list(pole_positions)
        while remaining_poles:
            newly_connected = [
                position
                for position in remaining_poles
                if any(
                    math.hypot(
                        position.x - connected.x,
                        position.y - connected.y,
                    )
                    <= 8.5
                    for connected in connected_poles
                )
            ]
            self.assertTrue(
                newly_connected,
                "planned electric poles contain a disconnected component",
            )
            connected_poles.extend(newly_connected)
            remaining_poles = [
                position
                for position in remaining_poles
                if position not in newly_connected
            ]

    def test_terminal_flows_enter_input_belts_upstream_of_consumers(self):
        endpoints = [
            InputEndpoint(
                f"iron-east-{index}",
                "iron-plate",
                75,
                500 + index,
                Position(80.5, y),
                Direction.WEST,
                "player",
                "nauvis",
                1,
                egress_direction=Direction.WEST,
                egress_inserter_position=Position(79.5, y),
                egress_belt_position=Position(78.5, y),
            ).to_dict()
            for index, y in enumerate((-16.5, 16.5), start=1)
        ]
        snapshot = WorldSnapshot(
            tick=1,
            players=[
                PlayerSnapshot(
                    1,
                    "ted",
                    "player",
                    "nauvis",
                    Position(-48, 0),
                )
            ],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -56, "y": 0},
                    }
                ]
            },
        )
        goal = GoalSpec(
            "goal-east-fed-belts",
            "make 75 transport belts per minute",
            "Transport belts",
            1,
            "player",
            "nauvis",
            1,
            "transport-belt",
            75,
            constraints={"require_input_endpoints": True},
        )

        plan = ProceduralPlanner(
            PrototypeCatalog.from_dict(LOGISTIC_CATALOG)
        ).plan(goal, snapshot)
        action_by_id = {action.id: action for action in plan.actions}
        for flow in plan.material_flows:
            if not flow.source_endpoint_id:
                continue
            flow_actions = [
                action_by_id[action_id]
                for action_id in flow.action_ids
            ]
            terminal = next(
                action
                for action in reversed(flow_actions)
                if (
                    action.payload.get("entity") == "transport-belt"
                    and action.payload.get("port_id")
                    == flow.ingredient_port_id
                    and not action.payload.get("flow_id")
                )
            )
            feed_belts = [
                action_by_id[dependency]
                for action in plan.actions
                if (
                    action.payload.get("port_id")
                    == flow.ingredient_port_id
                    and action.payload.get("entity")
                    in {"fast-inserter", "long-handed-inserter"}
                    and not action.payload.get("flow_id")
                )
                for dependency in action.depends_on
                if action_by_id[dependency].payload.get("entity")
                == "transport-belt"
            ]
            self.assertTrue(feed_belts, flow.id)
            terminal_position = Position.from_dict(
                terminal.payload["position"]
            )
            direction = int(terminal.payload["direction"])
            for feed_belt in feed_belts:
                feed_position = Position.from_dict(
                    feed_belt.payload["position"]
                )
                if direction == Direction.EAST:
                    self.assertLessEqual(
                        terminal_position.x,
                        feed_position.x,
                        flow.id,
                    )
                elif direction == Direction.WEST:
                    self.assertGreaterEqual(
                        terminal_position.x,
                        feed_position.x,
                        flow.id,
                    )
                elif direction == Direction.SOUTH:
                    self.assertLessEqual(
                        terminal_position.y,
                        feed_position.y,
                        flow.id,
                    )
                else:
                    self.assertGreaterEqual(
                        terminal_position.y,
                        feed_position.y,
                        flow.id,
                    )

    def test_high_rate_intermediate_uses_every_output_buffer(self):
        endpoints = [
            InputEndpoint(
                f"copper-{index}",
                "copper-plate",
                120,
                200 + index,
                Position(-64, y),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict()
            for index, y in enumerate((-48, -32, -16, 0), start=1)
        ]
        endpoints.extend(
            InputEndpoint(
                f"iron-{index}",
                "iron-plate",
                120,
                300 + index,
                Position(-64, y),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict()
            for index, y in enumerate((16, 32, 48), start=1)
        )
        snapshot = WorldSnapshot(
            tick=1,
            players=[
                PlayerSnapshot(
                    1,
                    "ted",
                    "player",
                    "nauvis",
                    Position(0, 0),
                )
            ],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -8, "y": -8},
                    }
                ]
            },
        )
        goal = GoalSpec(
            "goal-circuit-300",
            "make 300 electronic circuits per minute",
            "Electronic circuits",
            1,
            "player",
            "nauvis",
            900,
            "electronic-circuit",
            300,
            constraints={"require_input_endpoints": True},
        )

        plan = ProceduralPlanner(
            PrototypeCatalog.from_dict(LOGISTIC_CATALOG)
        ).plan(goal, snapshot)
        blocks = {block.recipe: block for block in plan.production_blocks}
        self.assertEqual(blocks["copper-cable"].machine_count, 5)
        self.assertEqual(blocks["electronic-circuit"].machine_count, 5)

        action_by_id = {action.id: action for action in plan.actions}
        cable_block_id = blocks["copper-cable"].id
        cable_chests = {
            action.id
            for action in plan.actions
            if action.payload.get("block_id") == cable_block_id
            and action.payload.get("entity") == "steel-chest"
        }
        cable_output_inserters = [
            action
            for action in plan.actions
            if action.payload.get("block_id") == cable_block_id
            and action.payload.get("entity") == "fast-inserter"
            and action.payload.get("template_role") == "output-inserter"
        ]
        cable_flows = [
            flow for flow in plan.material_flows
            if flow.item == "copper-cable"
        ]
        circuit_block_id = blocks["electronic-circuit"].id
        circuit_collectors = [
            action
            for action in plan.actions
            if action.payload.get("block_id") == circuit_block_id
            and action.payload.get("template_role")
            == "managed-output-inserter"
        ]
        circuit_chests = [
            action
            for action in plan.actions
            if action.payload.get("block_id") == circuit_block_id
            and action.payload.get("template_role") == "output-buffer"
        ]
        self.assertEqual(len(cable_chests), 0)
        self.assertEqual(len(cable_output_inserters), 10)
        self.assertEqual(len(cable_flows), 1)
        self.assertEqual(
            {flow.rate_per_minute for flow in cable_flows},
            {900},
        )
        cable_source = action_by_id[cable_flows[0].action_ids[0]]
        self.assertEqual(
            cable_source.payload.get("template_role"),
            "output-belt",
        )
        self.assertEqual(
            cable_source.payload.get("block_id"),
            cable_block_id,
        )
        self.assertEqual(len(circuit_collectors), 3)
        self.assertEqual(len(circuit_chests), 3)
        self.assertTrue(
            all(
                collector.depends_on
                and action_by_id[collector.depends_on[0]].payload.get(
                    "template_role"
                )
                == "output-belt"
                for collector in circuit_collectors
            )
        )
        self.assertEqual(
            {chest.depends_on[0] for chest in circuit_chests},
            {collector.id for collector in circuit_collectors},
        )
        machine_positions = [
            Position.from_dict(action.payload["position"])
            for action in plan.actions
            if action.payload.get("entity") == "assembling-machine-2"
        ]
        routed_belts = [
            Position.from_dict(action.payload["position"])
            for action in plan.actions
            if action.payload.get("flow_id")
            and action.payload.get("entity") in {
                "transport-belt",
                "underground-belt",
            }
        ]
        self.assertTrue(
            all(
                abs(machine.x - belt.x) > 1
                or abs(machine.y - belt.y) > 1
                for machine in machine_positions
                for belt in routed_belts
            )
        )
        _validate_action_dependencies(plan.actions)
        _validate_material_flows(plan.actions, plan.material_flows)

    def test_low_rate_endpoint_bank_merges_before_shared_ingredient_port(self):
        endpoints = [
            InputEndpoint(
                f"iron-{index:02d}",
                "iron-plate",
                18.75,
                300 + index,
                Position(-48, -45 + index * 10),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict()
            for index in range(10)
        ]
        snapshot = WorldSnapshot(
            tick=1,
            players=[
                PlayerSnapshot(
                    1,
                    "ted",
                    "player",
                    "nauvis",
                    Position(0, 0),
                )
            ],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -8, "y": 0},
                    }
                ]
            },
        )
        goal = GoalSpec(
            "goal-endpoint-merge",
            "make 120 transport belts per minute",
            "Transport belts",
            1,
            "player",
            "nauvis",
            801,
            "transport-belt",
            120,
            constraints={"require_input_endpoints": True},
        )
        plan = ProceduralPlanner(
            PrototypeCatalog.from_dict(LOGISTIC_CATALOG)
        ).plan(goal, snapshot)
        terminal_flows = [
            flow
            for flow in plan.material_flows
            if flow.source_endpoint_id
        ]
        grouped = {}
        for flow in terminal_flows:
            grouped.setdefault(
                (
                    flow.item,
                    flow.target_block_id,
                    flow.ingredient_port_id,
                ),
                [],
            ).append(flow)
        merged = max(grouped.values(), key=len)
        self.assertGreater(len(merged), 2)
        self.assertTrue(
            any(
                set(left.action_ids) & set(right.action_ids)
                for index, left in enumerate(merged)
                for right in merged[index + 1 :]
            )
        )

    def test_site_blockers_expand_live_collision_boxes(self):
        self.assertEqual(
            _site_blocker_tiles(
                [
                    {
                        "position": {"x": 10, "y": 20},
                        "bounding_box": {
                            "left_top": {"x": 9, "y": 19},
                            "right_bottom": {"x": 11, "y": 21},
                        },
                    },
                    {"position": {"x": -4.5, "y": 3.5}},
                ]
            ),
            {
                (9, 19),
                (9, 20),
                (10, 19),
                (10, 20),
                (-5, 3),
            },
        )

    def test_existing_belt_exit_tiles_are_reserved_against_side_ingress(self):
        blockers = [
            {
                "name": "transport-belt",
                "type": "transport-belt",
                "position": {"x": -156.5, "y": -527.5},
                "bounding_box": {
                    "left_top": {
                        "x": -156.8984375,
                        "y": -527.8984375,
                    },
                    "right_bottom": {
                        "x": -156.1015625,
                        "y": -527.1015625,
                    },
                },
                "direction": Direction.WEST,
            },
            {
                "name": "steel-chest",
                "type": "container",
                "position": {"x": 10.5, "y": 20.5},
                "direction": Direction.EAST,
            },
        ]

        self.assertEqual(
            _site_belt_exit_tiles(blockers),
            {(-158, -528)},
        )

    def test_long_belt_route_uses_distance_scaled_detour_limit(self):
        start = Position(0, 0)
        goal = Position(0, 520)
        route_limit = _maximum_route_tiles(start, goal)
        self.assertGreater(route_limit, 500)
        self.assertEqual(
            _bounded_path_via(start, goal, set(), 500, 0),
            [],
        )
        route = _bounded_path_via(start, goal, set(), route_limit, 0)
        self.assertEqual(len(route), 521)
        self.assertLessEqual(len(route), route_limit)

    def test_connected_layout_retries_after_full_flow_rejection(self):
        endpoint = InputEndpoint(
            "iron-1",
            "iron-plate",
            120,
            100,
            Position(-40, 0),
            Direction.EAST,
            "player",
            "nauvis",
            1,
        )
        snapshot = WorldSnapshot(
            tick=1,
            players=[
                PlayerSnapshot(
                    1,
                    "ted",
                    "player",
                    "nauvis",
                    Position(0, 0),
                )
            ],
            input_endpoints=[endpoint.to_dict()],
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -8, "y": -8},
                    }
                ]
            },
        )
        goal = GoalSpec(
            "goal-retry",
            "make transport belts",
            "Transport belts",
            1,
            "player",
            "nauvis",
            801,
            "transport-belt",
            60,
            constraints={"require_input_endpoints": True},
        )
        calls = 0

        def reject_first(actions, flows):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ValueError("synthetic full-flow rejection")
            _validate_material_flows(actions, flows)

        with patch(
            "factorio_companion.planning.compact.candidate."
            "validate_material_flows",
            side_effect=reject_first,
        ):
            plan = ProceduralPlanner(
                PrototypeCatalog.from_dict(LOGISTIC_CATALOG)
            ).plan(goal, snapshot)

        self.assertGreaterEqual(calls, 2)
        self.assertTrue(plan.material_flows)

    def test_registered_egress_is_the_only_endpoint_route_origin(self):
        endpoint = InputEndpoint(
            "iron-egress",
            "iron-plate",
            120,
            100,
            Position(-40.5, 0.5),
            Direction.EAST,
            "player",
            "nauvis",
            1,
            egress_direction=Direction.EAST,
            egress_inserter_position=Position(-39.5, 0.5),
            egress_belt_position=Position(-38.5, 0.5),
        )
        snapshot = WorldSnapshot(
            tick=1,
            players=[
                PlayerSnapshot(
                    1,
                    "ted",
                    "player",
                    "nauvis",
                    Position(0, 0),
                )
            ],
            input_endpoints=[endpoint.to_dict()],
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -8.5, "y": -8.5},
                    }
                ]
            },
        )
        goal = GoalSpec(
            "goal-egress",
            "make transport belts",
            "Transport belts",
            1,
            "player",
            "nauvis",
            target_item="transport-belt",
            target_rate=60,
            constraints={"require_input_endpoints": True},
        )

        plan = ProceduralPlanner(
            PrototypeCatalog.from_dict(LOGISTIC_CATALOG)
        ).plan(goal, snapshot)

        flow = next(
            value
            for value in plan.material_flows
            if value.source_endpoint_id == endpoint.id
        )
        source_action = {
            action.id: action for action in plan.actions
        }[flow.action_ids[0]]
        self.assertEqual(
            Position.from_dict(source_action.payload["position"]),
            endpoint.egress_inserter_position,
        )
        self.assertEqual(
            source_action.payload["direction"],
            (endpoint.egress_direction + 8) % 16,
        )
        self.assertEqual(source_action.payload["filter_item"], "iron-plate")

    def test_same_item_endpoint_runways_merge_out_of_adjacent_bank(self):
        endpoints = [
            InputEndpoint(
                f"iron-bank-{index + 1}",
                "iron-plate",
                75,
                200 + index,
                Position(-40.5 + index * 4, 0.5),
                Direction.SOUTH,
                "player",
                "nauvis",
                1,
                egress_direction=Direction.SOUTH,
                egress_inserter_position=Position(
                    -40.5 + index * 4,
                    1.5,
                ),
                egress_belt_position=Position(
                    -40.5 + index * 4,
                    2.5,
                ),
            )
            for index in range(3)
        ]
        blockers = [
            {
                "name": "transport-belt",
                "type": "transport-belt",
                "position": {"x": x + 0.5, "y": 7.5},
            }
            for x in range(-60, 21)
        ]
        bank_snapshot = WorldSnapshot(
            tick=1,
            players=[
                PlayerSnapshot(
                    1,
                    "ted",
                    "player",
                    "nauvis",
                    Position(0, 0),
                ),
            ],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": 16.5, "y": 100.5},
                    },
                ],
                "blockers": blockers,
            },
        )
        goal = GoalSpec(
            "goal-adjacent-bank",
            "make 60 transport belts per minute",
            "Transport belts",
            1,
            "player",
            "nauvis",
            target_item="transport-belt",
            target_rate=60,
            constraints={
                "require_input_endpoints": True,
                "anchor_offset_y": 100,
                "construction_bounds": {
                    "left_top_x": -96,
                    "left_top_y": -64,
                    "right_bottom_x": 160,
                    "right_bottom_y": 192,
                },
                "site_blockers": blockers,
            },
        )

        plan = ProceduralPlanner(
            PrototypeCatalog.from_dict(LOGISTIC_CATALOG)
        ).plan(goal, bank_snapshot)

        terminal_flows = [
            flow
            for flow in plan.material_flows
            if flow.source_endpoint_id
        ]
        self.assertGreaterEqual(len(terminal_flows), 2)
        self.assertIn(
            "iron-bank-2",
            {flow.source_endpoint_id for flow in terminal_flows},
        )
        _validate_material_flows(plan.actions, plan.material_flows)

    def test_input_cap_reports_declared_usable_and_missing_rates(self):
        endpoints = (
            InputEndpoint(
                "iron-1",
                "iron-plate",
                500,
                1,
                Position(0, 0),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ),
        )
        with self.assertRaises(MissingInputError) as raised:
            ProceduralPlanner._allocate_inputs(endpoints, {"iron-plate": 330})
        self.assertEqual(
            raised.exception.diagnostics["iron-plate"],
            {
                "required": 330,
                "declared": 500,
                "usable": 120,
                "missing": 210,
            },
        )

    def test_input_allocation_prefers_unshared_endpoint_egress(self):
        endpoints = (
            InputEndpoint(
                "iron-1",
                "iron-plate",
                120,
                1,
                Position(0, 0),
                Direction.EAST,
                "player",
                "nauvis",
                1,
                allocated_rate_per_minute=90,
                available_rate_per_minute=30,
            ),
            InputEndpoint(
                "iron-2",
                "iron-plate",
                120,
                2,
                Position(0, 8),
                Direction.EAST,
                "player",
                "nauvis",
                1,
                available_rate_per_minute=120,
            ),
        )
        allocations = ProceduralPlanner._allocate_inputs(
            endpoints,
            {"iron-plate": 100},
        )
        self.assertEqual(
            {
                allocation.endpoint_id: allocation.allocated_rate_per_minute
                for allocation in allocations
            },
            {"iron-1": 0, "iron-2": 100},
        )

    def test_input_allocation_rejects_a_physically_occupied_egress(self):
        endpoints = (
            InputEndpoint(
                "blocked-iron",
                "iron-plate",
                120,
                1,
                Position(0, 0),
                Direction.EAST,
                "player",
                "nauvis",
                1,
                available_rate_per_minute=120,
                egress_available=False,
            ),
            InputEndpoint(
                "clear-iron",
                "iron-plate",
                120,
                2,
                Position(0, 8),
                Direction.EAST,
                "player",
                "nauvis",
                1,
                available_rate_per_minute=120,
                egress_available=True,
            ),
        )

        allocations = ProceduralPlanner._allocate_inputs(
            endpoints,
            {"iron-plate": 100},
        )

        self.assertEqual(
            {
                allocation.endpoint_id: allocation.allocated_rate_per_minute
                for allocation in allocations
            },
            {"blocked-iron": 0, "clear-iron": 100},
        )


def _position_tile(position: Position) -> tuple[int, int]:
    return math.floor(position.x), math.floor(position.y)


def _direction_toward(start: Position, end: Position) -> int:
    dx = math.floor(end.x) - math.floor(start.x)
    dy = math.floor(end.y) - math.floor(start.y)
    if abs(dx) > abs(dy):
        return Direction.EAST if dx > 0 else Direction.WEST
    return Direction.SOUTH if dy > 0 else Direction.NORTH


if __name__ == "__main__":
    unittest.main()
