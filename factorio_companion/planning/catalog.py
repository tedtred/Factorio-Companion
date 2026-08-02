from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from factorio_companion.models import Position


@dataclass(frozen=True)
class RecipeIngredient:
    name: str
    amount: float
    type: str = "item"
    fluidbox_index: int = 0
    minimum_temperature: float | None = None
    maximum_temperature: float | None = None
    catalyst_amount: float = 0.0


@dataclass(frozen=True)
class RecipeProduct:
    name: str
    amount: float
    type: str = "item"
    probability: float = 1.0
    fluidbox_index: int = 0
    temperature: float | None = None
    catalyst_amount: float = 0.0


@dataclass(frozen=True)
class RecipeSpec:
    name: str
    energy: float
    category: str
    ingredients: tuple[RecipeIngredient, ...]
    products: tuple[RecipeProduct, ...]
    enabled: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RecipeSpec:
        categories = data.get("categories") or [data.get("category", "crafting")]
        return cls(
            name=str(data["name"]),
            energy=max(0.001, float(data.get("energy", 0.5))),
            category=str(categories[0] if categories else "crafting"),
            ingredients=tuple(
                RecipeIngredient(
                    name=str(item.get("name", "")),
                    amount=float(item.get("amount", 1)),
                    type=str(item.get("type", "item")),
                    fluidbox_index=int(item.get("fluidbox_index", 0) or 0),
                    minimum_temperature=(
                        float(item["minimum_temperature"])
                        if item.get("minimum_temperature") is not None
                        else None
                    ),
                    maximum_temperature=(
                        float(item["maximum_temperature"])
                        if item.get("maximum_temperature") is not None
                        else None
                    ),
                    catalyst_amount=float(item.get("catalyst_amount", 0) or 0),
                )
                for item in data.get("ingredients", [])
                if item.get("name")
            ),
            products=tuple(
                RecipeProduct(
                    name=str(item.get("name", "")),
                    amount=float(item.get("amount", item.get("amount_min", 1))),
                    type=str(item.get("type", "item")),
                    probability=float(item.get("probability", 1)),
                    fluidbox_index=int(item.get("fluidbox_index", 0) or 0),
                    temperature=(
                        float(item["temperature"])
                        if item.get("temperature") is not None
                        else None
                    ),
                    catalyst_amount=float(item.get("catalyst_amount", 0) or 0),
                )
                for item in data.get("products", [])
                if item.get("name")
            ),
            enabled=bool(data.get("enabled", True)),
        )


@dataclass(frozen=True)
class MachineSpec:
    name: str
    item: str
    crafting_speed: float
    categories: tuple[str, ...]
    width: int = 3
    height: int = 3
    energy_usage_kw: float = 0.0
    available: bool = True
    entity_type: str = "assembling-machine"
    fluidboxes: tuple[FluidBoxSpec, ...] = ()
    rocket_parts_required: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MachineSpec:
        collision = data.get("collision_box") or {}
        left_top = (
            collision.get("left_top")
            or collision.get("left-top")
            or {"x": -1.4, "y": -1.4}
        )
        right_bottom = (
            collision.get("right_bottom")
            or collision.get("right-bottom")
            or {"x": 1.4, "y": 1.4}
        )
        width = max(
            1,
            math.ceil(
                float(right_bottom.get("x", 1.4)) - float(left_top.get("x", -1.4))
            ),
        )
        height = max(
            1,
            math.ceil(
                float(right_bottom.get("y", 1.4)) - float(left_top.get("y", -1.4))
            ),
        )
        return cls(
            name=str(data["name"]),
            item=str(data.get("item") or data.get("place_item") or data["name"]),
            crafting_speed=max(0.01, float(data.get("crafting_speed", 1))),
            categories=tuple(
                str(value) for value in data.get("categories", ["crafting"])
            ),
            width=width,
            height=height,
            energy_usage_kw=float(data.get("energy_usage_kw", 0)),
            available=bool(data.get("available", True)),
            entity_type=str(
                data.get("entity_type", data.get("type", "assembling-machine"))
            ),
            fluidboxes=tuple(
                FluidBoxSpec.from_dict(value) for value in data.get("fluidboxes", [])
            ),
            rocket_parts_required=max(
                0,
                int(data.get("rocket_parts_required", 0) or 0),
            ),
        )


