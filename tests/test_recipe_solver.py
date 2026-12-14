import unittest

from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.recipe_solver import (
    FluidSupply,
    ProductionSolverError,
    solve_production,
)


def recipe(name, ingredients, products, energy=1.0):
    return {
        "name": name,
        "energy": energy,
        "categories": ["crafting"],
        "ingredients": ingredients,
        "products": products,
    }


def item(name, amount, **extra):
    return {"name": name, "amount": amount, "type": "item", **extra}


def fluid(name, amount, **extra):
    return {"name": name, "amount": amount, "type": "fluid", **extra}


# Deliberately invented names: nothing in the solver may depend on a name.
CATALOG = PrototypeCatalog.from_dict(
    {
        "recipes": [
            recipe("cog", [item("slab", 2)], [item("cog", 1)]),
            recipe("drive", [item("slab", 1), item("cog", 1)], [item("drive", 1)]),
            recipe("track", [item("slab", 1), item("drive", 1)], [item("track", 2)]),
            recipe(
                "rinse",
                [item("gravel", 2)],
                [item("grit", 1), item("sludge", 1, probability=0.25)],
            ),
            recipe("press", [item("sludge", 4)], [item("tile", 1)]),
            recipe("paver", [item("grit", 1), item("tile", 1)], [item("paver", 1)]),
            recipe(
                "enrich",
                [item("light", 40), item("heavy", 5)],
                [item("light", 41), item("heavy", 2)],
            ),
            recipe(
                "refine",
                [item("ore", 10)],
                [
                    item("light", 1, probability=0.007),
                    item("heavy", 1, probability=0.993),
                ],
            ),
            recipe(
                "crack",
                [fluid("vapour", 50, minimum_temperature=400)],
                [fluid("gas", 10)],
            ),
            recipe(
                "boil-hot",
                [fluid("brine", 10)],
                [fluid("vapour", 10, temperature=500)],
            ),
            recipe(
                "boil-warm",
                [fluid("brine", 10)],
                [fluid("vapour", 10, temperature=165)],
                energy=0.5,
            ),
            recipe("scrub", [fluid("vapour", 5)], [item("clean-part", 1)]),
            recipe("geode", [item("rock", 1)], [item("gem", 0, amount_min=1, amount_max=3)]),
            recipe("fast-widget", [item("rare", 1)], [item("widget", 1)], energy=0.1),
            recipe("widget", [item("unobtainium-fluid-part", 1)], [item("widget", 1)]),
            recipe(
                "unobtainium-fluid-part",
                [fluid("missing-fluid", 1)],
                [item("unobtainium-fluid-part", 1)],
            ),
        ],
        "fluids": [
            {"name": "vapour", "default_temperature": 15, "max_temperature": 1000}
        ],
    }
)


