from __future__ import annotations

import math

from factorio_companion.capabilities.site_support import select_chest_name
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.contracts.models.world import InputEndpoint
from factorio_companion.models import WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog


def smelting_endpoints(
    snapshot: WorldSnapshot,
    mission: MissionState,
) -> tuple[InputEndpoint, ...]:
    return tuple(
        sorted(
            (
                InputEndpoint.from_dict(value)
                for value in snapshot.input_endpoints
                if str(value.get("force", "")) == mission.spec.force
                and str(value.get("surface", "")) in mission.envelope.approved_surfaces
            ),
            key=lambda value: (
                value.item,
                value.position.y,
                value.position.x,
                value.id,
            ),
        )
    )


def select_furnace_name(capabilities: CapabilitySnapshot) -> str:
    return next(
        (
            name
            for name in ("steel-furnace", "stone-furnace")
            if name in capabilities.entities
        ),
        "",
    )


def select_smelting_chest(
    capabilities: CapabilitySnapshot,
    preferred: str = "",
) -> str:
    return select_chest_name(capabilities, preferred)


def furnace_rate(
    catalog: PrototypeCatalog,
    furnace_name: str,
    output_item: str,
) -> float:
    recipe = catalog.recipe_for_product(output_item)
    machine = catalog.machines.get(furnace_name)
    if recipe is None or machine is None:
        return 18.75
    output = sum(
        product.amount * product.probability
        for product in recipe.products
        if product.name == output_item
    )
    return 60 * machine.crafting_speed / recipe.energy * max(output, 1)


def output_rates(stage: MissionStage) -> dict[str, float]:
    configured = stage.verification.get("output_rates") or {}
    if configured:
        return {
            str(item): float(rate)
            for item, rate in sorted(configured.items())
            if float(rate) > 0
        }
    return {"iron-plate": 330.0, "copper-plate": 90.0}


def smelting_input(catalog: PrototypeCatalog, output_item: str) -> str:
    recipe = catalog.recipe_for_product(output_item)
    if recipe is None or recipe.category != "smelting":
        raise MissionStrategyRequired(
            f"no enabled smelting recipe produces {output_item}"
        )
    ingredients = [
        ingredient for ingredient in recipe.ingredients if ingredient.type == "item"
    ]
    if len(ingredients) != 1 or len(recipe.ingredients) != 1:
        raise MissionStrategyRequired(
            f"{recipe.name} is not a deterministic one-input smelting recipe"
        )
    return ingredients[0].name


def input_requirements(
    stage: MissionStage,
    catalog: PrototypeCatalog,
    furnace_name: str,
) -> dict[str, float]:
    requirements: dict[str, float] = {}
    furnace_count = 0
    for output_item, output_rate in output_rates(stage).items():
        recipe = catalog.recipe_for_product(output_item)
        input_item = smelting_input(catalog, output_item)
        if recipe is None:
            raise MissionStrategyRequired(
                f"no enabled smelting recipe produces {output_item}"
            )
        output_amount = sum(
            product.amount * product.probability
            for product in recipe.products
            if product.name == output_item
        )
        ingredient = next(
            value for value in recipe.ingredients if value.name == input_item
        )
        requirements[input_item] = (
            requirements.get(input_item, 0.0)
            + output_rate * ingredient.amount / output_amount
        )
        furnace_count += math.ceil(
            output_rate / furnace_rate(catalog, furnace_name, output_item)
        )
    coal_rate = furnace_count * 90 * 60 / 4_000
    requirements["coal"] = requirements.get("coal", 0.0) + coal_rate
    return requirements
