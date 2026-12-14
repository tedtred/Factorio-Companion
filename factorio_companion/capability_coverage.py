from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from factorio_companion.contracts.models.topology import (
    CapabilityCoverage,
)
from factorio_companion.domain.technology import (
    TechnologySpec,
)

GENERIC_PRODUCTION_CAPABILITY = "generic-production-v1"


@dataclass(frozen=True)
class CoverageReport:
    capability_fingerprint: str
    records: tuple[CapabilityCoverage, ...]

    @property
    def summary(self) -> dict[str, int]:
        counts = Counter(record.support_status for record in self.records)
        return {name: counts[name] for name in sorted(counts)}

    def page(self, cursor: int = 0, limit: int = 100) -> dict[str, Any]:
        start = max(0, int(cursor))
        size = max(1, min(200, int(limit)))
        end = min(len(self.records), start + size)
        return {
            "ok": True,
            "capability_fingerprint": self.capability_fingerprint,
            "summary": self.summary,
            "coverage": [
                record.to_dict() for record in self.records[start:end]
            ],
            "next_cursor": end if end < len(self.records) else None,
        }


def classify_capability_coverage(
    catalog: dict[str, Any],
    technologies: Iterable[TechnologySpec] = (),
    *,
    capability_fingerprint: str = "",
) -> CoverageReport:
    unlocks: dict[str, set[str]] = defaultdict(set)
    for technology in technologies:
        for effect in technology.effects:
            effect_type = str(effect.get("type", ""))
            recipe = str(
                effect.get("recipe")
                or effect.get("name")
                or effect.get("recipe_name")
                or ""
            )
            if effect_type in {"unlock-recipe", "unlock_recipe"} and recipe:
                unlocks[recipe].add(technology.name)

    machine_types_by_category: dict[str, set[str]] = defaultdict(set)
    for machine in catalog.get("machines", []):
        if not machine.get("available", True):
            continue
        machine_type = str(
            machine.get("entity_type")
            or machine.get("type")
            or "assembling-machine"
        )
        if machine_type == "furnace" and _footprint(machine) == (3, 3):
            # Laid out exactly like an assembling machine of the same size.
            machine_type = "furnace-3x3"
        for category in (
            machine.get("categories")
            or [machine.get("category", "crafting")]
        ):
            machine_types_by_category[str(category)].add(machine_type)
    available_categories = {
        category
        for category in machine_types_by_category
    }
    item_by_name = {
        str(item.get("name", "")): item
        for item in catalog.get("items", [])
        if item.get("name")
    }

    records: list[CapabilityCoverage] = []
    for recipe in catalog.get("recipes", []):
        records.append(
            _classify_recipe(
                recipe,
                available_categories,
                machine_types_by_category,
                item_by_name,
                tuple(sorted(unlocks.get(str(recipe.get("name", "")), set()))),
            )
        )
    for entity in catalog.get("entities", []):
        records.append(_classify_entity(entity))
    records.sort(
        key=lambda record: (
            record.prototype_type,
            record.prototype,
            record.mechanic_family,
        )
    )
    return CoverageReport(capability_fingerprint, tuple(records))


def generic_recipe_supported(
    recipe: dict[str, Any],
    catalog: dict[str, Any],
) -> tuple[bool, str]:
    report = classify_capability_coverage(
        {
            **catalog,
            "recipes": [recipe],
        }
    )
    name = str(recipe.get("name", ""))
    record = next(
        (
            value
            for value in report.records
            if value.prototype_type == "recipe"
            and value.prototype == name
        ),
        None,
    )
    if record is None:
        return False, f"recipe {name or '<unnamed>'} was not classified"
    return record.support_status == "supported", record.unsupported_reason


