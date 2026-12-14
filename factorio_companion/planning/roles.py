"""Resolve logistics roles from live prototype properties.

Planning code asks for a role, such as "a belt that carries 900 items per
minute" or "an inserter that reaches two tiles", and this module answers from
the prototypes the running game exported. A mod that adds tiers, renames the
basics or removes them is handled without new code.

The planners were certified with the base game's entities. To keep those
plans byte-identical, each role lists the base-game prototypes it was tuned
for as a *preference*: when one of them exists, is placeable and fits the
role's requirements, it wins. Otherwise the choice is made purely from
properties. Nothing here requires a particular name to exist.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

from .catalog import EntitySpec, PrototypeCatalog

# Base-game prototypes each role was tuned against, in preference order.
_TUNED_FOR: dict[str, tuple[str, ...]] = {
    "belt": ("transport-belt",),
    "underground-belt": ("underground-belt",),
    "splitter": ("splitter",),
    "inserter": ("fast-inserter", "bulk-inserter", "inserter"),
    "long-inserter": ("long-handed-inserter",),
    "chest": ("steel-chest", "iron-chest", "wooden-chest"),
    "pole": ("medium-electric-pole", "small-electric-pole"),
    "pipe": ("pipe",),
    "pipe-to-ground": ("pipe-to-ground",),
    "storage-tank": ("storage-tank",),
}

# Measured throughput of the base-game inserters the layouts were tuned with.
_TUNED_INSERTER_RATE: dict[str, float] = {
    "inserter": 45.0,
    "long-handed-inserter": 60.0,
    "fast-inserter": 120.0,
    "bulk-inserter": 240.0,
}

BELT_ITEMS_PER_MINUTE_PER_SPEED = 480.0 * 60.0
"""Both lanes of a belt carry ``belt_speed * 480`` items per second."""

STANDARD_BELT_ITEMS_PER_MINUTE = 900.0
"""Throughput the compact templates assume for one belt."""

MINIMUM_POLE_SUPPLY_DISTANCE = 2.5
"""Supply reach of the smallest pole the compact power layout was built for."""


class RoleUnavailableError(ValueError):
    """No currently placeable prototype can fill a role."""


@dataclass(frozen=True)
class ResolvedRole:
    role: str
    entity: EntitySpec
    reason: str

    @property
    def name(self) -> str:
        return self.entity.name


class RoleResolver:
    def __init__(self, catalog: PrototypeCatalog):
        self.catalog = catalog

    # -- queries -----------------------------------------------------------

    def belt(
        self,
        minimum_items_per_minute: float = STANDARD_BELT_ITEMS_PER_MINUTE,
    ) -> ResolvedRole:
        """Cheapest belt tier that carries the requested throughput."""
        belts = self._placeable("transport-belt")
        described = any(value.belt_speed > 0 for value in belts)
        return self._choose(
            "belt",
            belts,
            requirement=lambda value: (
                not described
                or belt_items_per_minute(value) >= minimum_items_per_minute - 1e-6
            ),
            rank=lambda value: (value.belt_speed, value.name),
            fallback_rank=lambda value: (-value.belt_speed, value.name),
            describe=f"transport belt carrying {minimum_items_per_minute:g}/min",
        )

    def underground_belt(self, belt: EntitySpec | None = None) -> ResolvedRole:
        belt = belt or self.belt().entity
        candidates = self._placeable("underground-belt")
        if belt.related_underground_belt:
            related = [
                value
                for value in candidates
                if value.name == belt.related_underground_belt
            ]
            if related:
                return ResolvedRole(
                    "underground-belt",
                    related[0],
                    f"paired with {belt.name} by its prototype",
                )
        return self._choose(
            "underground-belt",
            candidates,
            requirement=lambda value: (
                value.belt_speed <= 0
                or belt.belt_speed <= 0
                or abs(value.belt_speed - belt.belt_speed) < 1e-9
            ),
            rank=lambda value: (-value.max_underground_distance, value.name),
            describe=f"underground belt matching {belt.name}",
        )

    def splitter(self, belt: EntitySpec | None = None) -> ResolvedRole:
        belt = belt or self.belt().entity
        return self._choose(
            "splitter",
            self._placeable("splitter", single_tile=False),
            requirement=lambda value: (
                value.belt_speed <= 0
                or belt.belt_speed <= 0
                or abs(value.belt_speed - belt.belt_speed) < 1e-9
            ),
            rank=lambda value: (value.name,),
            describe=f"splitter matching {belt.name}",
        )

    def inserter(self, *, reach: int = 1) -> ResolvedRole:
        """Fastest electric inserter that reaches ``reach`` tiles."""
        role = "inserter" if reach == 1 else "long-inserter"
        inserters = [
            value
            for value in self._placeable("inserter")
            if value.energy_source in {"", "electric"}
        ]
        described = any(value.inserter_reach > 0 for value in inserters)
        if not described:
            # A catalog that does not export reach cannot tell a long-handed
            # inserter from a normal one, so only tuned prototypes qualify.
            inserters = [
                value for value in inserters if value.name in _TUNED_FOR[role]
            ]
        return self._choose(
            role,
            inserters,
            requirement=lambda value: (
                not described or round(value.inserter_reach) == reach
            ),
            rank=lambda value: (
                value.inserter_bulk,
                -value.inserter_rotation_speed,
                value.name,
            ),
            describe=f"electric inserter reaching {reach} tile"
            + ("" if reach == 1 else "s"),
        )

    def chest(self) -> ResolvedRole:
        """Largest plain one-tile container."""
        return self._choose(
            "chest",
            self._placeable("container"),
            rank=lambda value: (-value.inventory_size, value.name),
            describe="one-tile storage chest",
        )

    def pole(self) -> ResolvedRole:
        """One-tile electric pole with the widest supply area."""
        poles = self._placeable("electric-pole")
        described = any(value.supply_area_distance > 0 for value in poles)
        return self._choose(
            "pole",
            poles,
            requirement=lambda value: (
                not described
                or value.supply_area_distance >= MINIMUM_POLE_SUPPLY_DISTANCE
            ),
            rank=lambda value: (
                -value.supply_area_distance,
                -value.max_wire_distance,
                value.name,
            ),
            describe="one-tile electric pole",
        )

    def pipe(self) -> ResolvedRole:
        return self._choose(
            "pipe",
            self._placeable("pipe"),
            rank=lambda value: (value.name,),
            describe="pipe",
        )

    def pipe_to_ground(self) -> ResolvedRole:
        return self._choose(
            "pipe-to-ground",
            self._placeable("pipe-to-ground"),
            rank=lambda value: (-value.max_underground_distance, value.name),
            describe="underground pipe",
        )

    def storage_tank(self) -> ResolvedRole:
        return self._choose(
            "storage-tank",
            self._placeable("storage-tank", single_tile=False),
            rank=lambda value: (-value.fluid_capacity, value.name),
            describe="storage tank",
        )

    def inserter_items_per_minute(self, name: str) -> float:
        """Sustained single-item throughput of an inserter prototype."""
        tuned = _TUNED_INSERTER_RATE.get(name)
        if tuned is not None:
            return tuned
        entity = self.catalog.entities.get(name)
        if entity is None or entity.inserter_rotation_speed <= 0:
            return _TUNED_INSERTER_RATE["inserter"]
        # One swing out and back is one full turn; the factor matches the
        # measured rates of the base-game inserters to within a few percent.
        return round(entity.inserter_rotation_speed * 3600.0 * 0.83, 3)

    # -- internals ---------------------------------------------------------

    def _placeable(
        self,
        entity_type: str,
        *,
        single_tile: bool = True,
    ) -> list[EntitySpec]:
        return sorted(
            (
                value
                for value in self.catalog.entities.values()
                if value.type == entity_type
                and value.available
                and not value.hidden
                and (not single_tile or (value.width == 1 and value.height == 1))
            ),
            key=lambda value: value.name,
        )

    def _choose(
        self,
        role: str,
        candidates: Iterable[EntitySpec],
        *,
        rank: Callable[[EntitySpec], tuple[object, ...]],
        describe: str,
        requirement: Callable[[EntitySpec], bool] | None = None,
        fallback_rank: Callable[[EntitySpec], tuple[object, ...]] | None = None,
    ) -> ResolvedRole:
        values = list(candidates)
        fitting = [
            value for value in values if requirement is None or requirement(value)
        ]
        by_name = {value.name: value for value in fitting}
        for name in _TUNED_FOR.get(role, ()):
            if name in by_name:
                return ResolvedRole(role, by_name[name], "tuned base-game prototype")
        if fitting:
            return ResolvedRole(
                role,
                min(fitting, key=rank),  # type: ignore[arg-type]
                "chosen from prototype properties",
            )
        if values and fallback_rank is not None:
            return ResolvedRole(
                role,
                min(values, key=fallback_rank),  # type: ignore[arg-type]
                "closest available; below the preferred specification",
            )
        raise RoleUnavailableError(f"no currently placeable {describe}")


def belt_items_per_minute(belt: EntitySpec) -> float:
    return belt.belt_speed * BELT_ITEMS_PER_MINUTE_PER_SPEED


# One planner token per role. The curated layout templates and the routers
# were drawn with these base-game prototypes, so they double as role tokens.
_ROLE_TOKENS: tuple[tuple[str, str, bool], ...] = (
    ("transport-belt", "belt", True),
    ("underground-belt", "underground-belt", True),
    ("splitter", "splitter", False),
    ("fast-inserter", "inserter", True),
    ("inserter", "inserter", True),
    ("long-handed-inserter", "long-inserter", False),
    ("steel-chest", "chest", True),
    ("medium-electric-pole", "pole", True),
    ("pipe", "pipe", False),
    ("pipe-to-ground", "pipe-to-ground", False),
)

_MINIMUM_UNDERGROUND_REACH = {"underground-belt": 5, "pipe-to-ground": 10}

_ITEM_FIELDS = frozenset({"item", "placement_item"})
_ITEM_KEYED_FIELDS = frozenset({"required_items", "materials", "items"})


@dataclass(frozen=True)
class RoleBinding:
    """Maps the planners' role tokens onto the prototypes a mod set provides.

    When a mod removes or renames a basic entity, planning runs against
    ``catalog``, in which the resolved prototype also answers to the role
    token, and :meth:`apply` then rewrites the finished plan so every action
    names the real prototype and its real placement item.
    """

    catalog: PrototypeCatalog
    entity_names: dict[str, str]
    item_names: dict[str, str]

    @property
    def active(self) -> bool:
        return bool(self.entity_names)

    def apply_payload(self, value: object, field_name: str = "") -> object:
        if isinstance(value, dict):
            rename_keys = field_name in _ITEM_KEYED_FIELDS
            return {
                (self.item_names.get(key, key) if rename_keys else key): (
                    self.apply_payload(item, str(key))
                )
                for key, item in value.items()
            }
        if isinstance(value, list | tuple):
            return [self.apply_payload(item, field_name) for item in value]
        if isinstance(value, str):
            if field_name in _ITEM_FIELDS:
                return self.item_names.get(value, value)
            return self.entity_names.get(value, value)
        return value


def bind_roles(catalog: PrototypeCatalog) -> RoleBinding:
    """Bind role tokens for a catalog; inactive when nothing is missing."""
    if not catalog.strict_entities:
        return RoleBinding(catalog, {}, {})
    resolver = RoleResolver(catalog)
    resolvers: dict[str, Callable[[], ResolvedRole]] = {
        "belt": resolver.belt,
        "underground-belt": resolver.underground_belt,
        "splitter": resolver.splitter,
        "inserter": resolver.inserter,
        "long-inserter": lambda: resolver.inserter(reach=2),
        "chest": resolver.chest,
        "pole": resolver.pole,
        "pipe": resolver.pipe,
        "pipe-to-ground": resolver.pipe_to_ground,
    }
    entities = dict(catalog.entities)
    items = dict(catalog.items)
    entity_names: dict[str, str] = {}
    item_names: dict[str, str] = {}
    for token, role, required in _ROLE_TOKENS:
        if token in catalog.entities:
            continue
        try:
            actual = resolvers[role]().entity
        except RoleUnavailableError:
            if required:
                raise
            continue
        if token in catalog.items or token in catalog.recipes:
            raise RoleUnavailableError(
                f"{token} exists as an item or recipe but not as a placeable "
                f"entity, so {actual.name} cannot stand in for it"
            )
        reach = _MINIMUM_UNDERGROUND_REACH.get(token)
        if (
            reach is not None
            and 0 < actual.max_underground_distance < reach
        ):
            raise RoleUnavailableError(
                f"{actual.name} only spans {actual.max_underground_distance} "
                f"tiles underground; layouts assume at least {reach}"
            )
        entities[token] = replace(actual, name=token)
        placement = catalog.items.get(actual.item)
        if placement is not None:
            items[token] = replace(placement, name=token)
        entity_names[token] = actual.name
        item_names[token] = actual.item
    if not entity_names:
        return RoleBinding(catalog, {}, {})
    return RoleBinding(
        replace(catalog, entities=entities, items=items),
        entity_names,
        item_names,
    )
