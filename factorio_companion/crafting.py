from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CraftingRecipe:
    name: str
    ingredients: dict[str, int]
    results: dict[str, int]
    ticks: int


BASIC_RECIPES: dict[str, CraftingRecipe] = {
    "iron-gear-wheel": CraftingRecipe("iron-gear-wheel", {"iron-plate": 2}, {"iron-gear-wheel": 1}, 30),
    "transport-belt": CraftingRecipe(
        "transport-belt",
        {"iron-plate": 1, "iron-gear-wheel": 1},
        {"transport-belt": 2},
        30,
    ),
    "inserter": CraftingRecipe(
        "inserter",
        {"iron-plate": 1, "iron-gear-wheel": 1, "electronic-circuit": 1},
        {"inserter": 1},
        30,
    ),
    "pipe": CraftingRecipe("pipe", {"iron-plate": 1}, {"pipe": 1}, 30),
    "small-electric-pole": CraftingRecipe(
        "small-electric-pole",
        {"wood": 1, "copper-cable": 2},
        {"small-electric-pole": 2},
        30,
    ),
    "copper-cable": CraftingRecipe("copper-cable", {"copper-plate": 1}, {"copper-cable": 2}, 30),
}


def craft_step(recipe_name: str, step_id: str | None = None) -> dict:
    recipe = BASIC_RECIPES[recipe_name]
    return {
        "id": step_id or f"craft-{recipe.name}",
        "type": "craft",
        "description": f"Craft {recipe.name}.",
        "action": {
            "recipe": recipe.name,
            "ingredients": dict(recipe.ingredients),
            "results": dict(recipe.results),
            "ticks": recipe.ticks,
        },
        "status": "pending",
        "blocker": "",
    }