def _classify_recipe(
    recipe: dict[str, Any],
    available_categories: set[str],
    machine_types_by_category: dict[str, set[str]],
    item_by_name: dict[str, dict[str, Any]],
    required_technologies: tuple[str, ...],
) -> CapabilityCoverage:
    name = str(recipe.get("name", ""))
    base = {
        "prototype": name,
        "prototype_type": "recipe",
        "required_technologies": required_technologies,
    }
    if not name:
        return CapabilityCoverage(
            **base,
            mechanic_family="invalid",
            support_status="unsupported",
            unsupported_reason="recipe has no prototype name",
        )
    if not recipe.get("enabled", True):
        return CapabilityCoverage(
            **base,
            mechanic_family="technology-locked",
            support_status="unavailable",
            unsupported_reason="recipe is not currently enabled",
        )

    ingredients = tuple(recipe.get("ingredients") or ())
    products = tuple(recipe.get("products") or ())
    if not products:
        return CapabilityCoverage(
            **base,
            mechanic_family="invalid",
            support_status="unsupported",
            unsupported_reason="recipe has no products",
        )
    if len(products) != 1:
        return CapabilityCoverage(
            **base,
            mechanic_family="multi-output",
            support_status="specialized",
            unsupported_reason=(
                "rates are solved for multi-output recipes, but no layout "
                "carries a second output away from the machine yet"
            ),
        )
    product = products[0]
    probabilistic = float(product.get("probability", 1) or 1) != 1 or (
        product.get("amount_min") is not None
        and product.get("amount_min") != product.get("amount_max")
    )
    if _has_temperature_constraint(product):
        return CapabilityCoverage(
            **base,
            mechanic_family="temperature",
            support_status="specialized",
            unsupported_reason=(
                "a product made at a set temperature requires a managed "
                "fluid output capability"
            ),
        )
    temperature_inputs = any(
        _has_temperature_constraint(ingredient) for ingredient in ingredients
    )
    has_catalyst = _has_catalyst_metadata(product) or any(
        _has_catalyst_metadata(ingredient)
        for ingredient in ingredients
    )
    if recipe.get("surface_conditions"):
        return CapabilityCoverage(
            **base,
            mechanic_family="surface-conditioned",
            support_status="specialized",
            unsupported_reason="surface-conditioned recipes require a planetary capability",
        )
    categories = [
        str(value)
        for value in (
            recipe.get("categories") or [recipe.get("category", "crafting")]
        )
    ]
    # A 2.1 recipe may list several crafting categories; any one with an
    # available machine makes it craftable.
    category = next(
        (value for value in categories if value in available_categories),
        categories[0],
    )
    machine_types_by_category = {
        **machine_types_by_category,
        category: set().union(
            *(machine_types_by_category.get(value, set()) for value in categories)
        ),
    }
    if "recycl" in category.lower() or "recycl" in name.lower():
        return CapabilityCoverage(
            **base,
            mechanic_family="recycling",
            support_status="specialized",
            unsupported_reason="recycling requires deterministic return accounting",
        )
    if category not in available_categories:
        return CapabilityCoverage(
            **base,
            mechanic_family="missing-machine",
            support_status="unsupported",
            unsupported_reason=(
                f"no currently available machine supports category {category}"
            ),
        )
    if str(product.get("type", "item")) == "fluid":
        return CapabilityCoverage(
            **base,
            mechanic_family="fluid-output",
            support_status="specialized",
            unsupported_reason=(
                "fluid products require a managed output tank capability"
            ),
        )
    supported_machine_types = (
        machine_types_by_category.get(category, set())
        & {"assembling-machine", "furnace-3x3"}
    )
    if not supported_machine_types:
        machine_types = ", ".join(
            sorted(machine_types_by_category.get(category, set()))
        )
        return CapabilityCoverage(
            **base,
            mechanic_family="specialized-machine",
            support_status="specialized",
            unsupported_reason=(
                f"category {category} currently requires "
                f"{machine_types or 'an unsupported machine type'}"
            ),
        )

    material_types = {
        str(value.get("type", "item"))
        for value in (*ingredients, product)
    }
    unsupported_types = sorted(material_types - {"item", "fluid"})
    if unsupported_types:
        return CapabilityCoverage(
            **base,
            mechanic_family="unsupported-material",
            support_status="unsupported",
            unsupported_reason=(
                "unsupported material types: " + ", ".join(unsupported_types)
            ),
        )
    if any(float(value.get("amount", 0) or 0) <= 0 for value in ingredients):
        return CapabilityCoverage(
            **base,
            mechanic_family="invalid",
            support_status="unsupported",
            unsupported_reason="ingredient amounts must be fixed and positive",
        )
    if float(product.get("amount", 0) or 0) <= 0:
        return CapabilityCoverage(
            **base,
            mechanic_family="invalid",
            support_status="unsupported",
            unsupported_reason="product amount must be fixed and positive",
        )

    material_names = {
        str(value.get("name", "")) for value in (*ingredients, product)
    }
    if any(
        bool(item_by_name.get(material, {}).get("spoil_ticks", 0))
        for material in material_names
    ):
        return CapabilityCoverage(
            **base,
            mechanic_family="spoilage",
            support_status="specialized",
            unsupported_reason="spoilable materials require age-aware logistics",
        )

    has_fluid = "fluid" in material_types
    return CapabilityCoverage(
        **base,
        mechanic_family=(
            "catalyst-no-productivity"
            if has_catalyst
            else "generic-chance-output"
            if probabilistic
            else "generic-temperature-input"
            if temperature_inputs
            else "generic-solid-fluid"
            if has_fluid
            else "generic-solid"
        ),
        support_status="supported",
        capability_id=GENERIC_PRODUCTION_CAPABILITY,
    )


