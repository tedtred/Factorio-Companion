import time
import unittest
from dataclasses import replace

from factorio_companion.copilot_models import GoalSpec, InputEndpoint
from factorio_companion.geometry_emitters import emit_machine_grid
from factorio_companion.geometry_templates import GeometryTemplateRegistry
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.compact import CompactSolidProductionCompiler
from factorio_companion.planning.compact.block_geometry import (
    decorate_solid_block as _decorate_solid_block,
)
from factorio_companion.planning.compact.contracts import (
    find_source_port as _source_port,
)
from factorio_companion.planning.compact.contracts import (
    reserved_endpoint_egress_tiles as _reserved_endpoint_egress_tiles,
)
from factorio_companion.planning.compact.site_routing import (
    compact_failure_scope as _compact_failure_scope,
)
from factorio_companion.planning.compact.site_routing import (
    endpoint_egress_direction as _endpoint_egress_direction,
)
from factorio_companion.planning.compact.site_routing import (
    select_solid_logistics as _select_solid_logistics,
)
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.planning.packages import (
    validate_action_dependencies as _validate_action_dependencies,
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
    def test_three_input_output_collector_connects_every_machine(self):
        entity_names = (
            "transport-belt",
            "underground-belt",
            "fast-inserter",
            "long-handed-inserter",
            "steel-chest",
            "medium-electric-pole",
            "assembling-machine-2",
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "engine-unit",
                        "energy": 10,
                        "categories": ["crafting"],
                        "ingredients": [
                            {"name": "steel-plate", "amount": 1},
                            {"name": "iron-gear-wheel", "amount": 1},
                            {"name": "pipe", "amount": 2},
                        ],
                        "products": [
                            {"name": "engine-unit", "amount": 1}
                        ],
                    }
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
                    }
                ],
                "items": [{"name": name} for name in entity_names],
                "entities": [
                    {
                        "name": name,
                        "item": name,
                        "type": (
                            "transport-belt"
                            if name == "transport-belt"
                            else "underground-belt"
                            if name == "underground-belt"
                            else "inserter"
                            if "inserter" in name
                            else "container"
                            if name == "steel-chest"
                            else "electric-pole"
                        ),
                    }
                    for name in entity_names
                    if name != "assembling-machine-2"
                ],
            }
        )
        logistics = _select_solid_logistics(
            catalog,
            requires_long_handed=True,
        )
        _instances, grid, _routes = emit_machine_grid(
            GeometryTemplateRegistry.load_default(),
            "solid-three-input-v1",
            "block-engine-unit",
            Position(0, 0),
            catalog,
            machine_count=2,
            machines_per_row=4,
            machine_spacing=5,
            row_spacing=16,
            block_id="block-engine-unit",
            recipe="engine-unit",
            machine_name="assembling-machine-2",
            substitutions={
                "input-inserter-1": logistics.inserter_name,
                "input-inserter-2": (
                    logistics.long_handed_inserter_name
                ),
                "input-inserter-3": logistics.inserter_name,
                "output-inserter": logistics.inserter_name,
                "output-buffer": logistics.chest_name,
                "power": logistics.pole_name,
            },
            port_bindings={
                "input-1": "pipe",
                "input-2": "steel-plate",
                "input-3": "iron-gear-wheel",
                "output": "engine-unit",
            },
            inserter_counts={
                "input-inserter-1": 1,
                "input-inserter-2": 1,
                "input-inserter-3": 1,
                "output-inserter": 1,
            },
        )
        decorated = _decorate_solid_block(
            grid,
            catalog,
            "block-engine-unit",
            "engine-unit",
            output_rate=6,
            has_downstream=True,
            logistics=logistics,
        )
        decorated.validate(catalog).require()

        buffers = {
            entity.id
            for entity in decorated.entities
            if entity.metadata.get("template_role") == "output-buffer"
        }
        egresses = [
            entity
            for entity in decorated.entities
            if entity.metadata.get("template_role")
            == "source-egress-inserter"
        ]
        self.assertEqual(len(buffers), 2)
        self.assertEqual(len(egresses), 2)
        self.assertEqual(
            {
                str(entity.metadata["depends_on"][0])
                for entity in egresses
            },
            buffers,
        )

        source = _source_port(decorated, "engine-unit")
        direction_offset = {
            int(Direction.NORTH): (0, -1),
            int(Direction.EAST): (1, 0),
            int(Direction.SOUTH): (0, 1),
            int(Direction.WEST): (-1, 0),
        }
        product_belts = {
            (
                round(entity.position.x),
                round(entity.position.y),
            ): entity
            for entity in decorated.entities
            if entity.name in {"transport-belt", "underground-belt"}
            and (
                entity.metadata.get("material_item") == "engine-unit"
                or entity.metadata.get("material_name") == "engine-unit"
            )
        }
        source_tile = (
            round(source.position.x),
            round(source.position.y),
        )
        for egress in egresses:
            drop = direction_offset[(int(egress.direction) + 8) % 16]
            current = (
                round(egress.position.x) + drop[0],
                round(egress.position.y) + drop[1],
            )
            visited = set()
            for _step in range(128):
                self.assertIn(current, product_belts)
                self.assertNotIn(current, visited)
                visited.add(current)
                belt = product_belts[current]
                offset = direction_offset[int(belt.direction)]
                if (
                    belt.name == "underground-belt"
                    and belt.belt_to_ground_type == "input"
                ):
                    exit_tile = next(
                        (
                            (
                                current[0] + offset[0] * distance,
                                current[1] + offset[1] * distance,
                            )
                            for distance in range(2, 6)
                            if (
                                current[0] + offset[0] * distance,
                                current[1] + offset[1] * distance,
                            )
                            in product_belts
                            and product_belts[
                                (
                                    current[0] + offset[0] * distance,
                                    current[1] + offset[1] * distance,
                                )
                            ].belt_to_ground_type
                            == "output"
                        ),
                        None,
                    )
                    self.assertIsNotNone(exit_tile)
                    current = exit_tile
                    continue
                following = (
                    current[0] + offset[0],
                    current[1] + offset[1],
                )
                if following == source_tile:
                    break
                current = following
            else:
                self.fail("output collector did not reach its source port")

    def test_compact_failures_distinguish_anchor_dependent_work(self):
        endpoints = {"iron-plate", "copper-plate"}

        self.assertEqual(
            _compact_failure_scope(
                "route bus-iron-plate-to-gears has no path",
                endpoints,
            ),
            "endpoint",
        )
        self.assertEqual(
            _compact_failure_scope(
                "compact core intersects live blockers",
                endpoints,
            ),
            "site",
        )
        self.assertEqual(
            _compact_failure_scope(
                "electric pole chain cannot reach power anchor",
                endpoints,
            ),
            "power",
        )
        self.assertEqual(
            _compact_failure_scope(
                "route bus-gears-to-inserters has no path",
                endpoints,
            ),
            "internal",
        )

    def test_managed_buffer_egress_continues_away_from_source(self):
        endpoint = InputEndpoint(
            "managed-iron",
            "iron-plate",
            60,
            10,
            Position(42.5, 14.5),
            Direction.NORTH,
            "player",
            "nauvis",
            1,
            source_mode="managed_output_buffer",
            source_entity="inserter",
            source_position=Position(42.5, 13.5),
            source_direction=Direction.NORTH,
        )

        self.assertEqual(
            _endpoint_egress_direction(endpoint),
            Direction.SOUTH,
        )
        self.assertEqual(
            _endpoint_egress_direction(
                replace(endpoint, egress_direction=Direction.WEST)
            ),
            Direction.WEST,
        )

    def test_unallocated_endpoint_reserves_its_full_egress_runway(self):
        endpoint = InputEndpoint(
            "future-iron",
            "iron-plate",
            40,
            10,
            Position(31.5, -15.5),
            Direction.NORTH,
            "player",
            "nauvis",
            1,
            egress_direction=Direction.SOUTH,
            egress_inserter_position=Position(31.5, -14.5),
            egress_belt_position=Position(31.5, -13.5),
        )

        self.assertEqual(
            _reserved_endpoint_egress_tiles(endpoint),
            {(31, y) for y in range(-15, -9)},
        )

    def _compile(
        self,
        workers,
        *,
        early_game=False,
        underground_available=False,
        target_rate=60,
    ):
        payload = CATALOG
        pole_name = "medium-electric-pole"
        if early_game:
            payload = {
                **CATALOG,
                "machines": [
                    {
                        **CATALOG["machines"][0],
                        "name": "assembling-machine-1",
                        "item": "assembling-machine-1",
                        "crafting_speed": 0.5,
                    }
                ],
                "items": [
                    {"name": name}
                    for name in (
                        "assembling-machine-1",
                        "inserter",
                        "iron-chest",
                        "long-handed-inserter",
                        "small-electric-pole",
                        "transport-belt",
                    )
                ],
                "entities": [
                    {
                        "name": "transport-belt",
                        "item": "transport-belt",
                        "type": "transport-belt",
                        "belt_speed": 0.03125,
                    },
                    {
                        "name": "inserter",
                        "item": "inserter",
                        "type": "inserter",
                    },
                    {
                        "name": "long-handed-inserter",
                        "item": "long-handed-inserter",
                        "type": "inserter",
                    },
                    {
                        "name": "iron-chest",
                        "item": "iron-chest",
                        "type": "container",
                    },
                    {
                        "name": "small-electric-pole",
                        "item": "small-electric-pole",
                        "type": "electric-pole",
                        "supply_area_distance": 2.5,
                        "max_wire_distance": 7.5,
                    },
                    {
                        "name": "fast-inserter",
                        "item": "fast-inserter",
                        "type": "inserter",
                        "available": False,
                    },
                    {
                        "name": "steel-chest",
                        "item": "steel-chest",
                        "type": "container",
                        "available": False,
                    },
                    {
                        "name": "medium-electric-pole",
                        "item": "medium-electric-pole",
                        "type": "electric-pole",
                        "available": False,
                    },
                ],
            }
            pole_name = "small-electric-pole"
            if underground_available:
                payload["items"].append({"name": "underground-belt"})
                payload["entities"].append(
                    {
                        "name": "underground-belt",
                        "item": "underground-belt",
                        "type": "underground-belt",
                    }
                )
        catalog = PrototypeCatalog.from_dict(payload)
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
            target_rate,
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
                        "name": pole_name,
                        "position": {"x": -5, "y": -5},
                    }
                ]
            },
        )
        terminals = {endpoint.item for endpoint in endpoints}
        allocations = planner._allocate_inputs(
            endpoints,
            planner.external_requirements(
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
        self.assertEqual(plan.revision_schema, 6)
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
        endpoint_belts = {
            action.payload["source_endpoint_id"]: action
            for action in plan.actions
            if action.payload.get("template_role")
            == "endpoint-egress-belt"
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
            belt = Position.from_dict(
                endpoint_belts[
                    action.payload["source_endpoint_id"]
                ].payload["position"]
            )
            self.assertGreater(position.x, source.x)
            self.assertGreater(belt.x, position.x)
            self.assertEqual(action.payload["direction"], Direction.WEST)
            self.assertEqual(
                endpoint_belts[
                    action.payload["source_endpoint_id"]
                ].payload["direction"],
                Direction.EAST,
            )

    def test_early_game_catalog_uses_only_unlocked_logistics(self):
        plan = self._compile(1, early_game=True, target_rate=24)
        entities = {
            str(action.payload.get("entity", ""))
            for action in plan.actions
            if action.type == "build"
        }

        self.assertIn("inserter", entities)
        self.assertIn("small-electric-pole", entities)
        self.assertIn("iron-chest", entities)
        self.assertNotIn("fast-inserter", entities)
        self.assertNotIn("medium-electric-pole", entities)
        self.assertNotIn("steel-chest", entities)
        self.assertNotIn("underground-belt", entities)
        self.assertGreaterEqual(plan.required_items.get("inserter", 0), 1)

    def test_post_logistics_expansion_uses_refreshed_catalog(self):
        plan = self._compile(
            1,
            early_game=True,
            underground_available=True,
            target_rate=36,
        )
        entities = {
            str(action.payload.get("entity", ""))
            for action in plan.actions
            if action.type == "build"
        }

        self.assertIn("underground-belt", entities)
        self.assertIn("inserter", entities)
        self.assertNotIn("fast-inserter", entities)

    def test_early_game_60_spm_uses_independent_final_rows_in_one_cell(self):
        started = time.monotonic()
        plan = self._compile(
            4,
            early_game=True,
            underground_available=True,
            target_rate=60,
        )
        science_blocks = [
            block
            for block in plan.production_blocks
            if block.recipe == "automation-science-pack"
        ]
        core = plan.layout_contract.production_core_bounds
        output_buffers = [
            action
            for action in plan.actions
            if action.payload.get("template_role") == "output-buffer"
            and action.payload.get("block_id")
            == "block-01-automation-science-pack"
        ]
        actions = {action.id: action for action in plan.actions}

        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(len(science_blocks), 1)
        self.assertEqual(science_blocks[0].machine_count, 10)
        self.assertEqual(
            science_blocks[0].output_rates["automation-science-pack"],
            60,
        )
        self.assertEqual(len(output_buffers), 2)
        for output in output_buffers:
            collector = next(
                actions[action_id]
                for action_id in output.depends_on
                if actions[action_id].payload.get("template_role")
                == "managed-output-inserter"
            )
            output_position = Position.from_dict(output.payload["position"])
            collector_position = Position.from_dict(
                collector.payload["position"]
            )
            pickup_direction = {
                (1, 0): Direction.WEST,
                (-1, 0): Direction.EAST,
                (0, 1): Direction.NORTH,
                (0, -1): Direction.SOUTH,
            }[
                (
                    round(output_position.x - collector_position.x),
                    round(output_position.y - collector_position.y),
                )
            ]
            self.assertEqual(
                collector.payload["direction"],
                pickup_direction,
            )
        self.assertLessEqual(core["right"] - core["left"], 32)
        self.assertLessEqual(core["bottom"] - core["top"], 32)

    def test_final_output_buffer_has_a_clear_six_tile_runway(self):
        plan = self._compile(
            1,
            early_game=True,
            underground_available=True,
            target_rate=20,
        )
        actions = {action.id: action for action in plan.actions}
        output = next(
            action
            for action in plan.actions
            if action.payload.get("template_role") == "output-buffer"
            and action.payload.get("block_id", "").endswith(
                "automation-science-pack"
            )
        )
        collector = next(
            actions[action_id]
            for action_id in output.depends_on
            if actions[action_id].payload.get("template_role")
            == "managed-output-inserter"
        )
        output_position = Position.from_dict(output.payload["position"])
        collector_position = Position.from_dict(
            collector.payload["position"]
        )
        delta_x = round(output_position.x - collector_position.x)
        delta_y = round(output_position.y - collector_position.y)
        runway = {
            (
                round(output_position.x + delta_x * distance, 3),
                round(output_position.y + delta_y * distance, 3),
            )
            for distance in range(1, 7)
        }
        occupied_centers = {
            (
                round(Position.from_dict(action.payload["position"]).x, 3),
                round(Position.from_dict(action.payload["position"]).y, 3),
            )
            for action in plan.actions
            if action.type == "build"
            and action.id not in {output.id, collector.id}
        }

        self.assertTrue(runway.isdisjoint(occupied_centers))


if __name__ == "__main__":
    unittest.main()
