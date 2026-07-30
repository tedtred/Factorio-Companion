import time
import unittest

from factorio_companion.compact_production import (
    CompactSolidProductionCompiler,
)
from factorio_companion.copilot_models import GoalSpec, InputEndpoint
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.procedural_planner import (
    ProceduralPlanner,
    PrototypeCatalog,
    _validate_action_dependencies,
    _validate_dedicated_belt_connections,
    _validate_material_flows,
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
            "products": [
                {"name": "automation-science-pack", "amount": 1}
            ],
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


class CompactProductionTests(unittest.TestCase):
    def _compile(self, workers):
        catalog = PrototypeCatalog.from_dict(CATALOG)
        planner = ProceduralPlanner(catalog)
        endpoints = (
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
            ),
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
            ),
        )
        goal = GoalSpec(
            "compact-red",
            "make 60 automation science per minute",
            "Compact automation science",
            1,
            "player",
            "nauvis",
            9,
            "automation-science-pack",
            60,
            constraints={
                "require_input_endpoints": True,
                "seed": 424242,
            },
        )
        snapshot = WorldSnapshot(
            1,
            [],
            input_endpoints=tuple(
                endpoint.to_dict() for endpoint in endpoints
            ),
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -5, "y": -5},
                    }
                ]
            },
        )
        terminals = {endpoint.item for endpoint in endpoints}
        allocations = planner._allocate_inputs(
            endpoints,
            planner._external_requirements(
                catalog,
                goal.target_item,
                goal.target_rate,
                terminal_items=terminals,
            ),
        )
        nodes = planner._production_graph(
            catalog,
            goal.target_item,
            goal.target_rate,
            goal.surface,
            terminal_items=terminals,
        )
        power = sum(
            node.machine_count * node.machine.energy_usage_kw
            for node in nodes
        )
        return CompactSolidProductionCompiler().compile(
            goal,
            snapshot,
            catalog,
            nodes,
            endpoints,
            allocations,
            Position(16, 0),
            1,
            verification_targets=planner._verification_targets(
                goal.target_item,
                goal.target_rate,
                nodes,
            ),
            risk=planner._assess_risk(
                goal,
                [(node, Position(16, 0), 0) for node in nodes],
                power,
            ),
            planner_workers=workers,
        )

    def test_serial_and_four_process_compilation_are_identical(self):
        serial = self._compile(1)
        parallel = self._compile(4)

        self.assertEqual(serial.to_dict(), parallel.to_dict())

    def test_red_core_is_compact_valid_and_bounded(self):
        started = time.monotonic()
        plan = self._compile(1)
        elapsed = time.monotonic() - started
        core = plan.layout_contract.production_core_bounds

        self.assertLess(elapsed, 10)
        self.assertLessEqual(core["right"] - core["left"], 32)
        self.assertLessEqual(core["bottom"] - core["top"], 32)
        self.assertEqual(plan.revision_schema, 5)
        self.assertEqual(plan.planner_version, "blueprint-modular-v1")
        self.assertTrue(
            any(
                action.payload.get("entity") == "underground-belt"
                for action in plan.actions
            )
        )
        _validate_action_dependencies(plan.actions)
        _validate_material_flows(plan.actions, plan.material_flows)
        _validate_dedicated_belt_connections(plan.actions)

    def test_endpoint_inserters_drop_away_from_source_chests(self):
        plan = self._compile(1)
        endpoint_positions = {
            endpoint.id: endpoint.position
            for endpoint in plan.input_endpoints
        }
        endpoint_actions = [
            action
            for action in plan.actions
            if action.payload.get("template_role")
            == "endpoint-egress-inserter"
        ]

        self.assertEqual(len(endpoint_actions), 2)
        for action in endpoint_actions:
            source = endpoint_positions[
                action.payload["source_endpoint_id"]
            ]
            position = Position.from_dict(action.payload["position"])
            self.assertGreater(position.x, source.x)
            self.assertEqual(action.payload["direction"], Direction.EAST)


if __name__ == "__main__":
    unittest.main()