def _classify_entity(entity: dict[str, Any]) -> CapabilityCoverage:
    name = str(entity.get("name", ""))
    entity_type = str(
        entity.get("type") or entity.get("entity_type") or ""
    )
    family_by_type = {
        "accumulator": "power-storage",
        "agricultural-tower": "agriculture",
        "ammo-turret": "military",
        "arithmetic-combinator": "circuit-network",
        "artillery-turret": "military",
        "assembling-machine": "generic-production",
        "asteroid-collector": "space-platform",
        "beacon": "modules",
        "boiler": "thermal-power",
        "burner-generator": "power-generation",
        "car": "vehicles",
        "cargo-bay": "space-logistics",
        "cargo-landing-pad": "space-logistics",
        "constant-combinator": "circuit-network",
        "construction-robot": "robot-logistics",
        "decider-combinator": "circuit-network",
        "display-panel": "circuit-network",
        "electric-energy-interface": "test-fixture",
        "electric-turret": "military",
        "furnace": "generic-production",
        "fluid-turret": "military",
        "fusion-generator": "fusion-power",
        "fusion-reactor": "fusion-power",
        "gate": "military",
        "generator": "power-generation",
        "heat-interface": "test-fixture",
        "heat-pipe": "thermal-power",
        "infinity-cargo-wagon": "test-fixture",
        "infinity-container": "test-fixture",
        "infinity-pipe": "test-fixture",
        "rocket-silo": "rocket",
        "inserter": "item-logistics",
        "transport-belt": "item-logistics",
        "underground-belt": "item-logistics",
        "splitter": "item-logistics",
        "loader": "item-logistics",
        "loader-1x1": "item-logistics",
        "lane-splitter": "item-logistics",
        "linked-belt": "linked-logistics",
        "pipe": "fluid-logistics",
        "pipe-to-ground": "fluid-logistics",
        "pump": "fluid-logistics",
        "valve": "fluid-logistics",
        "storage-tank": "fluid-logistics",
        "offshore-pump": "fluid-logistics",
        "electric-pole": "power",
        "mining-drill": "mining",
        "container": "storage",
        "logistic-container": "storage",
        "linked-container": "linked-logistics",
        "proxy-container": "internal-logistics",
        "lab": "research",
        "lamp": "circuit-network",
        "land-mine": "military",
        "lightning-attractor": "planetary-power",
        "logistic-robot": "robot-logistics",
        "plant": "agriculture",
        "power-switch": "circuit-network",
        "programmable-speaker": "circuit-network",
        "radar": "military",
        "reactor": "nuclear-power",
        "roboport": "robot-logistics",
        "selector-combinator": "circuit-network",
        "simple-entity-with-force": "placeable-structure",
        "simple-entity-with-owner": "placeable-structure",
        "solar-panel": "power-generation",
        "space-platform-hub": "space-platform",
        "spider-vehicle": "vehicles",
        "thruster": "space-platform",
        "wall": "military",
        "train-stop": "rail",
        "rail-signal": "rail",
        "rail-chain-signal": "rail",
        "locomotive": "rail",
        "cargo-wagon": "rail",
        "fluid-wagon": "rail",
        "artillery-wagon": "military",
        "straight-rail": "rail",
        "curved-rail-a": "rail",
        "curved-rail-b": "rail",
        "half-diagonal-rail": "rail",
        "elevated-straight-rail": "rail",
        "elevated-curved-rail-a": "rail",
        "elevated-curved-rail-b": "rail",
        "elevated-half-diagonal-rail": "rail",
        "rail-ramp": "rail",
        "rail-support": "rail",
        "legacy-straight-rail": "rail",
        "legacy-curved-rail": "rail",
    }
    family = family_by_type.get(entity_type)
    if family is None:
        return CapabilityCoverage(
            name,
            "entity",
            "unclassified-mechanic",
            "unsupported",
            unsupported_reason=(
                f"no deterministic capability handles entity type {entity_type}"
            ),
        )
    status = "supported"
    capability_id = family
    specialized_families = {
        "agriculture",
        "circuit-network",
        "fusion-power",
        "internal-logistics",
        "linked-logistics",
        "military",
        "modules",
        "nuclear-power",
        "planetary-power",
        "placeable-structure",
        "power-generation",
        "power-storage",
        "rail",
        "robot-logistics",
        "rocket",
        "space-logistics",
        "space-platform",
        "test-fixture",
        "thermal-power",
        "vehicles",
    }
    if family in specialized_families:
        status = "specialized"
        capability_id = ""
    if not entity.get("available", True):
        status = "unavailable"
    return CapabilityCoverage(
        name,
        "entity",
        family,
        status,
        capability_id=capability_id,
        unsupported_reason=(
            "placement item is not currently available"
            if status == "unavailable"
            else ""
        ),
    )


def _has_temperature_constraint(value: dict[str, Any]) -> bool:
    return any(
        value.get(key) is not None
        for key in (
            "temperature",
            "minimum_temperature",
            "maximum_temperature",
        )
    )


def _has_catalyst_metadata(value: dict[str, Any]) -> bool:
    return any(
        float(value.get(key, 0) or 0) > 0
        for key in (
            "catalyst_amount",
            "ignored_by_productivity",
        )
    )


def _footprint(machine: dict[str, Any]) -> tuple[int, int] | None:
    box = machine.get("collision_box") or {}
    left_top = box.get("left_top") or box.get("left-top")
    right_bottom = box.get("right_bottom") or box.get("right-bottom")
    if not left_top or not right_bottom:
        return None
    return (
        math.ceil(float(right_bottom.get("x", 0)) - float(left_top.get("x", 0))),
        math.ceil(float(right_bottom.get("y", 0)) - float(left_top.get("y", 0))),
    )