@dataclass(frozen=True)
class ItemSpec:
    name: str
    stack_size: int = 100
    available: bool = True
    spoil_ticks: int = 0
    spoil_result: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ItemSpec:
        return cls(
            name=str(data["name"]),
            stack_size=max(1, int(data.get("stack_size", 100))),
            available=bool(data.get("available", True)),
            spoil_ticks=max(0, int(data.get("spoil_ticks", 0) or 0)),
            spoil_result=str(data.get("spoil_result", "") or ""),
        )


@dataclass(frozen=True)
class FluidConnectionSpec:
    positions: tuple[Position, ...]
    connection_type: str = "normal"
    flow_direction: str = "input-output"
    direction: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FluidConnectionSpec:
        return cls(
            positions=tuple(
                Position.from_dict(value) for value in data.get("positions", [])
            ),
            connection_type=str(data.get("connection_type", "normal")),
            flow_direction=str(data.get("flow_direction", "input-output")),
            direction=int(data.get("direction", 0)),
        )


@dataclass(frozen=True)
class FluidBoxSpec:
    index: int
    production_type: str
    filter: str = ""
    pipe_connections: tuple[FluidConnectionSpec, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FluidBoxSpec:
        return cls(
            index=int(data.get("index", 0)),
            production_type=str(data.get("production_type", "input-output")),
            filter=str(data.get("filter", "")),
            pipe_connections=tuple(
                FluidConnectionSpec.from_dict(value)
                for value in data.get("pipe_connections", [])
            ),
        )


@dataclass(frozen=True)
class EntitySpec:
    name: str
    item: str
    type: str
    available: bool = True
    supply_area_distance: float = 0.0
    max_wire_distance: float = 0.0
    belt_speed: float = 0.0
    inserter_rotation_speed: float = 0.0
    inserter_extension_speed: float = 0.0
    mining_speed: float = 0.0
    fluidboxes: tuple[FluidBoxSpec, ...] = ()
    width: int = 1
    height: int = 1

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EntitySpec:
        collision = data.get("collision_box") or {}
        left_top = (
            collision.get("left_top")
            or collision.get("left-top")
            or {"x": -0.4, "y": -0.4}
        )
        right_bottom = (
            collision.get("right_bottom")
            or collision.get("right-bottom")
            or {"x": 0.4, "y": 0.4}
        )
        return cls(
            name=str(data["name"]),
            item=str(data.get("item") or data["name"]),
            type=str(data.get("type", "")),
            available=bool(data.get("available", True)),
            supply_area_distance=float(data.get("supply_area_distance", 0)),
            max_wire_distance=float(data.get("max_wire_distance", 0)),
            belt_speed=float(data.get("belt_speed", 0)),
            inserter_rotation_speed=float(data.get("inserter_rotation_speed", 0)),
            inserter_extension_speed=float(data.get("inserter_extension_speed", 0)),
            mining_speed=float(data.get("mining_speed", 0)),
            fluidboxes=tuple(
                FluidBoxSpec.from_dict(value) for value in data.get("fluidboxes", [])
            ),
            width=max(
                1,
                math.ceil(
                    float(right_bottom.get("x", 0.4)) - float(left_top.get("x", -0.4))
                ),
            ),
            height=max(
                1,
                math.ceil(
                    float(right_bottom.get("y", 0.4)) - float(left_top.get("y", -0.4))
                ),
            ),
        )


@dataclass(frozen=True)
class ResourceSpec:
    name: str
    mining_time: float
    products: tuple[RecipeProduct, ...]
    category: str = "basic-solid"
    required_fluid: str = ""
    fluid_amount: float = 0.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ResourceSpec:
        return cls(
            name=str(data["name"]),
            mining_time=max(0.001, float(data.get("mining_time", 1))),
            products=tuple(
                RecipeProduct(
                    name=str(value.get("name", "")),
                    amount=float(value.get("amount", value.get("amount_min", 1))),
                    type=str(value.get("type", "item")),
                    probability=float(value.get("probability", 1)),
                    fluidbox_index=int(value.get("fluidbox_index", 0) or 0),
                )
                for value in data.get("products", [])
                if value.get("name")
            ),
            category=str(data.get("category", "basic-solid")),
            required_fluid=str(data.get("required_fluid", "")),
            fluid_amount=max(0.0, float(data.get("fluid_amount", 0) or 0)),
        )


@dataclass
class PrototypeCatalog:
    recipes: dict[str, RecipeSpec] = field(default_factory=dict)
    machines: dict[str, MachineSpec] = field(default_factory=dict)
    items: dict[str, ItemSpec] = field(default_factory=dict)
    entities: dict[str, EntitySpec] = field(default_factory=dict)
    resources: dict[str, ResourceSpec] = field(default_factory=dict)
    strict_machines: bool = False
    strict_entities: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> PrototypeCatalog:
        data = data or {}
        recipes = {
            recipe.name: recipe
            for recipe in (
                RecipeSpec.from_dict(item) for item in data.get("recipes", [])
            )
        }
        machines = {
            machine.name: machine
            for machine in (
                MachineSpec.from_dict(item) for item in data.get("machines", [])
            )
        }
        items = {
            item.name: item
            for item in (ItemSpec.from_dict(value) for value in data.get("items", []))
        }
        entities = {
            entity.name: entity
            for entity in (
                EntitySpec.from_dict(value) for value in data.get("entities", [])
            )
        }
        resources = {
            resource.name: resource
            for resource in (
                ResourceSpec.from_dict(value) for value in data.get("resources", [])
            )
        }
        catalog = cls(
            recipes=recipes,
            machines=machines,
            items=items,
            entities=entities,
            resources=resources,
            strict_machines=bool(data.get("machines")),
            strict_entities=bool(data.get("entities")),
        )
        if not catalog.strict_machines:
            catalog._add_fallbacks()
        return catalog

    def recipe_for_product(self, product: str) -> RecipeSpec | None:
        candidates = [
            recipe
            for recipe in self.recipes.values()
            if recipe.enabled and any(item.name == product for item in recipe.products)
        ]
        candidates.sort(
            key=lambda recipe: (recipe.name != product, recipe.energy, recipe.name)
        )
        return candidates[0] if candidates else None

    def machines_for_category(
        self,
        category: str,
        surface: str,
    ) -> tuple[MachineSpec, ...]:
        candidates = [
            machine
            for machine in self.machines.values()
            if machine.available
            and machine.name != "character"
            and category in machine.categories
        ]
        if "platform" in surface:
            platform_candidates = [
                machine
                for machine in candidates
                if "space" in machine.name or "crusher" in machine.name
            ]
            if platform_candidates:
                candidates = platform_candidates
        candidates.sort(key=lambda machine: machine.name)
        if candidates:
            return tuple(candidates)
        if self.strict_machines:
            raise ValueError(
                f"no currently available machine can craft category {category}"
            )
        return (
            MachineSpec(
                "assembling-machine-2",
                "assembling-machine-2",
                0.75,
                (category,),
            ),
        )

    def machine_for_category(self, category: str, surface: str) -> MachineSpec:
        candidates = list(self.machines_for_category(category, surface))
        candidates.sort(
            key=lambda machine: (
                -machine.crafting_speed,
                machine.energy_usage_kw,
                machine.name,
            )
        )
        return candidates[0]

    def _add_fallbacks(self) -> None:
        fallback_machines = [
            MachineSpec(
                "assembling-machine-2",
                "assembling-machine-2",
                0.75,
                ("crafting", "advanced-crafting"),
            ),
            MachineSpec(
                "electric-furnace", "electric-furnace", 2.0, ("smelting",), 3, 3, 180
            ),
            MachineSpec(
                "chemical-plant", "chemical-plant", 1.0, ("chemistry",), 3, 3, 210
            ),
            MachineSpec(
                "biochamber",
                "biochamber",
                2.0,
                ("organic", "organic-or-assembling"),
                5,
                5,
                500,
            ),
            MachineSpec("crusher", "crusher", 1.0, ("crushing",), 4, 4, 500),
        ]
        for machine in fallback_machines:
            self.machines.setdefault(machine.name, machine)

    def stack_size(self, item: str) -> int:
        return self.items.get(item, ItemSpec(item)).stack_size
