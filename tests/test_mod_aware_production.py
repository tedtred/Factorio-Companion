"""Plan a real mod set end to end from its prototype catalog.

The fixture is AAI Industry 0.7.5 on base 2.1.20, the pack the companion is
being tested with. AAI Industry rewrites the early game: motors, stone
tablets, sand and glass, and fuel-burning assembling machines.
"""

import json
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path

from factorio_companion.copilot_models import (
    FluidEndpoint,
    GoalSpec,
    InputEndpoint,
)
from factorio_companion.generic_production import GenericProductionCompiler
from factorio_companion.models import (
    Direction,
    PlayerSnapshot,
    Position,
    WorldSnapshot,
)
from factorio_companion.planning.pack_report import pack_report
from factorio_companion.planning.roles import (
    RoleResolver,
    RoleUnavailableError,
    bind_roles,
)
from factorio_companion.procedural_planner import ProceduralPlanner, PrototypeCatalog

FIXTURE = Path(__file__).parent / "fixtures" / "catalogs" / "aai-industry.json"
PAYLOAD = json.loads(FIXTURE.read_text(encoding="utf-8"))
ELECTRIC_ASSEMBLERS = (
    "assembling-machine-1",
    "assembling-machine-2",
    "assembling-machine-3",
)
BASIC_RENAMES = {
    "transport-belt": "mod-conveyor",
    "underground-belt": "mod-conveyor-tunnel",
    "splitter": "mod-divider",
    "inserter": "mod-arm",
    "fast-inserter": "mod-arm-quick",
    "bulk-inserter": "mod-arm-bulk",
    "long-handed-inserter": "mod-arm-far",
    "wooden-chest": "mod-crate-small",
    "iron-chest": "mod-crate-medium",
    "steel-chest": "mod-crate-large",
    "small-electric-pole": "mod-post",
    "small-iron-electric-pole": "mod-post-iron",
    "medium-electric-pole": "mod-pylon",
    "pipe": "mod-tube",
    "pipe-to-ground": "mod-tube-tunnel",
}


def catalog_payload_from(source, rename):
    """Rename prototypes everywhere, keeping each entity's prototype type."""
    types = [value["type"] for value in source["entities"]]
    text = json.dumps(source)
    for old, new in rename.items():
        text = text.replace(f'"{old}"', f'"{new}"')
    payload = json.loads(text)
    for value, entity_type in zip(payload["entities"], types, strict=True):
        value["type"] = entity_type
    return payload


def catalog_payload(*, without_machines=(), rename=None):
    payload = deepcopy(PAYLOAD)
    payload["machines"] = [
        value for value in payload["machines"] if value["name"] not in without_machines
    ]
    return catalog_payload_from(payload, rename) if rename else payload


