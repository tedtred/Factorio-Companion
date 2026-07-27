import unittest

from factorio_companion.crafting import BASIC_RECIPES, craft_step


class CraftingTests(unittest.TestCase):
    def test_basic_recipe_table_contains_intermediates(self):
        self.assertEqual(BASIC_RECIPES["transport-belt"].ingredients["iron-gear-wheel"], 1)
        self.assertEqual(BASIC_RECIPES["transport-belt"].results["transport-belt"], 2)

    def test_craft_step_is_deterministic(self):
        step = craft_step("pipe")
        self.assertEqual(step["type"], "craft")
        self.assertEqual(step["action"]["ingredients"], {"iron-plate": 1})
        self.assertEqual(step["action"]["ticks"], 30)


if __name__ == "__main__":
    unittest.main()
