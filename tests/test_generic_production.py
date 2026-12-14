import math
import unittest
from copy import deepcopy
from dataclasses import replace
from time import monotonic

from factorio_companion.capabilities.generic_production_capability import (
    GenericProductionCapabilityPlanner,
)
from factorio_companion.copilot_models import (
    CapabilitySnapshot,
    FluidEndpoint,
    GoalSpec,
    InputEndpoint,
    PlanSketch,
)
from factorio_companion.generic_production import (
    CompactMixedProductionCompiler,
    GenericProductionCompiler,
    GenericProductionGraph,
    validate_generic_topology,
)
from factorio_companion.models import (
    Direction,
    PlayerSnapshot,
    Position,
    WorldSnapshot,
)
from factorio_companion.planning.fluid_allocations import allocate_fluid_endpoints
from factorio_companion.procedural_planner import (
    ProceduralPlanner,
    ProductionNode,
    PrototypeCatalog,
    RecipeIngredient,
    RecipeProduct,
    RecipeSpec,
)

CATALOG = {
    "recipes": [
        {
            "name": "electric-engine-unit",
            "energy": 10,
            "categories": ["crafting-with-fluid"],
            "ingredients": [
                {"name": "engine-unit", "amount": 1, "type": "item"},
                {"name": "electronic-circuit", "amount": 2, "type": "item"},
                {
                    "name": "lubricant",
                    "amount": 15,
                    "type": "fluid",
                    "fluidbox_index": 1,
                },
            ],
            "products": [
                {
                    "name": "electric-engine-unit",
                    "amount": 1,
                    "type": "item",
                }
            ],
        }
    ],
    "machines": [
        {
            "name": "assembling-machine-2",
            "item": "assembling-machine-2",
            "crafting_speed": 0.75,
            "categories": ["crafting", "crafting-with-fluid"],
            "entity_type": "assembling-machine",
            "collision_box": {
                "left_top": {"x": -1.4, "y": -1.4},
                "right_bottom": {"x": 1.4, "y": 1.4},
            },
            "energy_usage_kw": 150,
            "fluidboxes": [
                {
                    "index": 1,
                    "production_type": "input",
                    "pipe_connections": [
                        {
                            "positions": [
                                {"x": 0, "y": -2},
                                {"x": 2, "y": 0},
                                {"x": 0, "y": 2},
                                {"x": -2, "y": 0},
                            ],
                            "direction": 0,
                        }
                    ],
                }
            ],
        }
    ],
}


