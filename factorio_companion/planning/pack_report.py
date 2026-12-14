"""Measure how much of a mod set the generic planner can handle.

Given any prototype catalog, this plans every craftable item from raw
materials and groups the refusals by cause. It runs offline, so a catalog
dumped from a player's own mod set shows at once which chains are covered
and names the missing ability for the rest.
"""

from __future__ import annotations

from dataclasses import dataclass

from .catalog import PrototypeCatalog
from .recipe_solver import ProductionSolverError, solve_production

_REFUSAL_FAMILIES: tuple[tuple[str, str], ...] = (
    ("has byproducts", "byproduct-layout"),
    ("specialized machine type", "specialized-machine"),
    ("burns fuel", "fuel-supply"),
    ("fluid endpoint", "fluid-supply"),
    ("item inputs", "too-many-inputs"),
    ("fluid inputs", "too-many-inputs"),
    ("no currently available machine", "no-machine"),
    ("unsupported machine type", "specialized-machine"),
    ("primary item output", "fluid-product"),
)


@dataclass(frozen=True)
class PackReport:
    items: int
    solved: int
    plannable: int
    refusals: dict[str, tuple[str, ...]]
    examples: dict[str, str]

    def summary(self) -> str:
        lines = [
            f"{self.items} craftable items: rates solved for {self.solved}, "
            f"production graph ready for {self.plannable}"
        ]
        for family, names in sorted(
            self.refusals.items(), key=lambda value: (-len(value[1]), value[0])
        ):
            lines.append(
                f"  {len(names)} refused ({family}), e.g. {names[0]}: "
                f"{self.examples[family]}"
            )
        return "\n".join(lines)


def pack_report(catalog: PrototypeCatalog, surface: str = "nauvis") -> PackReport:
    # Imported here: the compiler module imports the planning package.
    from factorio_companion.generic_production import GenericProductionCompiler

    compiler = GenericProductionCompiler(catalog, None)
    products = sorted(
        {
            product.name
            for recipe in catalog.recipes.values()
            if recipe.enabled and not recipe.hidden
            for product in recipe.products
            if product.type == "item"
        }
    )
    fluids = set(catalog.fluids) | {
        value.name
        for recipe in catalog.recipes.values()
        for value in (*recipe.ingredients, *recipe.products)
        if value.type == "fluid"
    }
    raw = {
        value.name
        for recipe in catalog.recipes.values()
        for value in recipe.ingredients
        if value.type == "item" and not catalog.recipes_for_product(value.name, "item")
    }
    solved = 0
    plannable = 0
    refusals: dict[str, list[str]] = {}
    examples: dict[str, str] = {}
    for name in products:
        try:
            solve_production(
                catalog,
                {("item", name): 60.0},
                item_terminals=raw,
                fluid_terminals=fluids,
                craft_fluids=False,
            )
            solved += 1
        except ProductionSolverError:
            pass
        try:
            compiler.graph(
                name,
                60.0,
                surface,
                item_terminals=raw,
                fluid_terminals=fluids,
            )
            plannable += 1
        except ValueError as exc:
            message = str(exc)
            family = next(
                (label for needle, label in _REFUSAL_FAMILIES if needle in message),
                "other",
            )
            refusals.setdefault(family, []).append(name)
            examples.setdefault(family, message)
    return PackReport(
        len(products),
        solved,
        plannable,
        {family: tuple(names) for family, names in refusals.items()},
        examples,
    )
