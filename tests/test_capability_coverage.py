import unittest

from factorio_companion.capability_coverage import (
    GENERIC_PRODUCTION_CAPABILITY,
    classify_capability_coverage,
    generic_recipe_supported,
)
from factorio_companion.copilot_models import TechnologySpec


CATALOG = {
    "recipes": [
        {
            "name": "electronic-circuit",
            "enabled": True,
            "categories": ["crafting"],
            "ingredients": [
                {"name": "iron-plate", "amount": 1, "type": "item"},
                {"name": "copper-cable", "amount": 3, "type": "item"},
            ],
            "products": [
                {
                    "name": "electronic-circuit",
                    "amount": 1,
                    "type": "item",
                    "probability": 1,
                }
            ],
        },
        {
            "name": "electric-engine-unit",
            "enabled": True,
            "categories": ["crafting-with-fluid"],
            "ingredients": [
                {"name": "engine-unit", "amount": 1, "type": "item"},
                {"name": "lubricant", "amount": 15, "type": "fluid"},
            ],
            "products": [
                {
                    "name": "electric-engine-unit",
                    "amount": 1,
                    "type": "item",
                }
            ],
        },
        {
            "name": "advanced-oil-processing",
            "enabled": True,
            "categories": ["oil-processing"],
            "ingredients": [{"name": "crude-oil", "amount": 100, "type": "fluid"}],
            "products": [
                {"name": "heavy-oil", "amount": 25, "type": "fluid"},
                {"name": "light-oil", "amount": 45, "type": "fluid"},
            ],
        },
        {
            "name": "locked-recipe",
            "enabled": False,
            "categories": ["crafting"],
            "ingredients": [],
            "products": [{"name": "locked-item", "amount": 1, "type": "item"}],
        },
    ],
    "machines": [
        {
            "name": "assembling-machine-2",
            "available": True,
            "categories": ["crafting", "crafting-with-fluid"],
        },
        {
            "name": "oil-refinery",
            "available": True,
            "categories": ["oil-processing"],
        },
    ],
    "items": [],
    "entities": [
        {"name": "transport-belt", "type": "transport-belt", "available": True},
        {"name": "train-stop", "type": "train-stop", "available": True},
        {"name": "unknown-placeable", "type": "simple-entity", "available": True},
    ],
}


class CapabilityCoverageTests(unittest.TestCase):
    def test_generic_recipe_selector_ignores_sorted_entity_records(self):
        recipe = next(
            value
            for value in CATALOG["recipes"]
            if value["name"] == "electronic-circuit"
        )

        supported, reason = generic_recipe_supported(recipe, CATALOG)

        self.assertTrue(supported)
        self.assertEqual(reason, "")

    def test_classifies_every_recipe_and_entity_without_silent_fallback(self):
        technologies = (
            TechnologySpec(
                "locked-tech",
                False,
                True,
                effects=(
                    {"type": "unlock-recipe", "recipe": "locked-recipe"},
                ),
            ),
        )
        report = classify_capability_coverage(
            CATALOG,
            technologies,
            capability_fingerprint="cap-1",
        )
        by_name = {record.prototype: record for record in report.records}

        self.assertEqual(
            by_name["electronic-circuit"].capability_id,
            GENERIC_PRODUCTION_CAPABILITY,
        )
        self.assertEqual(
            by_name["electric-engine-unit"].mechanic_family,
            "generic-solid-fluid",
        )
        self.assertEqual(
            by_name["advanced-oil-processing"].support_status,
            "specialized",
        )
        self.assertEqual(
            by_name["advanced-oil-processing"].mechanic_family,
            "multi-output",
        )
        self.assertEqual(
            by_name["locked-recipe"].required_technologies,
            ("locked-tech",),
        )
        self.assertEqual(by_name["train-stop"].mechanic_family, "rail")
        self.assertEqual(
            by_name["unknown-placeable"].support_status,
            "unsupported",
        )
        self.assertEqual(len(report.records), 7)

    def test_pages_are_bounded_and_stable(self):
        report = classify_capability_coverage(
            CATALOG,
            capability_fingerprint="cap-1",
        )
        first = report.page(0, 2)
        second = report.page(first["next_cursor"], 2)

        self.assertEqual(len(first["coverage"]), 2)
        self.assertEqual(len(second["coverage"]), 2)
        self.assertEqual(first["capability_fingerprint"], "cap-1")
        self.assertIn("supported", first["summary"])

    def test_fluid_products_and_furnaces_are_not_overclaimed(self):
        catalog = {
            "recipes": [
                {
                    "name": "lubricant",
                    "enabled": True,
                    "categories": ["chemistry"],
                    "ingredients": [
                        {
                            "name": "heavy-oil",
                            "amount": 10,
                            "type": "fluid",
                        }
                    ],
                    "products": [
                        {
                            "name": "lubricant",
                            "amount": 10,
                            "type": "fluid",
                        }
                    ],
                },
                {
                    "name": "iron-plate",
                    "enabled": True,
                    "categories": ["smelting"],
                    "ingredients": [
                        {"name": "iron-ore", "amount": 1, "type": "item"}
                    ],
                    "products": [
                        {"name": "iron-plate", "amount": 1, "type": "item"}
                    ],
                },
            ],
            "machines": [
                {
                    "name": "chemical-plant",
                    "available": True,
                    "entity_type": "assembling-machine",
                    "categories": ["chemistry"],
                },
                {
                    "name": "stone-furnace",
                    "available": True,
                    "entity_type": "furnace",
                    "categories": ["smelting"],
                },
            ],
            "items": [],
            "entities": [],
        }

        report = classify_capability_coverage(catalog)
        by_name = {record.prototype: record for record in report.records}

        self.assertEqual(
            by_name["lubricant"].mechanic_family,
            "fluid-output",
        )
        self.assertEqual(
            by_name["iron-plate"].mechanic_family,
            "specialized-machine",
        )


if __name__ == "__main__":
    unittest.main()
