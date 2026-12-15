from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from factorio_companion.models import Position

FRESH_BOOTSTRAP_PLANNER_VERSION = "fresh-bootstrap-v1"
BOOTSTRAP_RADIUS = 384
SURVEY_SECTOR_RADIUS = 96
TEMPORARY_FURNACE_COUNT = 8
STEAM_FUEL_RESERVE = 200
STEAM_FUEL_PRIME = 5
STEAM_FUEL_OPERATING_TARGET = 700
STEAM_FUEL_DELIVERY_STEP = 100
REQUIRED_STARTING_RESOURCES = frozenset({"coal", "copper-ore", "iron-ore", "stone"})
DEFAULT_DEPOT_STOCK = {
    "electric-mining-drill": 6,
    "inserter": 24,
    "long-handed-inserter": 12,
    "small-electric-pole": 48,
    "stone-furnace": 12,
    "transport-belt": 160,
    "wooden-chest": 16,
}
BOOTSTRAP_MATERIAL_BUDGET = {
    "boiler": 1,
    "burner-inserter": 8,
    "burner-mining-drill": 1,
    "electric-mining-drill": 8,
    "inserter": 48,
    "lab": 1,
    "long-handed-inserter": 24,
    "offshore-pump": 1,
    "pipe": 64,
    "small-electric-pole": 120,
    "steam-engine": 2,
    "stone-furnace": 24,
    "transport-belt": 600,
    "wooden-chest": 32,
}


class FreshBootstrapError(ValueError):
    pass


@dataclass(frozen=True)
class BootstrapSite:
    center: Position
    bounds: dict[str, float]
    offshore_pump: dict[str, Any]
    resource_patch_ids: tuple[str, ...]
    score: tuple[float, int, float, float, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "center": self.center.to_dict(),
            "bounds": dict(self.bounds),
            "offshore_pump": dict(self.offshore_pump),
            "resource_patch_ids": list(self.resource_patch_ids),
            "score": list(self.score),
        }


@dataclass(frozen=True)
class CraftStep:
    recipe: str
    item: str
    craft_count: int
    output_amount: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "recipe": self.recipe,
            "item": self.item,
            "craft_count": self.craft_count,
            "output_amount": self.output_amount,
        }


@dataclass(frozen=True)
class HandCraftProjection:
    targets: dict[str, int]
    boundary_items: dict[str, int]
    steps: tuple[CraftStep, ...]
    projected_inventory: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "targets": dict(self.targets),
            "boundary_items": dict(self.boundary_items),
            "steps": [value.to_dict() for value in self.steps],
            "projected_inventory": dict(self.projected_inventory),
        }
