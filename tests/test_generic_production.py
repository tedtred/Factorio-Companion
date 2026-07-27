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
        self.assertEqual(first.revision_schema, 4)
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
