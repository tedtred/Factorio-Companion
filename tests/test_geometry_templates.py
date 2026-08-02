from __future__ import annotations

import math
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path

from factorio_companion.blueprint_ir import (
    AABB,
    BlueprintPort,
    NativeBlueprintCodec,
)
from factorio_companion.copilot_models import GoalSpec, PlanRevision
from factorio_companion.factory_architecture import (
    default_module_templates,
)
from factorio_companion.geometry_templates import (
    BlueprintActionCompiler,
    GeometryTemplateError,
    GeometryTemplateRegistry,
    combine_template_instances,
    make_layout_contract,
)
from factorio_companion.geometry_emitters import (
    emit_machine_row,
    emit_pole_chain,
    emit_port_connection,
    emit_resource_patch_miners,
)
from factorio_companion.models import Position
from factorio_companion.procedural_planner import PrototypeCatalog


ROOT = Path(__file__).resolve().parents[1]


def catalog() -> PrototypeCatalog:
    return PrototypeCatalog.from_dict(
        {
            "items": [
                {"name": name, "stack_size": 100}
                for name in (
                    "assembling-machine-1",
                    "transport-belt",
                    "inserter",
                    "long-handed-inserter",
                    "small-electric-pole",
                    "fast-transport-belt",
                    "electric-mining-drill",
                    "boiler",
                    "burner-inserter",
                    "pipe",
                    "steam-engine",
                    "wooden-chest",
                )
            ],
            "recipes": [
                {
                    "name": "iron-gear-wheel",
                    "enabled": True,
                    "category": "crafting",
                    "energy": 0.5,
                    "ingredients": [
                        {"name": "iron-plate", "amount": 2}
                    ],
                    "products": [
                        {"name": "iron-gear-wheel", "amount": 1}
                    ],
                },
                {
                    "name": "locked-recipe",
                    "enabled": False,
                    "category": "crafting",
                    "energy": 1,
                    "ingredients": [
                        {"name": "iron-plate", "amount": 1}
                    ],
                    "products": [{"name": "locked", "amount": 1}],
                },
            ],
            "machines": [
                {
                    "name": "assembling-machine-1",
                    "item": "assembling-machine-1",
                    "available": True,
                    "categories": ["crafting"],
                    "crafting_speed": 0.5,
                    "collision_box": {
                        "left_top": {"x": -1.4, "y": -1.4},
                        "right_bottom": {"x": 1.4, "y": 1.4},
                    },
                }
            ],
            "entities": [
                {
                    "name": name,
                    "item": name,
                    "type": entity_type,
                    "available": True,
                    "collision_box": {
                        "left_top": {"x": -0.4, "y": -0.4},
                        "right_bottom": {"x": 0.4, "y": 0.4},
                    },
                }
                for name, entity_type in (
                    ("transport-belt", "transport-belt"),
                    ("fast-transport-belt", "transport-belt"),
                    ("inserter", "inserter"),
                    ("long-handed-inserter", "inserter"),
                    ("small-electric-pole", "electric-pole"),
                    ("electric-mining-drill", "mining-drill"),
                    ("burner-inserter", "inserter"),
                    ("pipe", "pipe"),
                    ("wooden-chest", "container"),
                )
            ]
            + [
                {
                    "name": "boiler",
                    "item": "boiler",
                    "type": "boiler",
                    "available": True,
                    "collision_box": {
                        "left_top": {"x": -1.4, "y": -0.9},
                        "right_bottom": {"x": 1.4, "y": 0.9},
                    },
                },
                {
                    "name": "steam-engine",
                    "item": "steam-engine",
                    "type": "generator",
                    "available": True,
                    "collision_box": {
                        "left_top": {"x": -1.4, "y": -2.4},
                        "right_bottom": {"x": 1.4, "y": 2.4},
                    },
                },
            ],
        }
    )


def goal() -> GoalSpec:
    return GoalSpec(
        id="goal-compact-template",
        text="Build a compact gear cell.",
        title="Compact gear cell",
        player_index=1,
        force="player",
        surface="nauvis",
    )


