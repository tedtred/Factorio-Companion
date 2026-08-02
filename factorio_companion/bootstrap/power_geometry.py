from __future__ import annotations

from collections.abc import Iterable

from factorio_companion.blueprint_ir import BlueprintEntity, BlueprintIR
from factorio_companion.bootstrap.environment import hard_blocked_tiles
from factorio_companion.bootstrap.geometry import entity_tiles, point_in_site, tile
from factorio_companion.bootstrap.types import BootstrapSite, FreshBootstrapError
from factorio_companion.models import Direction
from factorio_companion.planning.catalog import PrototypeCatalog


def compact_powered_lab(
    existing: Iterable[BlueprintEntity],
    site: BootstrapSite,
    blocked_tiles: set[tuple[int, int]],
    catalog: PrototypeCatalog,
) -> BlueprintEntity:
    entities = tuple(existing)
    prototype = catalog.entities.get("lab") or catalog.machines.get("lab")
    if prototype is None or not prototype.available:
        raise FreshBootstrapError("lab is not currently placeable")
    poles = tuple(
        sorted(
            (
                entity
                for entity in entities
                if entity.entity_type == "electric-pole"
                or entity.name.endswith("-electric-pole")
            ),
            key=lambda value: (
                0 if value.metadata.get("template_role") == "power-output" else 1,
                value.position.y,
                value.position.x,
                value.id,
            ),
        )
    )
    if not poles:
        raise FreshBootstrapError(
            "compact steam/depot template exposes no powered lab anchor"
        )
    offsets = (
        (2, 0),
        (0, 2),
        (-2, 0),
        (0, -2),
        (2, 2),
        (-2, 2),
        (2, -2),
        (-2, -2),
    )
    for pole in poles:
        pole_spec = catalog.entities.get(pole.name)
        supply = float(getattr(pole_spec, "supply_area_distance", 0))
        for dx, dy in offsets:
            position = pole.position.offset(dx, dy)
            candidate = BlueprintEntity(
                "fresh-research-lab",
                "lab",
                position,
                Direction.NORTH,
                entity_type=str(
                    getattr(
                        prototype,
                        "type",
                        getattr(prototype, "entity_type", "lab"),
                    )
                ),
                width=int(getattr(prototype, "width", 3)),
                height=int(getattr(prototype, "height", 3)),
                metadata={
                    "item": str(getattr(prototype, "item", "lab")),
                    "template_role": "bootstrap-research-lab",
                    "block_id": "bootstrap-power",
                },
            )
            if not point_in_site(position, site):
                continue
            if any(candidate.bounds.intersects(entity.bounds) for entity in entities):
                continue
            if entity_tiles((candidate,)).intersection(blocked_tiles):
                continue
            if supply > 0 and max(abs(dx), abs(dy)) > supply:
                continue
            return candidate
    raise FreshBootstrapError(
        "no collision-free powered lab position fits the compact power block"
    )


def starter_power_fluid_kind(entity: BlueprintEntity) -> str:
    if entity.name not in {"pipe", "pipe-to-ground"}:
        return ""
    material = str(entity.metadata.get("material_name", ""))
    if material in {"steam", "water"}:
        return material
    role = str(entity.metadata.get("template_role", ""))
    if role == "steam":
        return "steam"
    if role == "water-input":
        return "water"
    return ""


def starter_power_fluid_tiles(
    entities: Iterable[BlueprintEntity],
) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    water: set[tuple[int, int]] = set()
    steam: set[tuple[int, int]] = set()
    for entity in entities:
        kind = starter_power_fluid_kind(entity)
        if kind == "water":
            water.add(tile(entity.position))
        elif kind == "steam":
            steam.add(tile(entity.position))
    return water, steam


def starter_power_fluid_guard_tiles(
    entities: Iterable[BlueprintEntity],
) -> set[tuple[int, int]]:
    _, steam = starter_power_fluid_tiles(entities)
    return {
        (x + dx, y + dy)
        for x, y in steam
        for dx, dy in ((0, 0), (0, -1), (1, 0), (0, 1), (-1, 0))
    }


def connected_pipe_tiles(
    tiles: set[tuple[int, int]],
) -> set[tuple[int, int]]:
    if not tiles:
        return set()
    pending = [min(tiles, key=lambda value: (value[1], value[0]))]
    visited: set[tuple[int, int]] = set()
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        x, y = current
        pending.extend(
            neighbor
            for neighbor in (
                (x, y - 1),
                (x + 1, y),
                (x, y + 1),
                (x - 1, y),
            )
            if neighbor in tiles and neighbor not in visited
        )
    return visited


def validate_starter_power_fluid_networks(ir: BlueprintIR) -> None:
    water, steam = starter_power_fluid_tiles(ir.entities)
    if not water or not steam:
        raise FreshBootstrapError(
            "starter power layout is missing a typed water or steam network"
        )
    touching = sorted(
        (water_tile, steam_tile)
        for water_tile in water
        for steam_tile in steam
        if abs(water_tile[0] - steam_tile[0]) + abs(water_tile[1] - steam_tile[1]) <= 1
    )
    if touching:
        water_tile, steam_tile = touching[0]
        raise FreshBootstrapError(
            "starter water route touches the steam manifold at "
            f"{water_tile[0]},{water_tile[1]} -> "
            f"{steam_tile[0]},{steam_tile[1]}"
        )
    for name, tiles in (("water", water), ("steam", steam)):
        connected = connected_pipe_tiles(tiles)
        if connected != tiles:
            raise FreshBootstrapError(f"starter {name} pipe network is disconnected")


def power_hard_blocked_tiles(
    context: dict,
    *,
    clear_wrecks: bool,
) -> set[tuple[int, int]]:
    return hard_blocked_tiles(context, allow_neutral_wrecks=clear_wrecks)
