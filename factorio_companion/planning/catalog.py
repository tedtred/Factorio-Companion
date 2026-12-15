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
    amount_min: float | None = None
    amount_max: float | None = None
    extra_count_fraction: float = 0.0

    @property
    def expected_amount(self) -> float:
        """Long-run average yield per craft, including chance and ranges."""
        base = self.amount
        if self.amount_min is not None and self.amount_max is not None:
            base = (self.amount_min + self.amount_max) / 2
        return self.probability * (base + self.extra_count_fraction)

    @classmethod
    def from_dict(cls, item: dict[str, Any]) -> RecipeProduct:
        amount_min = item.get("amount_min")
        amount_max = item.get("amount_max")
        return cls(
            name=str(item.get("name", "")),
            amount=float(item.get("amount", amount_min if amount_min is not None else 1)),
            type=str(item.get("type", "item")),
            probability=float(item.get("probability", 1)),
            fluidbox_index=int(item.get("fluidbox_index", 0) or 0),
            temperature=(
                float(item["temperature"])
                if item.get("temperature") is not None
                else None
            ),
            catalyst_amount=float(item.get("catalyst_amount", 0) or 0),
            amount_min=float(amount_min) if amount_min is not None else None,
            amount_max=float(amount_max) if amount_max is not None else None,
            extra_count_fraction=float(item.get("extra_count_fraction", 0) or 0),
        )


@dataclass(frozen=True)
class RecipeSpec:
    name: str
    energy: float
    category: str
    ingredients: tuple[RecipeIngredient, ...]
    products: tuple[RecipeProduct, ...]
    enabled: bool = True
    categories: tuple[str, ...] = ()
    hidden: bool = False
    surface_conditions: tuple[dict[str, Any], ...] = ()

    @property
    def all_categories(self) -> tuple[str, ...]:
        return self.categories or (self.category,)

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
                RecipeProduct.from_dict(item)
                for item in data.get("products", [])
                if item.get("name")
            ),
            categories=tuple(str(value) for value in categories) or ("crafting",),
            hidden=bool(data.get("hidden", False)),
            surface_conditions=tuple(
                dict(value) for value in data.get("surface_conditions") or ()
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
    energy_source: str = "electric"
    fuel_categories: tuple[str, ...] = ()
    fixed_recipe: str = ""
    hidden: bool = False

    @property
    def burns_fuel(self) -> bool:
        return self.energy_source == "burner"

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
            energy_source=str(data.get("energy_source") or "electric"),
            fuel_categories=tuple(
                str(value) for value in data.get("fuel_categories") or ()
            ),
            fixed_recipe=str(data.get("fixed_recipe") or ""),
            hidden=bool(data.get("hidden", False)),
        )


@dataclass(frozen=True)
class ItemSpec:
    name: str
    stack_size: int = 100
    available: bool = True
    spoil_ticks: int = 0
    spoil_result: str = ""
    fuel_value_kj: float = 0.0
    fuel_categories: tuple[str, ...] = ()
    burnt_result: str = ""
    localised_name: str = ""
    ammo_category: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ItemSpec:
        return cls(
            name=str(data["name"]),
            ammo_category=str(data.get("ammo_category") or ""),
            stack_size=max(1, int(data.get("stack_size", 100))),
            available=bool(data.get("available", True)),
            spoil_ticks=max(0, int(data.get("spoil_ticks", 0) or 0)),
            spoil_result=str(data.get("spoil_result", "") or ""),
            fuel_value_kj=max(0.0, float(data.get("fuel_value_kj", 0) or 0)),
            fuel_categories=tuple(
                str(value)
                for value in (
                    data.get("fuel_categories")
                    or ([data["fuel_category"]] if data.get("fuel_category") else [])
                )
            ),
            burnt_result=str(data.get("burnt_result", "") or ""),
            localised_name=str(data.get("localised_name", "") or ""),
        )