class GeometryTemplateManifestTests(unittest.TestCase):
    def test_checked_in_manifest_is_current_and_self_authenticating(self):
        subprocess.run(
            [
                sys.executable,
                "scripts/build_geometry_template_manifest.py",
                "--check",
            ],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        registry = GeometryTemplateRegistry.load_default()

        self.assertEqual(registry.manifest_hash, registry.computed_manifest_hash)
        self.assertEqual(
            set(registry.specs),
            {
                "solid-one-input-v1",
                "solid-two-input-v1",
                "solid-three-input-v1",
                "fluid-1-input-v1",
                "fluid-2-input-v1",
                "furnace-row-v1",
                "steam-one-boiler-two-engine-v1",
                "steam-two-boiler-four-engine-v1",
                "starter-depot-v1",
            },
        )

    def test_every_owned_blueprint_string_round_trips(self):
        registry = GeometryTemplateRegistry.load_default()
        codec = NativeBlueprintCodec()

        for spec in registry.specs.values():
            with self.subTest(template=spec.id):
                decoded = codec.decode(spec.blueprint_string)
                self.assertEqual(
                    decoded["blueprint"]["item"],
                    "blueprint",
                )
                self.assertGreater(
                    len(decoded["blueprint"]["entities"]),
                    0,
                )

    def test_starter_steam_pole_is_centered_between_both_engines(self):
        registry = GeometryTemplateRegistry.load_default()
        spec = registry.get("steam-one-boiler-two-engine-v1")
        entities = NativeBlueprintCodec().decode(
            spec.blueprint_string
        )["blueprint"]["entities"]
        pole = next(
            value
            for value in entities
            if value["name"] == "small-electric-pole"
        )
        engines = [
            value for value in entities if value["name"] == "steam-engine"
        ]

        self.assertEqual(pole["position"], {"x": 4, "y": 0})
        self.assertEqual(
            {
                (
                    abs(value["position"]["x"] - pole["position"]["x"]),
                    abs(value["position"]["y"] - pole["position"]["y"]),
                )
                for value in engines
            },
            {(2, 3)},
        )

    def test_rotated_starter_steam_header_reaches_both_engines(self):
        registry = GeometryTemplateRegistry.load_default()

        _, ir = registry.instantiate(
            "steam-one-boiler-two-engine-v1",
            "steam",
            Position(0, 0),
            catalog(),
            rotation=1,
        )

        steam_pipes = {
            value.position
            for value in ir.entities
            if value.name == "pipe"
            and value.metadata.get("template_role") == "steam"
        }
        self.assertTrue(
            {
                Position(x, 3)
                for x in (-3, -2, -1, 0, 1, 2, 3)
            }.issubset(steam_pipes)
        )

    def test_starter_steam_water_lane_matches_boiler_orientation(self):
        registry = GeometryTemplateRegistry.load_default()
        spec = registry.get("steam-one-boiler-two-engine-v1")
        entities = NativeBlueprintCodec().decode(
            spec.blueprint_string
        )["blueprint"]["entities"]
        boiler = next(
            value for value in entities if value["name"] == "boiler"
        )
        water_pipes = {
            (value["position"]["x"], value["position"]["y"])
            for value in entities
            if spec.entity_roles.get(
                str(value["entity_number"])
            )
            == "water-input"
        }
        water_port = next(
            value for value in spec.ports if value["id"] == "water-input"
        )

        self.assertEqual(boiler["position"], {"x": 0.5, "y": 0})
        self.assertEqual(water_pipes, {(0, 2), (0, 3)})
        self.assertEqual(water_port["position"], {"x": 0, "y": 4})

    def test_starter_steam_has_a_persistent_fuel_buffer(self):
        registry = GeometryTemplateRegistry.load_default()

        _, ir = registry.instantiate(
            "steam-one-boiler-two-engine-v1",
            "steam",
            Position(0, 0),
            catalog(),
            rotation=1,
        )

        by_role = {
            value.metadata.get("template_role"): value
            for value in ir.entities
            if value.metadata.get("template_role")
            in {
                "fuel-buffer",
                "fuel-loader",
                "fuel-inserter",
            }
        }
        fuel_belts = {
            value.position
            for value in ir.entities
            if value.metadata.get("template_role") == "fuel-belt"
        }
        self.assertEqual(
            by_role["fuel-buffer"].position,
            Position(3, -5),
        )
        self.assertEqual(
            by_role["fuel-loader"].position,
            Position(3, -4),
        )
        self.assertEqual(by_role["fuel-loader"].direction, 0)
        self.assertEqual(by_role["fuel-inserter"].direction, 4)
        self.assertIn(Position(3, -3), fuel_belts)

    def test_extended_steam_template_doubles_power_without_mixing_fluids(self):
        registry = GeometryTemplateRegistry.load_default()

        _, ir = registry.instantiate(
            "steam-two-boiler-four-engine-v1",
            "extended-steam",
            Position(0, 0),
            catalog(),
        )

        self.assertEqual(
            sum(value.name == "boiler" for value in ir.entities),
            2,
        )
        self.assertEqual(
            sum(value.name == "steam-engine" for value in ir.entities),
            4,
        )
        self.assertEqual(
            sum(
                value.metadata.get("template_role")
                in {"fuel-buffer", "fuel-reserve"}
                for value in ir.entities
            ),
            2,
        )
        self.assertEqual(
            {
                value.metadata.get("template_role")
                for value in ir.entities
                if value.name == "wooden-chest"
            },
            {"fuel-buffer", "fuel-reserve"},
        )
        water = {
            (
                math.floor(value.position.x),
                math.floor(value.position.y),
            )
            for value in ir.entities
            if value.metadata.get("template_role") == "water-input"
        }
        steam = {
            (
                math.floor(value.position.x),
                math.floor(value.position.y),
            )
            for value in ir.entities
            if value.metadata.get("template_role") == "steam"
        }
        self.assertTrue(water)
        self.assertTrue(steam)
        self.assertFalse(water & steam)
        self.assertFalse(
            any(
                abs(water_x - steam_x) + abs(water_y - steam_y) == 1
                for water_x, water_y in water
                for steam_x, steam_y in steam
            )
        )

    def test_architecture_templates_reference_compact_geometry(self):
        templates = {
            value.capability: value
            for value in default_module_templates()
        }

        self.assertEqual(
            templates["smelting"].geometry_template_ids,
            ("furnace-row-v1",),
        )
        self.assertIn(
            "solid-two-input-v1",
            templates["production"].geometry_template_ids,
        )
        self.assertEqual(
            templates["power"].geometry_template_ids,
            ("steam-one-boiler-two-engine-v1",),
        )


class GeometryTemplateRuntimeTests(unittest.TestCase):
    def test_rotation_preserves_rectangular_steam_footprints(self):
        registry = GeometryTemplateRegistry.load_default()

        _, ir = registry.instantiate(
            "steam-one-boiler-two-engine-v1",
            "steam",
            Position(0, 0),
            catalog(),
            rotation=1,
        )

        boiler = next(value for value in ir.entities if value.name == "boiler")
        engines = [
            value for value in ir.entities if value.name == "steam-engine"
        ]
        self.assertEqual(boiler.position, Position(0, 0.5))
        self.assertEqual((boiler.width, boiler.height), (3, 2))
        self.assertTrue(
            all(
                (value.width, value.height) == (3, 5)
                for value in engines
            )
        )

    def test_instantiation_binds_recipe_materials_and_rotation(self):
        registry = GeometryTemplateRegistry.load_default()

        instance, ir = registry.instantiate(
            "solid-one-input-v1",
            "gear-cell-1",
            Position(10, 20),
            catalog(),
            rotation=1,
            block_id="gear-block",
            recipe="iron-gear-wheel",
            substitutions={"input-belt-1": "fast-transport-belt"},
            port_bindings={
                "input-1": "iron-plate",
                "output": "iron-gear-wheel",
            },
            capability_fingerprint="capability-test",
        )

        self.assertEqual(instance.rotation, 1)
        self.assertEqual(instance.block_id, "gear-block")
        self.assertTrue(
            all(value.id.startswith("gear-cell-1:") for value in ir.entities)
        )
        machine = next(
            value
            for value in ir.entities
            if value.metadata.get("template_role") == "machine"
        )
        self.assertEqual(machine.recipe, "iron-gear-wheel")
        self.assertEqual(machine.direction, 0)
        inserters = {
            value.metadata.get("template_role"): value
            for value in ir.entities
            if value.entity_type == "inserter"
        }
        self.assertEqual(inserters["input-inserter-1"].direction, 4)
        self.assertEqual(inserters["output-inserter"].direction, 4)
        input_belts = [
            value
            for value in ir.entities
            if value.metadata.get("template_role") == "input-belt-1"
        ]
        self.assertTrue(input_belts)
        self.assertEqual(
            {value.name for value in input_belts},
            {"fast-transport-belt"},
        )
        ports = {value.id: value for value in ir.ports}
        self.assertEqual(
            ports["gear-cell-1:input-1"].material_name,
            "iron-plate",
        )
        self.assertEqual(ir.capability_fingerprint, "capability-test")

    def test_locked_recipe_is_rejected_before_compilation(self):
        registry = GeometryTemplateRegistry.load_default()

        with self.assertRaisesRegex(
            GeometryTemplateError,
            "unavailable recipe",
        ):
            registry.instantiate(
                "solid-one-input-v1",
                "locked-cell",
                Position(0, 0),
                catalog(),
                recipe="locked-recipe",
            )

    def test_instances_combine_without_coordinate_reinterpretation(self):
        registry = GeometryTemplateRegistry.load_default()
        first_instance, first = registry.instantiate(
            "solid-one-input-v1",
            "left",
            Position(0, 0),
            catalog(),
            recipe="iron-gear-wheel",
        )
        second_instance, second = registry.instantiate(
            "solid-one-input-v1",
            "right",
            Position(20, 0),
            catalog(),
            recipe="iron-gear-wheel",
        )

        combined = combine_template_instances(
            "two cells",
            (first, second),
            capability_fingerprint="capability-test",
        )

        self.assertEqual(
            len(combined.entities),
            len(first.entities) + len(second.entities),
        )
        self.assertNotEqual(first_instance.bounds, second_instance.bounds)
        self.assertTrue(combined.validate(catalog()).valid)

    def test_ir_to_action_compiler_binds_layout_contract(self):
        registry = GeometryTemplateRegistry.load_default()
        instance, ir = registry.instantiate(
            "solid-one-input-v1",
            "gear-cell",
            Position(0, 0),
            catalog(),
            block_id="gear-block",
            recipe="iron-gear-wheel",
        )
        contract = make_layout_contract(
            ir,
            registry,
            (instance,),
            capability_fingerprint="capability-test",
            world_profile_fingerprint="world-test",
            site_context={"surface": "nauvis", "blockers": []},
            seed=424242,
            catalog=catalog(),
        )

        plan = BlueprintActionCompiler().compile(
            ir,
            goal(),
            catalog(),
            contract,
            package_count=1,
        )
        restored = PlanRevision.from_dict(plan.to_dict())

        self.assertEqual(plan.revision_schema, 6)
        self.assertEqual(plan.planner_version, "blueprint-modular-v1")
        self.assertEqual(plan.layout_contract, contract)
        self.assertEqual(plan.revision_hash, restored.revision_hash)
        self.assertTrue(plan.actions)
        self.assertTrue(plan.work_packages)
        self.assertTrue(
            all(
                contract.fingerprint in action.idempotency_key
                for action in plan.actions
            )
        )

    def test_layout_contract_changes_schema_six_hash(self):
        registry = GeometryTemplateRegistry.load_default()
        instance, ir = registry.instantiate(
            "solid-one-input-v1",
            "gear-cell",
            Position(0, 0),
            catalog(),
            recipe="iron-gear-wheel",
        )
        contract = make_layout_contract(
            ir,
            registry,
            (instance,),
            seed=7,
        )
        plan = PlanRevision(
            plan_id="schema-six-plan",
            revision=1,
            goal=goal(),
            title="Legacy",
            summary="Schema six.",
            actions=(),
        )

        self.assertNotEqual(
            plan.revision_hash,
            replace(plan, layout_contract=contract).revision_hash,
        )


class ParametricGeometryEmitterTests(unittest.TestCase):
    def test_machine_row_scales_template_and_stitches_belt_lanes(self):
        registry = GeometryTemplateRegistry.load_default()

        instances, ir = emit_machine_row(
            registry,
            "solid-one-input-v1",
            "gear-row",
            Position(0, 0),
            catalog(),
            machine_count=3,
            machine_spacing=7,
            block_id="gear-block",
            recipe="iron-gear-wheel",
        )

        machines = [
            value
            for value in ir.entities
            if value.metadata.get("template_role") == "machine"
        ]
        output_belts = {
            (int(value.position.x), int(value.position.y))
            for value in ir.entities
            if value.metadata.get("template_role") == "output-belt"
        }
        self.assertEqual(len(instances), 3)
        self.assertEqual(len(machines), 3)
        self.assertIn((5, 3), output_belts)
        self.assertIn((12, 3), output_belts)
        self.assertTrue(ir.validate(catalog()).valid)

    def test_port_route_is_bounded_deterministic_and_avoids_obstacles(self):
        source = BlueprintPort(
            "source",
            "item",
            "output",
            Position(0, 0),
            4,
            900,
            "iron-plate",
        )
        target = BlueprintPort(
            "target",
            "item",
            "input",
            Position(6, 0),
            12,
            900,
            "iron-plate",
        )

        first = emit_port_connection(
            "iron-route",
            source,
            target,
            entity_name="transport-belt",
            entity_type="transport-belt",
            blocked_tiles={(2, 0), (3, 0), (4, 0)},
        )
        second = emit_port_connection(
            "iron-route",
            source,
            target,
            entity_name="transport-belt",
            entity_type="transport-belt",
            blocked_tiles={(2, 0), (3, 0), (4, 0)},
        )
        positions = {
            (int(value.position.x), int(value.position.y))
            for value in first.entities
        }

        self.assertEqual(first.fingerprint, second.fingerprint)
        self.assertFalse(positions & {(2, 0), (3, 0), (4, 0)})
        self.assertLessEqual(len(first.entities) - 1, 21)
        self.assertEqual(first.entities[0].direction, source.facing)
        self.assertEqual(
            first.entities[-1].direction,
            (target.facing + 8) % 16,
        )

    def test_underground_port_route_respects_endpoint_facings(self):
        source = BlueprintPort(
            "source",
            "item",
            "output",
            Position(0, 0),
            4,
            900,
            "iron-plate",
        )
        target = BlueprintPort(
            "target",
            "item",
            "input",
            Position(6, 0),
            12,
            900,
            "iron-plate",
        )

        route = emit_port_connection(
            "underground-facing-route",
            source,
            target,
            entity_name="transport-belt",
            entity_type="transport-belt",
            blocked_tiles={(2, 0), (3, 0), (4, 0)},
            maximum_tiles=6,
            allow_underground=True,
        )

        self.assertTrue(
            any(value.name == "underground-belt" for value in route.entities)
        )
        self.assertEqual(route.entities[0].direction, source.facing)
        self.assertEqual(
            route.entities[-1].direction,
            (target.facing + 8) % 16,
        )

    def test_port_route_uses_the_declared_source_and_target_approaches(self):
        source = BlueprintPort(
            "source",
            "item",
            "output",
            Position(0, 0),
            0,
            900,
            "iron-plate",
        )
        target = BlueprintPort(
            "target",
            "item",
            "input",
            Position(5, 0),
            4,
            900,
            "iron-plate",
        )

        route = emit_port_connection(
            "facing-route",
            source,
            target,
            entity_name="transport-belt",
            entity_type="transport-belt",
        )
        positions = [
            (int(value.position.x), int(value.position.y))
            for value in route.entities
        ]

        self.assertEqual(positions[1], (0, -1))
        self.assertEqual(positions[-2], (6, 0))
        self.assertEqual(route.entities[0].direction, source.facing)
        self.assertEqual(
            route.entities[-1].direction,
            (target.facing + 8) % 16,
        )

    def test_resource_patch_emitter_uses_observed_tiles_and_blockers(self):
        live_catalog = catalog()
        live_catalog.entities["electric-mining-drill"] = replace(
            live_catalog.entities["electric-mining-drill"],
            width=3,
            height=3,
            mining_speed=0.5,
        )

        ir = emit_resource_patch_miners(
            "iron-patch",
            "iron-ore",
            (
                Position(x, y)
                for y in range(0, 6)
                for x in range(0, 12)
            ),
            live_catalog,
            drill_name="electric-mining-drill",
            maximum_drills=4,
            blockers=(AABB(-1.5, -1.5, 1.5, 1.5),),
        )

        self.assertGreaterEqual(len(ir.entities), 2)
        self.assertLessEqual(len(ir.entities), 4)
        self.assertTrue(
            all(
                value.metadata["resource"] == "iron-ore"
                for value in ir.entities
            )
        )
        self.assertTrue(ir.validate(live_catalog).valid)

    def test_pole_chain_respects_live_wire_distance(self):
        live_catalog = catalog()
        live_catalog.entities["small-electric-pole"] = replace(
            live_catalog.entities["small-electric-pole"],
            max_wire_distance=7.5,
        )

        ir = emit_pole_chain(
            "starter-power",
            Position(0, 0),
            Position(20, 0),
            live_catalog,
            pole_name="small-electric-pole",
        )

        previous = Position(0, 0)
        for pole in ir.entities:
            distance = abs(pole.position.x - previous.x)
            self.assertLessEqual(distance, 7.5)
            previous = pole.position
        self.assertEqual(ir.entities[-1].position, Position(20, 0))


if __name__ == "__main__":
    unittest.main()
