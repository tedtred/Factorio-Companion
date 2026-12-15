"""Typed read model of a factory that already exists in the save.

Every value is derived from live entities and prototypes by the mod, so the
model is identical for vanilla and modded content.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from .actions import Point
from .immutable import FrozenMap

CHUNK_SIZE = 32


class SiteOperation(StrEnum):
    REMOVE = "remove"
    UPGRADE = "upgrade"
    REPAIR = "repair"
    LOAD_AMMO = "load_ammo"
    LOAD_FUEL = "refuel"


@dataclass(frozen=True, slots=True)
class FactoryEntity:
    unit_number: int
    name: str
    type: str
    position: Point
    direction: int = 0
    health: float | None = None
    max_health: float | None = None
    companion_role: str = ""
    minable: bool = True
    item_count: int = 0
    ammo_count: int = 0
    ammo_name: str = ""
    ammo_categories: tuple[str, ...] = ()
    # What a vehicle's burner holds and which fuel categories it burns.
    fuel_count: int = 0
    fuel_name: str = ""
    fuel_categories: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.unit_number <= 0:
            raise ValueError("factory entity unit number is required")
        if not self.name or not self.type:
            raise ValueError("factory entity name and type are required")

    @property
    def missing_health(self) -> float:
        if self.health is None or self.max_health is None:
            return 0.0
        return max(0.0, self.max_health - self.health)

    @classmethod
    def from_wire(cls, data: Mapping[str, object]) -> FactoryEntity:
        health = data.get("health")
        max_health = data.get("max_health")
        return cls(
            unit_number=_integer(data.get("unit_number")),
            name=str(data.get("name", "")),
            type=str(data.get("type", "")),
            position=_point(data.get("position")),
            direction=_integer(data.get("direction")),
            health=None if health is None else _number(health),
            max_health=None if max_health is None else _number(max_health),
            companion_role=str(data.get("companion_role") or ""),
            minable=bool(data.get("minable", True)),
            item_count=_integer(data.get("item_count")),
            ammo_count=_integer(data.get("ammo_count")),
            ammo_name=str(data.get("ammo_name") or ""),
            ammo_categories=tuple(
                str(value) for value in _sequence(data.get("ammo_categories"))
            ),
            fuel_count=_integer(data.get("fuel_count")),
            fuel_name=str(data.get("fuel_name") or ""),
            fuel_categories=tuple(
                str(value) for value in _sequence(data.get("fuel_categories"))
            ),
        )


@dataclass(frozen=True, slots=True)
class UpgradeStep:
    name: str
    item: str


@dataclass(frozen=True, slots=True)
class RepairTool:
    name: str
    durability: float


@dataclass(frozen=True, slots=True)
class AmmoItem:
    """An ammunition item, its category, and how many the depots hold."""

    name: str
    category: str
    stock: int = 0
    # Every category the item belongs to, when it has more than one (fuel in
    # Factorio 2.1). Empty means just ``category``.
    categories: tuple[str, ...] = ()

    def fits(self, accepted: tuple[str, ...]) -> bool:
        own = self.categories or (self.category,)
        return any(value in accepted for value in own)


@dataclass(frozen=True, slots=True)
class SupplyDepot:
    unit_number: int
    name: str
    position: Point

    @classmethod
    def from_wire(cls, data: Mapping[str, object]) -> SupplyDepot:
        return cls(
            unit_number=_integer(data.get("unit_number")),
            name=str(data.get("name") or data.get("entity_name") or ""),
            position=_point(data.get("position")),
        )


@dataclass(frozen=True, slots=True)
class FactoryScan:
    """Entities selected for one piece of site work, with prototype facts."""

    surface: str
    force: str
    center: Point
    radius: float
    tick: int
    entities: tuple[FactoryEntity, ...] = ()
    upgrade_chains: FrozenMap[str, tuple[UpgradeStep, ...]] = FrozenMap()
    # Same-size entities of the same fast-replace group, for a swap the game
    # names no upgrade for (burner inserter to inserter).
    replacements: FrozenMap[str, tuple[UpgradeStep, ...]] = FrozenMap()
    repair_tools: tuple[RepairTool, ...] = ()
    ammo_items: tuple[AmmoItem, ...] = ()
    # Fuel items with their fuel category and depot stock (vehicles mode).
    fuel_items: tuple[AmmoItem, ...] = ()

    @classmethod
    def from_wire(
        cls,
        data: Mapping[str, object],
        entities: Sequence[Mapping[str, object]],
    ) -> FactoryScan:
        def steps_by_name(key: str) -> FrozenMap[str, tuple[UpgradeStep, ...]]:
            return FrozenMap(
                (
                    name,
                    tuple(
                        UpgradeStep(
                            str(_mapping(step).get("name", "")),
                            str(_mapping(step).get("item", "")),
                        )
                        for step in _sequence(steps)
                    ),
                )
                for name, steps in sorted(_mapping(data.get(key)).items())
            )

        def loadable(key: str) -> tuple[AmmoItem, ...]:
            return tuple(
                AmmoItem(
                    str(_mapping(item).get("name", "")),
                    str(_mapping(item).get("category", "")),
                    _integer(_mapping(item).get("stock")),
                    _extra_categories(_mapping(item)),
                )
                for item in _sequence(data.get(key))
                if str(_mapping(item).get("name", ""))
            )

        return cls(
            surface=str(data.get("surface", "nauvis")),
            force=str(data.get("force", "player")),
            center=_point(data.get("center")),
            radius=_number(data.get("radius")),
            tick=_integer(data.get("tick")),
            entities=tuple(
                sorted(
                    (FactoryEntity.from_wire(value) for value in entities),
                    key=lambda value: value.unit_number,
                )
            ),
            upgrade_chains=steps_by_name("upgrade_chains"),
            replacements=steps_by_name("replacements"),
            repair_tools=tuple(
                RepairTool(
                    str(_mapping(tool).get("name", "")),
                    _number(_mapping(tool).get("durability")),
                )
                for tool in _sequence(data.get("repair_tools"))
                if str(_mapping(tool).get("name", ""))
            ),
            ammo_items=loadable("ammo_items"),
            fuel_items=loadable("fuel_items"),
        )


@dataclass(frozen=True, slots=True)
class StoredMaterial:
    unit_number: int
    name: str
    position: Point
    contents: FrozenMap[str, float]
    companion_role: str = ""


@dataclass(frozen=True, slots=True)
class SourceCandidate:
    """An unregistered chest or tank the companion could draw from."""

    kind: str
    unit_number: int
    entity_name: str
    position: Point
    material: str
    amount: float
    rate_per_minute: float
    basis: str
    sustained: bool
    distance: float = 0.0

    def __post_init__(self) -> None:
        if self.kind not in {"item", "fluid"}:
            raise ValueError("source candidate kind must be item or fluid")
        if self.unit_number <= 0 or not self.material:
            raise ValueError("source candidate identity and material are required")

    @classmethod
    def item_from_wire(cls, data: Mapping[str, object]) -> SourceCandidate:
        return cls(
            kind="item",
            unit_number=_integer(data.get("unit_number")),
            entity_name=str(data.get("entity_name", "")),
            position=_point(data.get("position")),
            material=str(data.get("item", "")),
            amount=_number(data.get("count")),
            rate_per_minute=_number(data.get("rate_per_minute")),
            basis=str(data.get("basis", "stock")),
            sustained=bool(data.get("sustained", False)),
            distance=_number(data.get("distance")),
        )

    @classmethod
    def fluid_from_wire(cls, data: Mapping[str, object]) -> SourceCandidate:
        return cls(
            kind="fluid",
            unit_number=_integer(data.get("unit_number")),
            entity_name=str(data.get("entity_name", "")),
            position=_point(data.get("position")),
            material=str(data.get("fluid", "")),
            amount=_number(data.get("amount")),
            rate_per_minute=_number(data.get("rate_per_minute")),
            basis=str(data.get("basis", "stock")),
            sustained=bool(data.get("sustained", False)),
            distance=_number(data.get("distance")),
        )

    def to_wire(self) -> dict[str, object]:
        key = "item" if self.kind == "item" else "fluid"
        return {
            "unit_number": self.unit_number,
            "entity_name": self.entity_name,
            "position": {"x": self.position.x, "y": self.position.y},
            key: self.material,
            "rate_per_minute": self.rate_per_minute,
            "basis": self.basis,
        }


@dataclass(frozen=True, slots=True)
class FactoryModel:
    """Bounded summary of what is already built around a point."""

    surface: str
    force: str
    center: Point
    radius: float
    tick: int
    truncated: bool = False
    entity_total: int = 0
    entity_counts: FrozenMap[str, int] = FrozenMap()
    type_counts: FrozenMap[str, int] = FrozenMap()
    belt_tiles: int = 0
    belt_items: FrozenMap[str, int] = FrozenMap()
    power_network_count: int = 0
    machine_status: FrozenMap[str, int] = FrozenMap()
    recipes: FrozenMap[str, int] = FrozenMap()
    containers: tuple[StoredMaterial, ...] = ()
    tanks: tuple[StoredMaterial, ...] = ()
    supply_depots: tuple[SupplyDepot, ...] = ()
    damaged_count: int = 0
    upgradeable: FrozenMap[str, int] = FrozenMap()
    roboport_count: int = 0
    occupied_chunks: tuple[tuple[int, int], ...] = ()

    @classmethod
    def from_wire(cls, data: Mapping[str, object]) -> FactoryModel:
        belts = _mapping(data.get("belts"))

        def loadable(key: str) -> tuple[AmmoItem, ...]:
            return tuple(
                AmmoItem(
                    str(_mapping(item).get("name", "")),
                    str(_mapping(item).get("category", "")),
                    _integer(_mapping(item).get("stock")),
                    _extra_categories(_mapping(item)),
                )
                for item in _sequence(data.get(key))
                if str(_mapping(item).get("name", ""))
            )

        return cls(
            surface=str(data.get("surface", "nauvis")),
            force=str(data.get("force", "player")),
            center=_point(data.get("center")),
            radius=_number(data.get("radius")),
            tick=_integer(data.get("tick")),
            truncated=bool(data.get("truncated", False)),
            entity_total=_integer(data.get("entity_total")),
            entity_counts=_counts(data.get("entity_counts")),
            type_counts=_counts(data.get("type_counts")),
            belt_tiles=_integer(belts.get("tiles")),
            belt_items=_counts(belts.get("items")),
            power_network_count=len(_sequence(data.get("power_networks"))),
            machine_status=_counts(data.get("machine_status")),
            recipes=_counts(data.get("recipes")),
            containers=tuple(
                _stored(value) for value in _sequence(data.get("containers"))
            ),
            tanks=tuple(_stored(value) for value in _sequence(data.get("tanks"))),
            supply_depots=tuple(
                SupplyDepot.from_wire(_mapping(value))
                for value in _sequence(data.get("supply_depots"))
            ),
            damaged_count=_integer(data.get("damaged_count")),
            upgradeable=FrozenMap(
                sorted(
                    (name, _integer(_mapping(value).get("count")))
                    for name, value in _mapping(data.get("upgradeable")).items()
                )
            ),
            roboport_count=len(_sequence(data.get("roboports"))),
            occupied_chunks=tuple(
                sorted(
                    (
                        _integer(_mapping(value).get("x")),
                        _integer(_mapping(value).get("y")),
                    )
                    for value in _sequence(data.get("occupied_chunks"))
                )
            ),
        )

    def stock_of(self, item: str) -> float:
        return sum(value.contents.get(item, 0) for value in self.containers)

    def free_chunks(self) -> tuple[tuple[int, int], ...]:
        """Chunks inside the scanned square that hold none of the force's entities."""

        occupied = set(self.occupied_chunks)
        low_x = int((self.center.x - self.radius) // CHUNK_SIZE)
        high_x = int((self.center.x + self.radius - 1) // CHUNK_SIZE)
        low_y = int((self.center.y - self.radius) // CHUNK_SIZE)
        high_y = int((self.center.y + self.radius - 1) // CHUNK_SIZE)
        return tuple(
            (x, y)
            for y in range(low_y, high_y + 1)
            for x in range(low_x, high_x + 1)
            if (x, y) not in occupied
        )


def _stored(value: object) -> StoredMaterial:
    data = _mapping(value)
    return StoredMaterial(
        unit_number=_integer(data.get("unit_number")),
        name=str(data.get("name", "")),
        position=_point(data.get("position")),
        contents=FrozenMap(
            sorted(
                (name, _number(amount))
                for name, amount in _mapping(data.get("contents")).items()
            )
        ),
        companion_role=str(data.get("companion_role") or ""),
    )


def _counts(value: object) -> FrozenMap[str, int]:
    return FrozenMap(
        sorted((name, _integer(count)) for name, count in _mapping(value).items())
    )


def _mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        return {}
    return {str(name): item for name, item in value.items()}


def _sequence(value: object) -> Sequence[object]:
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return value
    return ()


def _extra_categories(item: Mapping[str, object]) -> tuple[str, ...]:
    return tuple(str(value) for value in _sequence(item.get("categories")) if value)


def _point(value: object) -> Point:
    data = _mapping(value)
    return Point(_number(data.get("x")), _number(data.get("y")))


def _integer(value: object) -> int:
    if isinstance(value, bool | int | float | str):
        return int(float(value))
    return 0


def _number(value: object) -> float:
    if isinstance(value, bool | int | float | str):
        return float(value)
    return 0.0
