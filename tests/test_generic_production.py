import unittest
from dataclasses import replace

from factorio_companion.copilot_models import (
    CapabilitySnapshot,
    FluidEndpoint,
    GoalSpec,
    InputEndpoint,
    PlanSketch,
)
from factorio_companion.generic_production import (
    GenericProductionGraph,
    GenericProductionCompiler,
    validate_generic_topology,
)
from factorio_companion.mission_engine import GenericProductionCapabilityPlanner
from factorio_companion.models import (
    Direction,
    PlayerSnapshot,
    Position,
    WorldSnapshot,
)
from factorio_companion.procedural_planner import (
    MachineSpec,
    ProductionNode,
    ProceduralPlanner,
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

        first = compiler.compile(goal, self.snapshot())
        second = compiler.compile(goal, self.snapshot())
        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertEqual(first.planner_version, "generic-production-v1")
        self.assertEqual(first.revision_schema, 5)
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
                ),
            ),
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