def snapshot(items, fluids=(), fluid_temperature=None):
    return WorldSnapshot(
        tick=1,
        players=[PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
        input_endpoints=[
            InputEndpoint(
                f"{name}-source",
                name,
                600,
                10 + index,
                Position(-40, -24 + 8 * index),
                Direction.EAST,
                "player",
                "nauvis",
                1,
            ).to_dict()
            for index, name in enumerate(items)
        ],
        fluid_endpoints=[
            FluidEndpoint(
                f"{name}-source",
                name,
                6000,
                50 + index,
                Position(-40, 40 + 8 * index),
                Direction.EAST,
                "player",
                "nauvis",
                1,
                connection_position=Position(-38, 40 + 8 * index),
                connection_direction=Direction.EAST,
                minimum_temperature=fluid_temperature,
                maximum_temperature=fluid_temperature,
            ).to_dict()
            for index, name in enumerate(fluids)
        ],
        site_context={
            "power_poles": [
                {"name": "medium-electric-pole", "position": {"x": -8, "y": -8}}
            ]
        },
    )


def compile_plan(payload, target, rate, items, fluids=(), fluid_temperature=None):
    catalog = PrototypeCatalog.from_dict(payload)
    goal = GoalSpec(
        f"make-{target}",
        f"Make {target}",
        target,
        1,
        "player",
        "nauvis",
        10,
        target,
        rate,
        constraints={"require_input_endpoints": True},
    )
    compiler = GenericProductionCompiler(catalog, ProceduralPlanner(catalog))
    return compiler.compile(goal, snapshot(items, fluids, fluid_temperature))


def built(plan):
    return Counter(
        str(action.payload["entity"])
        for action in plan.actions
        if action.payload.get("entity")
    )


class AaiIndustryPlanningTests(unittest.TestCase):
    def test_every_craftable_item_has_solved_rates(self):
        report = pack_report(PrototypeCatalog.from_dict(PAYLOAD))

        self.assertEqual(report.items, 221)
        self.assertEqual(report.solved, 221)
        self.assertEqual(report.plannable, 211)
        # The only refusals are the uranium chain, whose second output has no
        # layout yet; each one is named precisely.
        self.assertEqual(set(report.refusals), {"byproduct-layout"})
        self.assertIn("uranium-processing has byproducts", report.examples["byproduct-layout"])

    def test_modded_chain_compiles_from_prototypes(self):
        plan = compile_plan(
            catalog_payload(), "electronic-circuit", 60, ["copper-plate", "stone-brick"]
        )

        # AAI Industry circuits are stone tablets plus cable, not iron plate.
        self.assertEqual(
            [block.recipe for block in plan.production_blocks],
            ["copper-cable", "stone-tablet", "electronic-circuit"],
        )
        self.assertEqual(
            {value.item for value in plan.input_allocations},
            {"copper-plate", "stone-brick"},
        )
        again = compile_plan(
            catalog_payload(), "electronic-circuit", 60, ["copper-plate", "stone-brick"]
        )
        self.assertEqual(plan.to_dict(), again.to_dict())

    def test_three_input_final_recipe_uses_template_storage(self):
        plan = compile_plan(
            catalog_payload(), "engine-unit", 6, ["steel-plate", "iron-plate"]
        )

        self.assertEqual(
            [block.recipe for block in plan.production_blocks],
            ["iron-gear-wheel", "motor", "engine-unit"],
        )
        self.assertGreaterEqual(built(plan)["steel-chest"], 1)

    def test_fuel_burning_machines_are_fed_fuel_as_an_input(self):
        payload = catalog_payload(without_machines=ELECTRIC_ASSEMBLERS)

        plan = compile_plan(payload, "motor", 30, ["iron-plate", "coal"])

        self.assertEqual(built(plan)["burner-assembling-machine"], 2)
        fuel = {
            value.item: value.allocated_rate_per_minute
            for value in plan.input_allocations
        }
        # Two 75 kW machines on 4 MJ coal burn 2.25 coal per minute.
        self.assertAlmostEqual(fuel["coal"], 2 * 75 * 60 / 4000)

        with self.assertRaisesRegex(
            ValueError,
            "burner-assembling-machine burns fuel.*register an input chest of fuel",
        ):
            compile_plan(payload, "motor", 30, ["iron-plate"])

    def test_electric_machine_is_preferred_over_a_fuel_burning_one(self):
        plan = compile_plan(catalog_payload(), "motor", 30, ["iron-plate"])

        self.assertNotIn("burner-assembling-machine", built(plan))

    def test_furnace_recipe_compiles_and_other_footprints_are_refused(self):
        plan = compile_plan(catalog_payload(), "glass", 30, ["sand"])
        self.assertEqual(built(plan)["electric-furnace"], 1)

        with self.assertRaisesRegex(
            ValueError,
            "glass is made in steel-furnace, which is 2x2",
        ):
            compile_plan(
                catalog_payload(
                    without_machines=("electric-furnace", "industrial-furnace")
                ),
                "glass",
                30,
                ["sand", "coal"],
            )

    def test_fluid_recipe_from_the_pack_compiles(self):
        plan = compile_plan(
            catalog_payload(),
            "concrete",
            60,
            ["stone-brick", "sand", "iron-stick"],
            ["water"],
        )

        self.assertEqual(plan.production_blocks[0].recipe, "concrete")
        self.assertGreater(built(plan)["pipe"], 0)

    def test_pack_that_renames_every_basic_entity_still_compiles(self):
        payload = catalog_payload(rename=BASIC_RENAMES)

        plan = compile_plan(
            payload,
            "concrete",
            60,
            ["stone-brick", "sand", "iron-stick"],
            ["water"],
        )

        names = built(plan)
        leaked = (set(names) | set(plan.required_items)) & set(BASIC_RENAMES)
        self.assertEqual(leaked, set())
        self.assertGreater(names["mod-conveyor"], 0)
        self.assertGreater(names["mod-tube"], 0)
        self.assertGreater(names["mod-arm-quick"], 0)
        self.assertGreater(names["mod-pylon"], 0)
        catalog = PrototypeCatalog.from_dict(payload)
        self.assertTrue(
            all(name in catalog.entities or name in catalog.machines for name in names)
        )
        self.assertTrue(
            all(name in catalog.items for name in plan.required_items)
        )


class GenericMechanicsTests(unittest.TestCase):
    def payload_with(self, recipe):
        payload = catalog_payload()
        payload["recipes"].append(recipe)
        return payload

    def test_chance_product_is_planned_at_its_average_yield(self):
        payload = self.payload_with(
            {
                "name": "polished-tablet",
                "energy": 1,
                "categories": ["made-in:" + "+".join(sorted(ELECTRIC_ASSEMBLERS))],
                "ingredients": [{"name": "stone-tablet", "type": "item", "amount": 1}],
                "products": [
                    {
                        "name": "polished-tablet",
                        "type": "item",
                        "amount": 1,
                        "probability": 0.5,
                    }
                ],
            }
        )

        plan = compile_plan(payload, "polished-tablet", 30, ["stone-tablet"])

        # Half the crafts succeed, so 30 per minute needs 60 tablets in.
        self.assertAlmostEqual(
            plan.input_allocations[0].allocated_rate_per_minute, 60
        )
        self.assertAlmostEqual(
            plan.production_blocks[0].output_rates["polished-tablet"], 30
        )

    def test_fluid_temperature_window_is_matched_to_the_registered_supply(self):
        recipe = {
            "name": "steamed-brick",
            "energy": 2,
            "categories": ["made-in:assembling-machine-2+assembling-machine-3"],
            "ingredients": [
                {"name": "stone-brick", "type": "item", "amount": 1},
                {
                    "name": "steam",
                    "type": "fluid",
                    "amount": 20,
                    "fluidbox_index": 1,
                    "minimum_temperature": 400,
                },
            ],
            "products": [{"name": "steamed-brick", "type": "item", "amount": 1}],
        }
        payload = self.payload_with(recipe)

        plan = compile_plan(
            payload, "steamed-brick", 30, ["stone-brick"], ["steam"], 500
        )
        self.assertEqual(plan.production_blocks[0].recipe, "steamed-brick")
        self.assertAlmostEqual(
            plan.fluid_allocations[0].allocated_rate_per_minute, 600
        )

        with self.assertRaisesRegex(
            ValueError,
            "steamed-brick needs 600/min of steam at 400 degrees or hotter"
            ".*registered steam supply is 165 degrees",
        ):
            compile_plan(
                payload, "steamed-brick", 30, ["stone-brick"], ["steam"], 165
            )

    def test_byproduct_recipe_is_solved_and_refused_precisely(self):
        catalog = PrototypeCatalog.from_dict(catalog_payload())
        compiler = GenericProductionCompiler(catalog, None)

        with self.assertRaisesRegex(
            ValueError,
            r"uranium-processing has byproducts \(uranium-238\); the rates are solved",
        ):
            compiler.graph(
                "uranium-235",
                1,
                "nauvis",
                item_terminals={"uranium-ore"},
                fluid_terminals={"sulfuric-acid"},
            )


class LiveBaseCatalogTests(unittest.TestCase):
    """A dump taken from a real Factorio 2.1.25 headless server."""

    @classmethod
    def setUpClass(cls):
        cls.payload = json.loads(
            (FIXTURE.parent / "base-2.1.25.json").read_text(encoding="utf-8")
        )
        cls.catalog = PrototypeCatalog.from_dict(cls.payload)

    def test_dump_carries_the_fields_planning_depends_on(self):
        self.assertEqual(self.payload["source"]["mods"]["base"], "2.1.25")
        entities = self.catalog.entities
        self.assertEqual(entities["burner-inserter"].energy_source, "burner")
        self.assertEqual(entities["long-handed-inserter"].inserter_reach, 2)
        self.assertTrue(entities["bulk-inserter"].inserter_bulk)
        self.assertEqual(entities["underground-belt"].max_underground_distance, 5)
        self.assertEqual(
            entities["transport-belt"].related_underground_belt, "underground-belt"
        )
        self.assertEqual(entities["steel-chest"].inventory_size, 48)
        self.assertEqual(self.catalog.items["coal"].fuel_categories, ("chemical",))
        self.assertEqual(self.catalog.items["coal"].fuel_value_kj, 4000)
        self.assertTrue(self.catalog.machines["stone-furnace"].burns_fuel)
        self.assertEqual(self.catalog.machines["rocket-silo"].fixed_recipe, "rocket-part")
        self.assertEqual(self.catalog.fluids["steam"].max_temperature, 500)

    def test_property_ranking_agrees_with_the_tuned_base_prototypes(self):
        renamed = catalog_payload_from(self.payload, BASIC_RENAMES)
        resolver = RoleResolver(PrototypeCatalog.from_dict(renamed))

        self.assertEqual(resolver.belt().name, "mod-conveyor")
        self.assertEqual(resolver.underground_belt().name, "mod-conveyor-tunnel")
        self.assertEqual(resolver.inserter().name, "mod-arm-quick")
        self.assertEqual(resolver.inserter(reach=2).name, "mod-arm-far")
        self.assertEqual(resolver.chest().name, "mod-crate-large")
        self.assertEqual(resolver.pole().name, "mod-pylon")
        self.assertEqual(resolver.pipe().name, "mod-tube")
        self.assertEqual(resolver.pipe_to_ground().name, "mod-tube-tunnel")

    def test_base_game_coverage(self):
        report = pack_report(self.catalog)

        self.assertEqual((report.items, report.solved, report.plannable), (186, 186, 176))
        self.assertEqual(set(report.refusals), {"byproduct-layout"})


class RoleResolverTests(unittest.TestCase):
    def test_base_prototypes_win_when_present(self):
        resolver = RoleResolver(PrototypeCatalog.from_dict(PAYLOAD))

        self.assertEqual(resolver.belt().name, "transport-belt")
        self.assertEqual(resolver.inserter().name, "fast-inserter")
        self.assertEqual(resolver.inserter(reach=2).name, "long-handed-inserter")
        self.assertEqual(resolver.chest().name, "steel-chest")
        self.assertEqual(resolver.pole().name, "medium-electric-pole")
        self.assertEqual(
            resolver.underground_belt().name, "underground-belt"
        )
        self.assertFalse(bind_roles(PrototypeCatalog.from_dict(PAYLOAD)).active)

    def test_roles_are_chosen_by_property_when_names_are_unknown(self):
        resolver = RoleResolver(
            PrototypeCatalog.from_dict(catalog_payload(rename=BASIC_RENAMES))
        )

        # Slowest belt that still carries 900 per minute.
        self.assertEqual(resolver.belt().name, "mod-conveyor")
        self.assertEqual(resolver.belt(1800).name, "fast-transport-belt")
        self.assertEqual(resolver.underground_belt().name, "mod-conveyor-tunnel")
        # Fastest electric one-tile-reach inserter that is not a bulk inserter.
        self.assertEqual(resolver.inserter().name, "mod-arm-quick")
        self.assertEqual(resolver.inserter(reach=2).name, "mod-arm-far")
        self.assertEqual(resolver.chest().name, "mod-crate-large")
        self.assertEqual(resolver.pole().name, "mod-pylon")
        self.assertAlmostEqual(
            resolver.inserter_items_per_minute("mod-arm-quick"), 119.52
        )

    def test_burner_inserter_never_fills_the_electric_role(self):
        payload = catalog_payload()
        payload["entities"] = [
            value
            for value in payload["entities"]
            if value["type"] != "inserter" or value["name"] == "burner-inserter"
        ]

        with self.assertRaisesRegex(
            RoleUnavailableError, "electric inserter reaching 1 tile"
        ):
            RoleResolver(PrototypeCatalog.from_dict(payload)).inserter()


if __name__ == "__main__":
    unittest.main()