class RecipeSolverTests(unittest.TestCase):
    def test_plain_chain_matches_hand_calculation(self):
        solution = solve_production(CATALOG, {("item", "track"): 60})

        self.assertEqual(
            solution.crafts_per_minute, {"cog": 30, "drive": 30, "track": 30}
        )
        self.assertEqual(solution.item_imports, {"slab": 120})
        self.assertEqual(
            [value.name for value in solution.recipes], ["cog", "drive", "track"]
        )
        self.assertEqual(solution.byproducts(), {})

    def test_registered_terminal_is_imported_not_crafted(self):
        solution = solve_production(
            CATALOG, {("item", "track"): 60}, item_terminals={"drive"}
        )

        self.assertEqual(solution.crafts_per_minute, {"track": 30})
        self.assertEqual(solution.item_imports, {"drive": 30, "slab": 30})

    def test_chance_byproduct_feeds_a_consumer_and_surplus_is_reported(self):
        solution = solve_production(CATALOG, {("item", "paver"): 60})

        # 60 tiles need 240 sludge at a 25% chance: 960 rinses.
        self.assertEqual(solution.crafts_per_minute["rinse"], 960)
        self.assertEqual(solution.crafts_per_minute["press"], 60)
        self.assertEqual(solution.item_imports, {"gravel": 1920})
        self.assertEqual(solution.byproducts(), {("item", "grit"): 900})
        self.assertTrue(any("sludge" in note for note in solution.notes))

    def test_enrichment_loop_is_solved_at_steady_state(self):
        solution = solve_production(CATALOG, {("item", "light"): 1})

        refine = solution.exact_crafts_per_minute["refine"]
        enrich = solution.exact_crafts_per_minute["enrich"]
        # Net light: 0.007 per refine plus 1 per enrichment.
        self.assertAlmostEqual(float(refine) * 0.007 + float(enrich), 1.0)
        # Heavy made by refining exactly covers what enrichment burns.
        self.assertAlmostEqual(float(refine) * 0.993, float(enrich) * 3)
        self.assertEqual(solution.byproducts(), {})

    def test_ranged_yield_is_planned_at_its_average(self):
        solution = solve_production(CATALOG, {("item", "gem"): 60})

        self.assertEqual(solution.crafts_per_minute, {"geode": 30})

    def test_temperature_window_selects_a_hot_enough_recipe(self):
        solution = solve_production(
            CATALOG, {("fluid", "gas"): 100}, fluid_terminals=["brine"]
        )

        self.assertEqual(solution.crafts_per_minute, {"boil-hot": 50, "crack": 10})
        self.assertTrue(solution.used_alternatives)
        binding = solution.temperature_bindings[0]
        self.assertEqual(
            (binding.recipe, binding.fluid, binding.source_temperature),
            ("crack", "vapour", 500),
        )

    def test_unconstrained_consumer_keeps_the_preferred_recipe(self):
        solution = solve_production(
            CATALOG, {("item", "clean-part"): 10}, fluid_terminals=["brine"]
        )

        self.assertEqual(solution.crafts_per_minute, {"boil-warm": 5, "scrub": 10})
        self.assertFalse(solution.used_alternatives)

    def test_registered_supply_must_be_inside_the_window(self):
        hot = solve_production(
            CATALOG,
            {("fluid", "gas"): 100},
            fluid_terminals={"vapour": FluidSupply(500, 500)},
        )
        self.assertEqual(hot.fluid_imports, {"vapour": 500})
        self.assertEqual(hot.temperature_bindings[0].source, "registered-supply")

        with self.assertRaisesRegex(
            ProductionSolverError,
            "crack needs 500/min of vapour at 400 degrees or hotter.*165 degrees",
        ):
            solve_production(
                CATALOG,
                {("fluid", "gas"): 100},
                fluid_terminals={"vapour": FluidSupply(165, 165)},
            )

    def test_alternative_recipe_is_used_only_when_the_preferred_one_cannot_work(self):
        solution = solve_production(CATALOG, {("item", "widget"): 6})

        self.assertEqual(solution.crafts_per_minute, {"fast-widget": 6})
        self.assertTrue(solution.used_alternatives)

    def test_recipe_override_pins_the_choice(self):
        with self.assertRaisesRegex(ProductionSolverError, "missing-fluid"):
            solve_production(
                CATALOG,
                {("item", "widget"): 6},
                recipe_overrides={"widget": "widget"},
                allow_alternatives=False,
            )

    def test_missing_fluid_is_reported_at_the_root_cause(self):
        with self.assertRaisesRegex(
            ProductionSolverError,
            "registered fluid endpoint required for vapour: 50/min",
        ):
            solve_production(
                CATALOG, {("item", "clean-part"): 10}, craft_fluids=False
            )

    def test_result_is_deterministic_and_serialisable(self):
        first = solve_production(CATALOG, {("item", "paver"): 60}).to_dict()
        second = solve_production(CATALOG, {("item", "paver"): 60}).to_dict()

        self.assertEqual(first, second)
        self.assertEqual(
            first["byproducts"],
            [{"type": "item", "name": "grit", "rate_per_minute": 900.0}],
        )


if __name__ == "__main__":
    unittest.main()
