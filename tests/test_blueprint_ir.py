from __future__ import annotations

import unittest
from dataclasses import replace

from factorio_companion.blueprint_ir import (
    AABB,
    BlueprintBackendError,
    BlueprintEntity,
    BlueprintIR,
    BlueprintPort,
    BlueprintTemplate,
    DeterministicTemplateCache,
    DraftsmanBlueprintAdapter,
    NativeBlueprintCodec,
    PlanBlueprintCompiler,
    SparseSpatialIndex,
)
from factorio_companion.copilot_models import (
    GoalSpec,
    PlanAction,
    PlanRevision,
)
from factorio_companion.models import Position
from factorio_companion.procedural_planner import PrototypeCatalog


def catalog() -> PrototypeCatalog:
    return PrototypeCatalog.from_dict(
        {
            "items": [
                {"name": "assembling-machine-1", "stack_size": 50},
                {"name": "transport-belt", "stack_size": 100},
            ],
            "recipes": [
                {
                    "name": "iron-gear-wheel",
                    "enabled": True,
                    "category": "crafting",
                    "energy": 0.5,
                    "ingredients": [{"name": "iron-plate", "amount": 2}],
                    "products": [
                        {"name": "iron-gear-wheel", "amount": 1}
                    ],
                }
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
                    "name": "transport-belt",
                    "item": "transport-belt",
                    "type": "transport-belt",
                    "available": True,
                    "collision_box": {
                        "left_top": {"x": -0.4, "y": -0.4},
                        "right_bottom": {"x": 0.4, "y": 0.4},
                    },
                }
            ],
        }
    )


def plan(*actions: PlanAction) -> PlanRevision:
    return PlanRevision(
        plan_id="plan-blueprint-ir",
        revision=1,
        goal=GoalSpec(
            id="goal-blueprint-ir",
            text="Build gears.",
            title="Gears",
            player_index=1,
            force="player",
            surface="nauvis",
        ),
        title="Gear cell",
        summary="A deterministic gear cell.",
        actions=actions,
        revision_schema=6,
    )


class SparseSpatialIndexTests(unittest.TestCase):
    def test_queries_only_intersecting_sparse_cells(self):
        index: SparseSpatialIndex[str] = SparseSpatialIndex(cell_size=4)
        index.add("near", AABB(0, 0, 2, 2), "near")
        index.add("far", AABB(100, 100, 102, 102), "far")

        self.assertEqual(
            tuple(value for _, _, value in index.query(AABB(1, 1, 3, 3))),
            ("near",),
        )
        self.assertEqual(len(index), 2)
        index.remove("near")
        self.assertEqual(index.query(AABB(1, 1, 3, 3)), ())