@dataclass(frozen=True)
class FluidSpec:
    name: str
    default_temperature: float = 15.0
    max_temperature: float = 15.0
    available: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FluidSpec:
        default = float(data.get("default_temperature", 15) or 0)
        return cls(
            name=str(data["name"]),
            default_temperature=default,
            max_temperature=float(data.get("max_temperature", default) or default),
            available=bool(data.get("available", True)),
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
    max_underground_distance: int = 0
    related_underground_belt: str = ""
    inserter_reach: float = 0.0
    inserter_bulk: bool = False
    inventory_size: int = 0
    energy_source: str = ""
    hidden: bool = False
    fluid_capacity: float = 0.0
    ammo_categories: tuple[str, ...] = ()
    # How a logistic chest takes part in a robot network, such as
    # "passive-provider" or "requester". Empty for everything else.
    logistic_mode: str = ""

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
            max_underground_distance=max(
                0, int(data.get("max_underground_distance", 0) or 0)
            ),
            related_underground_belt=str(data.get("related_underground_belt") or ""),
            inserter_reach=float(data.get("inserter_reach", 0) or 0),
            inserter_bulk=bool(data.get("inserter_bulk", False)),
            inventory_size=max(0, int(data.get("inventory_size", 0) or 0)),
            energy_source=str(data.get("energy_source") or ""),
            hidden=bool(data.get("hidden", False)),
            fluid_capacity=float(data.get("fluid_capacity", 0) or 0),
            ammo_categories=tuple(
                str(value) for value in data.get("ammo_categories") or ()
            ),
            logistic_mode=str(data.get("logistic_mode") or ""),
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
    fluids: dict[str, FluidSpec] = field(default_factory=dict)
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
        fluids = {
            fluid.name: fluid
            for fluid in (
                FluidSpec.from_dict(value) for value in data.get("fluids", [])
            )
        }
        catalog = cls(
            fluids=fluids,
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

    def recipes_for_product(
        self,
        product: str,
        kind: str | None = None,
    ) -> tuple[RecipeSpec, ...]:
        """Every enabled recipe that nets a positive amount of the product.

        The order is the planner's preference: the recipe named after the
        product first, then recipes that have a machine able to craft them,
        then the fastest, with the name as the final deterministic tiebreak.
        """
        candidates = []
        for recipe in self.recipes.values():
            if not recipe.enabled or recipe.hidden:
                continue
            produced = sum(
                item.expected_amount
                for item in recipe.products
                if item.name == product and (kind is None or item.type == kind)
            )
            consumed = sum(
                item.amount
                for item in recipe.ingredients
                if item.name == product and (kind is None or item.type == kind)
            )
            if produced - consumed > 1e-9:
                candidates.append(recipe)
        craftable = {
            category
            for machine in self.machines.values()
            if machine.available
            for category in machine.categories
        }
        candidates.sort(
            key=lambda recipe: (
                recipe.name != product,
                bool(craftable)
                and not any(value in craftable for value in recipe.all_categories),
                recipe.energy,
                recipe.name,
            )
        )
        return tuple(candidates)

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

    def machine_for_recipe(self, recipe: RecipeSpec, surface: str) -> MachineSpec:
        """Best currently placeable machine for a recipe, from prototypes.

        Machines locked to a different recipe and hidden helper machines are
        skipped. An electric machine is preferred over a fuel-burning one,
        then the fastest, then the one that draws the least power.
        """
        candidates: dict[str, MachineSpec] = {}
        failure: ValueError | None = None
        for category in recipe.all_categories:
            try:
                for machine in self.machines_for_category(category, surface):
                    candidates[machine.name] = machine
            except ValueError as exc:
                failure = failure or exc
        usable = [
            machine
            for machine in candidates.values()
            if not machine.hidden
            and machine.fixed_recipe in {"", recipe.name}
        ]
        if not usable:
            if failure is not None:
                raise failure
            raise ValueError(
                f"no currently available machine can craft {recipe.name}"
            )
        usable.sort(
            key=lambda machine: (
                (machine.width, machine.height) != (3, 3),
                machine.burns_fuel,
                -machine.crafting_speed,
                machine.energy_usage_kw,
                machine.name,
            )
        )
        return usable[0]

    def fuels_for(self, machine: MachineSpec) -> tuple[ItemSpec, ...]:
        """Items this fuel-burning machine accepts, best energy first."""
        values = [
            item
            for item in self.items.values()
            if item.fuel_value_kj > 0
            and any(value in machine.fuel_categories for value in item.fuel_categories)
        ]
        values.sort(key=lambda item: (-item.fuel_value_kj, item.name))
        return tuple(values)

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