class GenericProductionTests(unittest.TestCase):
    def snapshot(self) -> WorldSnapshot:
        item_endpoints = [
            InputEndpoint(
                "engine-source",
                "engine-unit",
                120,
                10,
                Position(-40, -8),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict(),
            InputEndpoint(
                "circuit-source",
                "electronic-circuit",
                120,
                11,
                Position(-40, 8),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict(),
        ]
        fluid_endpoint = FluidEndpoint(
            "lubricant-source",
            "lubricant",
            300,
            12,
            Position(-40, 24),
            Direction.EAST,
            "player",
            "nauvis",
            1,
            connection_position=Position(-38, 24),
            connection_direction=Direction.EAST,
        )
        return WorldSnapshot(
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
            input_endpoints=item_endpoints,
            fluid_endpoints=[fluid_endpoint.to_dict()],
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -8, "y": -8},
                    }
                ]
            },
        )

    def test_mixed_item_fluid_graph_and_plan_are_deterministic(self):
        catalog = PrototypeCatalog.from_dict(CATALOG)
        compiler = GenericProductionCompiler(
            catalog,
            ProceduralPlanner(catalog),
        )
        goal = GoalSpec(
            "electric-engines",
            "Make electric engines",
            "Electric engines",
            1,
            "player",
            "nauvis",
            10,
            "electric-engine-unit",
            6,
            constraints={"require_input_endpoints": True},
        )
        graph = compiler.graph(
            "electric-engine-unit",
            6,
            "nauvis",
            item_terminals={"engine-unit", "electronic-circuit"},
            fluid_terminals={"lubricant"},
        )
        self.assertEqual(
            graph.item_requirements,
            {"electronic-circuit": 12, "engine-unit": 6},
        )
        self.assertEqual(graph.fluid_requirements, {"lubricant": 90})

        started = monotonic()
        first = compiler.compile(goal, self.snapshot())
        compile_seconds = monotonic() - started
        second = compiler.compile(goal, self.snapshot())
        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertEqual(first.planner_version, "blueprint-mixed-v1")
        self.assertEqual(
            first.layout_contract.compiler_version,
            "blueprint-mixed-v1",
        )
        self.assertEqual(first.revision_schema, 6)
        self.assertEqual(
            [endpoint.id for endpoint in first.fluid_endpoints],
            ["lubricant-source"],
        )
        self.assertEqual(
            sum(
                allocation.allocated_rate_per_minute
                for allocation in first.fluid_allocations
            ),
            90,
        )
        self.assertTrue(
            any(flow.material_kind == "fluid" for flow in first.material_flows)
        )
        self.assertTrue(
            any(
                action.payload.get("entity") in {"pipe", "pipe-to-ground"}
                for action in first.actions
            )
        )
        self.assertEqual(len(first.work_packages), 2)
        self.assertLess(compile_seconds, 10)
        core = first.layout_contract.production_core_bounds
        self.assertLessEqual(core["right"] - core["left"], 64)
        self.assertLessEqual(core["bottom"] - core["top"], 64)
        self.assertTrue(
            any(
                assignment.get("material_kind") == "fluid"
                for block in first.production_blocks
                for assignment in block.port_assignments
            )
        )
        self.assertTrue(
            any(
                action.payload.get("entity") == "pipe-to-ground"
                for action in first.actions
            )
        )
        self.assertTrue(
            all(
                action.payload.get("fluid") == "lubricant"
                for action in first.actions
                if action.payload.get("entity")
                in {"pipe", "pipe-to-ground"}
            )
        )
        self.assertIn(
            "fluid_routes",
            first.verification.contracts,
        )
        final_target = next(
            target
            for target in first.verification.targets
            if target.role == "final"
        )
        self.assertEqual(final_target.minimum_rate_per_minute, 5.4)

        pipe_index = next(
            index
            for index, action in enumerate(first.actions)
            if action.payload.get("entity") == "pipe-to-ground"
        )
        changed_actions = list(first.actions)
        changed = changed_actions[pipe_index]
        changed_actions[pipe_index] = replace(
            changed,
            payload={
                **changed.payload,
                "direction": (int(changed.payload["direction"]) + 4) % 16,
            },
        )
        self.assertNotEqual(
            first.revision_hash,
            replace(first, actions=tuple(changed_actions)).revision_hash,
        )

    def test_serial_and_four_process_mixed_compilation_match(self):
        catalog = PrototypeCatalog.from_dict(CATALOG)
        compiler = GenericProductionCompiler(
            catalog,
            ProceduralPlanner(catalog),
        )
        goal = GoalSpec(
            "mixed-process-determinism",
            "Make electric engines",
            "Electric engines",
            1,
            "player",
            "nauvis",
            target_item="electric-engine-unit",
            target_rate=6,
            constraints={"require_input_endpoints": True},
        )
        snapshot = self.snapshot()
        item_endpoints = tuple(
            InputEndpoint.from_dict(value)
            for value in snapshot.input_endpoints
        )
        fluid_endpoints = tuple(
            FluidEndpoint.from_dict(value)
            for value in snapshot.fluid_endpoints
        )
        graph = compiler.graph(
            "electric-engine-unit",
            6,
            "nauvis",
            item_terminals={value.item for value in item_endpoints},
            fluid_terminals={value.fluid for value in fluid_endpoints},
        )
        item_allocations = ProceduralPlanner._allocate_inputs(
            item_endpoints,
            graph.item_requirements,
        )
        fluid_allocations = allocate_fluid_endpoints(
            fluid_endpoints,
            graph.fluid_requirements,
        )
        mixed = CompactMixedProductionCompiler(catalog)

        serial = mixed.compile(
            goal,
            snapshot,
            graph,
            item_endpoints,
            item_allocations,
            fluid_endpoints,
            fluid_allocations,
            revision=1,
            planner_workers=1,
        )
        parallel = mixed.compile(
            goal,
            snapshot,
            graph,
            item_endpoints,
            item_allocations,
            fluid_endpoints,
            fluid_allocations,
            revision=1,
            planner_workers=4,
        )

        self.assertEqual(serial.to_dict(), parallel.to_dict())

    def test_external_fluid_routes_preserve_registered_tile_phase(self):
        catalog = PrototypeCatalog.from_dict(CATALOG)
        snapshot = self.snapshot()

        def shifted(position):
            if position is None:
                return None
            return Position(position.x + 0.5, position.y + 0.5)

        item_endpoints = []
        for raw in snapshot.input_endpoints:
            endpoint = InputEndpoint.from_dict(raw)
            item_endpoints.append(
                replace(
                    endpoint,
                    position=shifted(endpoint.position),
                    source_position=shifted(endpoint.source_position),
                    egress_inserter_position=shifted(
                        endpoint.egress_inserter_position
                    ),
                    egress_belt_position=shifted(
                        endpoint.egress_belt_position
                    ),
                ).to_dict()
            )
        fluid_endpoints = []
        for raw in snapshot.fluid_endpoints:
            endpoint = FluidEndpoint.from_dict(raw)
            fluid_endpoints.append(
                replace(
                    endpoint,
                    position=shifted(endpoint.position),
                    connection_position=shifted(
                        endpoint.connection_position
                    ),
                ).to_dict()
            )
        snapshot = replace(
            snapshot,
            input_endpoints=item_endpoints,
            fluid_endpoints=fluid_endpoints,
        )
        plan = GenericProductionCompiler(
            catalog,
            ProceduralPlanner(catalog),
        ).compile(
            GoalSpec(
                "half-tile-fluid",
                "Make electric engines",
                "Half-tile electric engines",
                1,
                "player",
                "nauvis",
                target_item="electric-engine-unit",
                target_rate=6,
                constraints={"require_input_endpoints": True},
            ),
            snapshot,
        )
        external = [
            action
            for action in plan.actions
            if action.payload.get("role") == "external-fluid-routing"
        ]

        self.assertTrue(external)
        self.assertEqual(
            {
                (
                    round(
                        action.payload["position"]["x"]
                        - math.floor(action.payload["position"]["x"]),
                        6,
                    ),
                    round(
                        action.payload["position"]["y"]
                        - math.floor(action.payload["position"]["y"]),
                        6,
                    ),
                )
                for action in external
            },
            {(0.5, 0.5)},
        )
        source = FluidEndpoint.from_dict(fluid_endpoints[0])
        self.assertIn(
            source.connection_position.to_dict(),
            [action.payload["position"] for action in external],
        )

    def test_two_fluid_manifolds_are_isolated(self):
        catalog, snapshot, goal = self._two_fluid_fixture(
            fluid_only=False
        )
        plan = GenericProductionCompiler(
            catalog,
            ProceduralPlanner(catalog),
        ).compile(goal, snapshot)
        fluid_flows = [
            flow
            for flow in plan.material_flows
            if flow.material_kind == "fluid"
        ]

        self.assertEqual(
            {flow.item for flow in fluid_flows},
            {"lubricant", "water"},
        )
        self.assertTrue(
            set(fluid_flows[0].action_ids).isdisjoint(
                fluid_flows[1].action_ids
            )
        )
        block = plan.production_blocks[0]
        self.assertEqual(
            len(
                [
                    value
                    for value in block.port_assignments
                    if value.get("material_kind") == "fluid"
                ]
            ),
            2,
        )

    def test_fluid_only_cell_uses_curated_template(self):
        catalog, snapshot, goal = self._two_fluid_fixture(
            fluid_only=True
        )
        plan = GenericProductionCompiler(
            catalog,
            ProceduralPlanner(catalog),
        ).compile(goal, snapshot)

        self.assertIn(
            "fluid-2-input-v1",
            {value.template_id for value in plan.layout_contract.instances},
        )
        self.assertEqual(plan.input_endpoints, ())
        self.assertEqual(
            {flow.item for flow in plan.material_flows},
            {"lubricant", "water"},
        )

    def test_same_fluid_endpoint_fan_in_is_recorded(self):
        catalog = PrototypeCatalog.from_dict(CATALOG)
        snapshot = self.snapshot()
        endpoints = (
            FluidEndpoint(
                "lubricant-west",
                "lubricant",
                45,
                30,
                Position(-40, 20),
                Direction.EAST,
                "player",
                "nauvis",
                1,
                connection_position=Position(-38, 20),
                connection_direction=Direction.EAST,
            ),
            FluidEndpoint(
                "lubricant-east",
                "lubricant",
                45,
                31,
                Position(-40, 28),
                Direction.EAST,
                "player",
                "nauvis",
                1,
                connection_position=Position(-38, 28),
                connection_direction=Direction.EAST,
            ),
        )
        snapshot = replace(
            snapshot,
            fluid_endpoints=[value.to_dict() for value in endpoints],
        )
        goal = GoalSpec(
            "fluid-fan-in",
            "Make electric engines",
            "Electric engines",
            1,
            "player",
            "nauvis",
            target_item="electric-engine-unit",
            target_rate=6,
            constraints={
                "require_input_endpoints": True,
                "planner_workers": 1,
            },
        )
        plan = GenericProductionCompiler(
            catalog,
            ProceduralPlanner(catalog),
        ).compile(goal, snapshot)
        fluid_flows = [
            flow
            for flow in plan.material_flows
            if flow.material_kind == "fluid"
        ]

        self.assertEqual(
            {flow.source_fluid_endpoint_id for flow in fluid_flows},
            {"lubricant-east", "lubricant-west"},
        )
        self.assertEqual(
            {flow.target_block_id for flow in fluid_flows},
            {"block-00-electric-engine-unit"},
        )

    def test_temperature_mechanics_are_rejected(self):
        catalog_payload = deepcopy(CATALOG)
        catalog_payload["recipes"][0]["ingredients"][2][
            "minimum_temperature"
        ] = 100
        catalog = PrototypeCatalog.from_dict(catalog_payload)

        with self.assertRaisesRegex(
            ValueError,
            "lubricant at 100 degrees or hotter.*unknown temperature",
        ):
            GenericProductionCompiler(
                catalog,
                ProceduralPlanner(catalog),
            ).graph(
                "electric-engine-unit",
                6,
                "nauvis",
                item_terminals={"engine-unit", "electronic-circuit"},
                fluid_terminals={"lubricant"},
            )

    def test_more_than_two_fluid_inputs_are_rejected(self):
        recipe = replace(
            PrototypeCatalog.from_dict(CATALOG).recipes[
                "electric-engine-unit"
            ],
            ingredients=(
                RecipeIngredient("water", 1, "fluid", fluidbox_index=1),
                RecipeIngredient("lubricant", 1, "fluid", fluidbox_index=2),
                RecipeIngredient("sulfuric-acid", 1, "fluid", fluidbox_index=3),
            ),
        )

        with self.assertRaisesRegex(ValueError, "at most two"):
            GenericProductionCompiler._require_generic_recipe(
                recipe,
                "electric-engine-unit",
            )

    def test_catalyst_graph_can_be_quoted_but_not_compiled(self):
        catalog_payload = deepcopy(CATALOG)
        catalog_payload["recipes"][0]["ingredients"][0][
            "catalyst_amount"
        ] = 1
        catalog = PrototypeCatalog.from_dict(catalog_payload)
        compiler = GenericProductionCompiler(
            catalog,
            ProceduralPlanner(catalog),
        )
        graph = compiler.graph(
            "electric-engine-unit",
            6,
            "nauvis",
            item_terminals={"engine-unit", "electronic-circuit"},
            fluid_terminals={"lubricant"},
        )
        self.assertEqual(graph.fluid_requirements, {"lubricant": 90})

        with self.assertRaisesRegex(ValueError, "catalyst mechanics"):
            compiler.compile(
                GoalSpec(
                    "catalyst-mixed",
                    "Make electric engines",
                    "Electric engines",
                    1,
                    "player",
                    "nauvis",
                    target_item="electric-engine-unit",
                    target_rate=6,
                    constraints={"require_input_endpoints": True},
                ),
                self.snapshot(),
            )

    def _two_fluid_fixture(self, *, fluid_only: bool):
        catalog_payload = deepcopy(CATALOG)
        catalog_payload["machines"][0]["fluidboxes"][0][
            "pipe_connections"
        ][0]["positions"] = [
            {"x": -1, "y": -2},
            {"x": 2, "y": -1},
            {"x": 1, "y": 2},
            {"x": -2, "y": 1},
        ]
        catalog_payload["machines"][0]["fluidboxes"].append(
            {
                "index": 2,
                "production_type": "input",
                "pipe_connections": [
                    {
                        "positions": [
                            {"x": 1, "y": -2},
                            {"x": 2, "y": 1},
                            {"x": -1, "y": 2},
                            {"x": -2, "y": -1},
                        ],
                        "direction": 0,
                    }
                ],
            }
        )
        ingredients = [] if fluid_only else [
            {"name": "iron-plate", "amount": 1, "type": "item"}
        ]
        ingredients.extend(
            (
                {
                    "name": "water",
                    "amount": 10,
                    "type": "fluid",
                    "fluidbox_index": 1,
                },
                {
                    "name": "lubricant",
                    "amount": 5,
                    "type": "fluid",
                    "fluidbox_index": 2,
                },
            )
        )
        catalog_payload["recipes"] = [
            {
                "name": "widget",
                "energy": 1,
                "categories": ["crafting-with-fluid"],
                "ingredients": ingredients,
                "products": [
                    {"name": "widget", "amount": 1, "type": "item"}
                ],
            }
        ]
        catalog = PrototypeCatalog.from_dict(catalog_payload)
        item_endpoints = []
        if not fluid_only:
            item_endpoints.append(
                InputEndpoint(
                    "iron-source",
                    "iron-plate",
                    120,
                    20,
                    Position(-40, -8),
                    Direction.EAST,
                    "player",
                    "nauvis",
                    1,
                ).to_dict()
            )
        fluid_endpoints = (
            FluidEndpoint(
                "water-source",
                "water",
                100,
                21,
                Position(-40, 20),
                Direction.EAST,
                "player",
                "nauvis",
                1,
                connection_position=Position(-38, 20),
                connection_direction=Direction.EAST,
            ),
            FluidEndpoint(
                "lubricant-source",
                "lubricant",
                100,
                22,
                Position(-40, 26),
                Direction.EAST,
                "player",
                "nauvis",
                1,
                connection_position=Position(-38, 26),
                connection_direction=Direction.EAST,
            ),
        )
        snapshot = replace(
            self.snapshot(),
            input_endpoints=item_endpoints,
            fluid_endpoints=[
                value.to_dict() for value in fluid_endpoints
            ],
        )
        goal = GoalSpec(
            "two-fluid-widget",
            "Make widgets",
            "Widgets",
            1,
            "player",
            "nauvis",
            target_item="widget",
            target_rate=1,
            constraints={
                "require_input_endpoints": not fluid_only,
                "planner_workers": 1,
            },
        )
        return catalog, snapshot, goal

    def test_capability_adapter_uses_fluid_aware_source_requirements(self):
        catalog = PrototypeCatalog.from_dict(CATALOG)
        planner = object.__new__(GenericProductionCapabilityPlanner)
        planner.snapshot = self.snapshot()
        planner.compiler = GenericProductionCompiler(
            catalog,
            ProceduralPlanner(catalog),
        )

        requirements = planner._item_source_requirements(
            "electric-engine-unit",
            6,
            {"engine-unit", "electronic-circuit"},
        )

        self.assertEqual(
            requirements,
            {"electronic-circuit": 12, "engine-unit": 6},
        )

    def test_eight_input_catalog_cell_uses_radial_ports(self):
        ingredients = [
            {"name": f"part-{index}", "amount": 1, "type": "item"}
            for index in range(1, 9)
        ]
        catalog_payload = {
            "recipes": [
                {
                    "name": "complex-machine",
                    "energy": 1,
                    "categories": ["crafting"],
                    "ingredients": ingredients,
                    "products": [
                        {
                            "name": "complex-machine",
                            "amount": 1,
                            "type": "item",
                        }
                    ],
                }
            ],
            "machines": CATALOG["machines"],
        }
        source_slots = (
            ((-1, -23), (-1, -22), (-1, -21), Direction.SOUTH),
            ((0, -23), (0, -22), (0, -21), Direction.SOUTH),
            ((1, -23), (1, -22), (1, -21), Direction.SOUTH),
            ((-1, 23), (-1, 22), (-1, 21), Direction.NORTH),
            ((0, 23), (0, 22), (0, 21), Direction.NORTH),
            ((1, 23), (1, 22), (1, 21), Direction.NORTH),
            ((-23, -1), (-22, -1), (-21, -1), Direction.EAST),
            ((-23, 0), (-22, 0), (-21, 0), Direction.EAST),
        )
        endpoints = []
        for index, ingredient in enumerate(ingredients):
            chest, inserter, belt, direction = source_slots[index]
            endpoints.append(
                InputEndpoint(
                    f"source-{index + 1}",
                    ingredient["name"],
                    120,
                    100 + index,
                    Position(*chest),
                    direction,
                    "player",
                    "nauvis",
                    1,
                    egress_direction=direction,
                    egress_inserter_position=Position(*inserter),
                    egress_belt_position=Position(*belt),
                ).to_dict()
            )
        snapshot = WorldSnapshot(
            tick=1,
            players=[
                PlayerSnapshot(
                    1,
                    "ted",
                    "player",
                    "nauvis",
                    Position(-16, 0),
                )
            ],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": 20, "y": 20},
                    }
                ]
            },
        )
        catalog = PrototypeCatalog.from_dict(catalog_payload)
        plan = GenericProductionCompiler(
            catalog,
            ProceduralPlanner(catalog),
        ).compile(
            GoalSpec(
                "complex-machine",
                "Make one complex machine per minute",
                "Complex machine",
                1,
                "player",
                "nauvis",
                target_item="complex-machine",
                target_rate=1,
                constraints={"require_input_endpoints": True},
            ),
            snapshot,
        )

        block = next(
            value
            for value in plan.production_blocks
            if value.recipe == "complex-machine"
        )
        self.assertEqual(len(block.port_assignments), 8)
        self.assertTrue(
            all(
                str(value.get("kind", "")).startswith("radial-")
                for value in block.port_assignments
            )
        )
        self.assertEqual(len(plan.material_flows), 8)

    def test_topology_validator_uses_live_source_ids(self):
        capabilities = CapabilitySnapshot(
            force="player",
            tick=1,
            fingerprint="cap-1",
            recipes=("electric-engine-unit",),
        )
        sketch = PlanSketch(
            "sketch",
            "mission",
            "stage",
            "Build electric engines",
            ("nauvis",),
            blocks=(
                {
                    "id": "engines",
                    "capability": "generic-production",
                    "objective": "Produce electric engines",
                    "recipe": "electric-engine-unit",
                    "target_item": "electric-engine-unit",
                    "target_rate_per_minute": 6,
                },
            ),
            flows=(
                {
                    "id": "lubricant-flow",
                    "material_kind": "fluid",
                    "material_name": "lubricant",
                    "source_id": "lubricant-source",
                    "target_id": "engines",
                    "rate_per_minute": 90,
                },
            ),
            capability_fingerprint="cap-1",
            sketch_schema=2,
        )
        issues = validate_generic_topology(
            sketch,
            capabilities,
            CATALOG,
            material_source_ids=(
                "engine-source",
                "circuit-source",
                "lubricant-source",
            ),
        )
        self.assertEqual(issues, ())

    def test_two_fluid_inputs_reserve_distinct_machine_legs(self):
        catalog_payload = {
            **CATALOG,
            "machines": [
                {
                    **CATALOG["machines"][0],
                    "fluidboxes": [
                        {
                            "index": 1,
                            "production_type": "input",
                            "pipe_connections": [
                                {
                                    "positions": [
                                        {"x": 0, "y": -2},
                                        {"x": 2, "y": 0},
                                        {"x": 0, "y": 2},
                                        {"x": -2, "y": 0},
                                    ],
                                    "direction": 0,
                                }
                            ],
                        },
                        {
                            "index": 2,
                            "production_type": "input",
                            "pipe_connections": [
                                {
                                    "positions": [
                                        {"x": 1, "y": -2},
                                        {"x": 2, "y": 1},
                                        {"x": -1, "y": 2},
                                        {"x": -2, "y": -1},
                                    ],
                                    "direction": 0,
                                }
                            ],
                        },
                    ],
                }
            ],
        }
        catalog = PrototypeCatalog.from_dict(catalog_payload)
        compiler = GenericProductionCompiler(
            catalog,
            ProceduralPlanner(catalog),
        )
        recipe = RecipeSpec(
            "dual-fluid-widget",
            1,
            "crafting-with-fluid",
            (
                RecipeIngredient("iron-plate", 1),
                RecipeIngredient(
                    "water",
                    10,
                    "fluid",
                    fluidbox_index=1,
                ),
                RecipeIngredient(
                    "lubricant",
                    5,
                    "fluid",
                    fluidbox_index=2,
                ),
            ),
            (RecipeProduct("widget", 1),),
        )
        machine = next(iter(catalog.machines.values()))
        graph = GenericProductionGraph(
            (
                ProductionNode(
                    recipe,
                    machine,
                    crafts_per_minute=1,
                    machine_count=1,
                ),
            ),
            {"iron-plate": 1},
            {"lubricant": 5, "water": 10},
        )
        plan = compiler.compile(
            GoalSpec(
                "orientation-base",
                "Make electric engines",
                "Orientation base",
                1,
                "player",
                "nauvis",
                11,
                "electric-engine-unit",
                6,
                constraints={"require_input_endpoints": True},
            ),
            self.snapshot(),
        )
        machine_action = next(
            action
            for action in plan.actions
            if action.payload.get("recipe") == "electric-engine-unit"
        )
        synthetic = replace(
            plan,
            actions=(
                replace(
                    machine_action,
                    payload={
                        **machine_action.payload,
                        "recipe": "dual-fluid-widget",
                    },
                    depends_on=(),
                ),
            ),
            work_packages=(),
            entity_previews=(
                {
                    "name": machine_action.payload["entity"],
                    "position": machine_action.payload["position"],
                    "recipe": "dual-fluid-widget",
                },
            ),
        )

        oriented = compiler._orient_fluid_machines(synthetic, graph)

        self.assertEqual(len(oriented.actions), 1)
        self.assertIn(
            int(oriented.actions[0].payload["direction"]),
            {
                int(Direction.NORTH),
                int(Direction.EAST),
                int(Direction.SOUTH),
                int(Direction.WEST),
            },
        )


if __name__ == "__main__":
    unittest.main()