class BlueprintIRTests(unittest.TestCase):
    def test_plan_compiler_uses_live_prototype_dimensions(self):
        compiled = PlanBlueprintCompiler().compile(
            plan(
                PlanAction(
                    "assembler",
                    "build",
                    "Build assembler.",
                    {
                        "entity": "assembling-machine-1",
                        "position": {"x": 10.5, "y": 20.5},
                        "direction": 4,
                        "recipe": "iron-gear-wheel",
                    },
                ),
                PlanAction(
                    "belt",
                    "build",
                    "Build belt.",
                    {
                        "entity": "transport-belt",
                        "position": {"x": 10.5, "y": 23.5},
                        "direction": 4,
                        "flow_id": "gear-output",
                    },
                ),
            ),
            catalog(),
            capability_fingerprint="capability-123",
        )

        self.assertEqual(len(compiled.entities), 2)
        assembler = next(
            value for value in compiled.entities if value.id == "assembler"
        )
        self.assertEqual((assembler.width, assembler.height), (3, 3))
        self.assertEqual(assembler.recipe, "iron-gear-wheel")
        self.assertEqual(compiled.capability_fingerprint, "capability-123")
        self.assertTrue(compiled.validate(catalog()).valid)

    def test_collision_validation_rejects_overlapping_machine_footprints(self):
        value = BlueprintIR(
            "collision",
            entities=(
                BlueprintEntity(
                    "left",
                    "assembling-machine-1",
                    Position(0.5, 0.5),
                    width=3,
                    height=3,
                ),
                BlueprintEntity(
                    "right",
                    "assembling-machine-1",
                    Position(2.5, 0.5),
                    width=3,
                    height=3,
                ),
            ),
        )

        report = value.validate(catalog())

        self.assertFalse(report.valid)
        self.assertIn(
            "entity_collision",
            {issue.code for issue in report.issues},
        )

    def test_fluid_route_may_overlap_only_an_exported_connection_tile(self):
        pump = BlueprintEntity(
            "pump",
            "offshore-pump",
            Position(0.5, 0.5),
            entity_type="offshore-pump",
            width=2,
            height=3,
            metadata={
                "legal_fluid_connection_positions": [
                    {"x": 0.5, "y": 1.5}
                ]
            },
        )
        connection = BlueprintEntity(
            "water:segment:0000",
            "pipe",
            Position(0.5, 1.5),
            entity_type="pipe",
            metadata={"template_role": "inter-port-route"},
        )

        self.assertTrue(
            BlueprintIR(
                "legal-fluid-port",
                entities=(pump, connection),
            ).validate().valid
        )
        self.assertFalse(
            BlueprintIR(
                "untyped-overlap",
                entities=(
                    pump,
                    replace(
                        connection,
                        metadata={},
                    ),
                ),
            ).validate().valid
        )

    def test_rolling_stock_may_overlap_only_supporting_rail_geometry(self):
        rail = BlueprintEntity(
            "rail",
            "straight-rail",
            Position(0, 0),
            entity_type="straight-rail",
            width=2,
            height=2,
        )
        locomotive = BlueprintEntity(
            "locomotive",
            "locomotive",
            Position(0, 0),
            entity_type="locomotive",
            width=2,
            height=6,
        )
        chest = BlueprintEntity(
            "chest",
            "steel-chest",
            Position(0, 0),
            entity_type="container",
        )

        self.assertTrue(
            BlueprintIR(
                "train-on-track",
                entities=(rail, locomotive),
            ).validate().valid
        )
        self.assertFalse(
            BlueprintIR(
                "train-through-chest",
                entities=(locomotive, chest),
            ).validate().valid
        )

    def test_template_rotation_transforms_entities_and_ports(self):
        template = BlueprintTemplate(
            "gear-cell",
            1,
            BlueprintIR(
                "gear-cell",
                entities=(
                    BlueprintEntity(
                        "belt",
                        "transport-belt",
                        Position(2.5, 0.5),
                        direction=4,
                    ),
                ),
                ports=(
                    BlueprintPort(
                        "output",
                        "item",
                        "output",
                        Position(3.5, 0.5),
                        4,
                        900,
                        "iron-gear-wheel",
                    ),
                ),
            ),
        )

        instance = template.instantiate(
            "module-7",
            Position(10, 20),
            quarter_turns=1,
        )

        self.assertEqual(instance.entities[0].id, "module-7:belt")
        self.assertEqual(instance.entities[0].position, Position(9.5, 22.5))
        self.assertEqual(instance.entities[0].direction, 8)
        self.assertEqual(instance.ports[0].position, Position(9.5, 23.5))
        self.assertEqual(instance.ports[0].facing, 8)

    def test_native_codec_is_stable_and_round_trips_blueprint_json(self):
        value = BlueprintIR(
            "stable",
            description="Deterministic export.",
            entities=(
                BlueprintEntity(
                    "belt-b",
                    "transport-belt",
                    Position(1.5, 0.5),
                    direction=4,
                ),
                BlueprintEntity(
                    "belt-a",
                    "transport-belt",
                    Position(0.5, 0.5),
                    direction=4,
                ),
            ),
        )
        codec = NativeBlueprintCodec()

        first = codec.encode(value)
        second = codec.encode(value)
        decoded = codec.decode(first)["blueprint"]

        self.assertEqual(first, second)
        self.assertEqual(decoded["label"], "stable")
        self.assertEqual(
            [entity["name"] for entity in decoded["entities"]],
            ["transport-belt", "transport-belt"],
        )
        self.assertEqual(
            [entity["entity_number"] for entity in decoded["entities"]],
            [1, 2],
        )

    def test_template_cache_key_binds_capabilities_version_and_inputs(self):
        one = DeterministicTemplateCache.key(
            "cap-a",
            "gear-cell",
            1,
            {"rate": 60},
        )
        two = DeterministicTemplateCache.key(
            "cap-a",
            "gear-cell",
            1,
            {"rate": 60},
        )
        changed = DeterministicTemplateCache.key(
            "cap-b",
            "gear-cell",
            1,
            {"rate": 60},
        )
        cache: DeterministicTemplateCache[str] = DeterministicTemplateCache(1)

        self.assertEqual(one, two)
        self.assertNotEqual(one, changed)
        cache.put(one, "first")
        cache.put(changed, "second")
        self.assertIsNone(cache.get(one))
        self.assertEqual(cache.get(changed), "second")

    def test_draftsman_backend_is_optional(self):
        adapter = DraftsmanBlueprintAdapter()
        if adapter.available:
            self.assertTrue(adapter.version())
            return
        with self.assertRaises(BlueprintBackendError):
            adapter.encode(BlueprintIR("empty"))


if __name__ == "__main__":
    unittest.main()
