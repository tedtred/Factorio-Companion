"""Deterministic layout for a steam power block.

Boilers, steam engines and an offshore pump only work as one connected
machine: the pump has to stand on a shore, water has to reach every boiler and
steam has to reach every engine. This module lays that machine out on integer
tiles from the live prototype data. Boilers stand side by side so water passes
from one to the next, each boiler drives a straight column of engines, and one
pipe run brings water from the pump.

Nothing here knows vanilla shapes. Every offset is derived from the fluid
connections the game reports, and a layout whose connections do not meet is
rejected instead of guessed.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from factorio_companion.geometry.fluid_routing import fluid_connection_points
from factorio_companion.geometry.routing import belt_direction_offset
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import EntitySpec

from .placer import Bounds, PlacementError, Tile, tile_distance

# Prototype types that make up a steam block. Mechanics, not names.
BOILER_TYPE = "boiler"
ENGINE_TYPE = "generator"
PUMP_TYPE = "offshore-pump"
STEAM_TYPES = frozenset({BOILER_TYPE, ENGINE_TYPE, PUMP_TYPE})

DIRECTIONS = (Direction.NORTH, Direction.EAST, Direction.SOUTH, Direction.WEST)
MAX_PIPE_RUN = 120
MAX_PUMPS_TRIED = 12
SEARCH_RADIUS = 28


@dataclass(frozen=True)
class SteamPlacement:
    """One entity of the block: prototype, centre, facing and role."""

    entity: str
    position: Position
    direction: int
    role: str
    width: int = 1
    height: int = 1


@dataclass(frozen=True)
class SteamBlock:
    placements: tuple[SteamPlacement, ...]
    engine_footprints: tuple[tuple[int, int, int, int], ...]
    occupied: frozenset[Tile]
    guard_tiles: frozenset[Tile]
    pole_tiles: frozenset[Tile]
    bounds: Bounds

    def count(self, role: str) -> int:
        return sum(1 for placement in self.placements if placement.role == role)


@dataclass(frozen=True)
class _Shape:
    """A block around the origin, before it is moved onto the map."""

    boilers: tuple[Position, ...]
    engines: tuple[Position, ...]
    direction: int
    water_entry: Tile
    guards: frozenset[Tile]
    footprints: tuple[tuple[str, int, int, int, int], ...]

    def tiles(self) -> set[Tile]:
        return {
            (x, y)
            for _, left, top, width, height in self.footprints
            for x in range(left, left + width)
            for y in range(top, top + height)
        }


def engines_per_boiler(engines: int, boilers: int) -> tuple[int, ...]:
    """How many engines stand in each boiler's column."""

    if boilers < 1 or engines < boilers:
        raise PlacementError(
            "a steam block needs at least one steam engine for every boiler"
        )
    return tuple(
        engines // boilers + (1 if index < engines % boilers else 0)
        for index in range(boilers)
    )


def steam_counts(requested: Mapping[str, int]) -> tuple[int, int]:
    """Engines and boilers for a request, keyed by prototype type.

    Whichever of the two the request leaves out is sized from the other at
    the usual two engines per boiler.
    """

    engines = int(requested.get(ENGINE_TYPE, 0))
    boilers = int(requested.get(BOILER_TYPE, 0))
    if engines < 1 and boilers < 1:
        engines = 2
    if boilers < 1:
        boilers = math.ceil(engines / 2)
    if engines < 1:
        engines = boilers * 2
    return engines, boilers


def _tile(position: Position) -> Tile:
    return (math.floor(position.x), math.floor(position.y))


def _size(spec: EntitySpec, direction: int) -> tuple[int, int]:
    if direction in (Direction.EAST, Direction.WEST):
        return spec.height, spec.width
    return spec.width, spec.height


def _footprint(
    spec: EntitySpec, centre: Position, direction: int
) -> tuple[int, int, int, int]:
    width, height = _size(spec, direction)
    left = centre.x - width / 2
    top = centre.y - height / 2
    if abs(left - round(left)) > 1e-6 or abs(top - round(top)) > 1e-6:
        raise PlacementError(
            f"{spec.name} does not line up with the tile grid in a steam block"
        )
    return round(left), round(top), width, height


def _inner(point: Position, direction: int) -> Position:
    """The tile inside an entity that a reported connection point belongs to."""

    offset = belt_direction_offset(direction)
    if offset is None:
        raise PlacementError("a steam prototype reports a diagonal pipe connection")
    return Position(point.x - offset[0], point.y - offset[1])


def _shape(
    boiler: EntitySpec,
    engine: EntitySpec,
    columns: tuple[int, ...],
    direction: int,
) -> _Shape:
    origin = Position(0.0, 0.0)
    steam = fluid_connection_points(
        boiler, origin, direction=direction, production_type="output"
    )
    water = fluid_connection_points(
        boiler, origin, direction=direction, production_type="input"
    )
    ends = fluid_connection_points(engine, origin, direction=direction)
    if len(steam) != 1 or len(water) != 2 or len(ends) != 2:
        raise PlacementError(
            f"{boiler.name} and {engine.name} do not have the pipe connections "
            "a steam block needs"
        )
    steam_point, steam_direction = steam[0]
    opposite = (steam_direction + 8) % 16
    intake = next((value for value in ends if value[1] == opposite), None)
    exhaust = next((value for value in ends if value[1] == steam_direction), None)
    (water_in, water_in_direction), (water_out, water_out_direction) = water
    if (
        intake is None
        or exhaust is None
        or (water_in_direction + 8) % 16 != water_out_direction
    ):
        raise PlacementError(
            f"{boiler.name} and {engine.name} cannot be chained in a straight "
            "steam block"
        )
    intake_inner = _inner(*intake)
    # The first engine's intake tile sits on the boiler's steam outlet.
    first_engine = Position(
        steam_point.x - intake_inner.x, steam_point.y - intake_inner.y
    )
    engine_step = Position(
        exhaust[0].x - intake_inner.x, exhaust[0].y - intake_inner.y
    )
    water_in_inner = _inner(water_in, water_in_direction)
    boiler_step = Position(
        water_out.x - water_in_inner.x, water_out.y - water_in_inner.y
    )
    width, height = _size(boiler, direction)
    start = Position(width / 2, height / 2)

    boilers: list[Position] = []
    engines: list[Position] = []
    guards: set[Tile] = set()
    footprints: list[tuple[str, int, int, int, int]] = []
    for column, count in enumerate(columns):
        centre = Position(
            start.x + boiler_step.x * column, start.y + boiler_step.y * column
        )
        boilers.append(centre)
        footprints.append((boiler.name, *_footprint(boiler, centre, direction)))
        for index in range(count):
            engine_centre = Position(
                centre.x + first_engine.x + engine_step.x * index,
                centre.y + first_engine.y + engine_step.y * index,
            )
            engines.append(engine_centre)
            footprints.append(
                (engine.name, *_footprint(engine, engine_centre, direction))
            )
        last = engines[-1]
        # A pipe on the open end of a column would feed water into the steam.
        guards.add(_tile(Position(last.x + exhaust[0].x, last.y + exhaust[0].y)))
    first, final = boilers[0], boilers[-1]
    water_entry = _tile(Position(first.x + water_in.x, first.y + water_in.y))
    guards.add(_tile(Position(final.x + water_out.x, final.y + water_out.y)))

    shape = _Shape(
        tuple(boilers),
        tuple(engines),
        direction,
        water_entry,
        frozenset(guards),
        tuple(footprints),
    )
    tiles = shape.tiles()
    if len(tiles) != sum(width * height for _, _, _, width, height in footprints):
        raise PlacementError(
            f"{boiler.name} and {engine.name} overlap when chained in a steam block"
        )
    if water_entry in tiles or guards & tiles:
        raise PlacementError(
            f"{boiler.name} and {engine.name} do not leave their pipe ends free"
        )
    return shape


def _pipe_run(
    start: Tile,
    goal: Tile,
    blocked: set[Tile],
    bounds: Bounds,
    limit: int,
) -> list[Tile] | None:
    """Shortest four-way run of pipe tiles from ``start`` to ``goal``."""

    left, top, right, bottom = bounds
    if start in blocked or goal in blocked:
        return None
    previous: dict[Tile, Tile | None] = {start: None}
    queue: deque[tuple[Tile, int]] = deque([(start, 1)])
    while queue:
        tile, length = queue.popleft()
        if tile == goal:
            run = [tile]
            while (parent := previous[run[-1]]) is not None:
                run.append(parent)
            return run[::-1]
        if length >= limit:
            continue
        for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0)):
            step = (tile[0] + dx, tile[1] + dy)
            if (
                step in previous
                or step in blocked
                or not left <= step[0] <= right
                or not top <= step[1] <= bottom
            ):
                continue
            previous[step] = tile
            queue.append((step, length + 1))
    return None


def _ring(centre: Tile, radius: int) -> Iterable[Tile]:
    yield centre
    for ring in range(1, radius + 1):
        for dx in range(-ring, ring + 1):
            yield (centre[0] + dx, centre[1] - ring)
            yield (centre[0] + dx, centre[1] + ring)
        for dy in range(-ring + 1, ring):
            yield (centre[0] - ring, centre[1] + dy)
            yield (centre[0] + ring, centre[1] + dy)


def plan_steam_block(
    *,
    boiler: EntitySpec,
    engine: EntitySpec,
    pump: EntitySpec,
    pipe: EntitySpec,
    engines: int,
    boilers: int,
    pump_sites: Iterable[Mapping[str, Any]],
    near: Tile,
    blocked: set[Tile],
    water: set[Tile],
    bounds: Bounds,
    margin: int = 1,
) -> SteamBlock:
    """Place the block beside the usable shore closest to ``near``."""

    columns = engines_per_boiler(engines, boilers)
    shapes = []
    failure = ""
    for direction in DIRECTIONS:
        try:
            shapes.append(_shape(boiler, engine, columns, direction))
        except PlacementError as exc:
            failure = str(exc)
    if not shapes:
        raise PlacementError(failure)

    left, top, right, bottom = bounds
    sites = sorted(
        (
            (Position.from_dict(site.get("position")), int(site.get("direction", 0)))
            for site in pump_sites
        ),
        key=lambda site: (
            tile_distance(_tile(site[0]), near),
            site[0].y,
            site[0].x,
            site[1],
        ),
    )
    sites = [
        site
        for site in sites
        if left <= site[0].x <= right + 1 and top <= site[0].y <= bottom + 1
    ]
    if not sites:
        raise PlacementError(
            "there is no shore inside the approved zone where an offshore pump "
            "can stand, and a steam block needs water"
        )

    solid = blocked | water
    for pump_position, pump_direction in sites[:MAX_PUMPS_TRIED]:
        outlets = fluid_connection_points(
            pump, pump_position, direction=pump_direction, production_type="output"
        )
        if not outlets:
            continue
        outlet = _tile(outlets[0][0])
        if outlet in solid or outlet == _tile(pump_position):
            continue
        pump_tiles = _pump_tiles(pump_position, outlet)
        best: tuple[int, float, SteamBlock] | None = None
        for shape in shapes:
            found = _fit(
                shape,
                boiler,
                engine,
                pump,
                pipe,
                pump_position,
                pump_direction,
                pump_tiles,
                outlet,
                solid,
                bounds,
                margin,
            )
            if found is not None and (best is None or found[:2] < best[:2]):
                best = found
        if best is not None:
            return best[2]
    raise PlacementError(
        "no free ground beside the shore fits the steam block and its water pipe "
        "inside the approved zone"
    )


def _pump_tiles(position: Position, outlet: Tile) -> set[Tile]:
    """The pump's own tile and the one behind it, toward the water.

    An offshore pump's body reaches away from its outlet, so the tiles are
    taken from where the outlet is rather than from a centred box.
    """

    tile = _tile(position)
    return {tile, (2 * tile[0] - outlet[0], 2 * tile[1] - outlet[1])}


def _fit(
    shape: _Shape,
    boiler: EntitySpec,
    engine: EntitySpec,
    pump: EntitySpec,
    pipe: EntitySpec,
    pump_position: Position,
    pump_direction: int,
    pump_tiles: set[Tile],
    outlet: Tile,
    solid: set[Tile],
    bounds: Bounds,
    margin: int,
) -> tuple[int, float, SteamBlock] | None:
    left, top, right, bottom = bounds
    tiles = shape.tiles()
    reserved = tiles | set(shape.guards) | {shape.water_entry}
    min_x = min(x for x, _ in reserved)
    max_x = max(x for x, _ in reserved)
    min_y = min(y for _, y in reserved)
    max_y = max(y for _, y in reserved)
    footprint = {
        (x, y)
        for x in range(min_x - margin, max_x + margin + 1)
        for y in range(min_y - margin, max_y + margin + 1)
    }
    entry = shape.water_entry
    for candidate in _ring(outlet, SEARCH_RADIUS):
        # ``candidate`` is where the block's water inlet would stand.
        dx, dy = candidate[0] - entry[0], candidate[1] - entry[1]
        if (
            min_x + dx - margin < left
            or min_y + dy - margin < top
            or max_x + dx + margin > right
            or max_y + dy + margin > bottom
        ):
            continue
        moved = {(x + dx, y + dy) for x, y in footprint}
        if moved & solid or moved & pump_tiles:
            continue
        body = {(x + dx, y + dy) for x, y in tiles}
        guards = {(x + dx, y + dy) for x, y in shape.guards}
        run = _pipe_run(
            outlet,
            candidate,
            solid | body | guards | pump_tiles,
            bounds,
            MAX_PIPE_RUN,
        )
        if run is None:
            continue
        placements = [
            SteamPlacement(pump.name, pump_position, pump_direction, "water-source"),
            *(
                SteamPlacement(
                    pipe.name,
                    Position(x + 0.5, y + 0.5),
                    Direction.NORTH,
                    "water-route",
                )
                for x, y in run
            ),
            *(
                SteamPlacement(
                    boiler.name,
                    Position(centre.x + dx, centre.y + dy),
                    shape.direction,
                    "boiler",
                    *_size(boiler, shape.direction),
                )
                for centre in shape.boilers
            ),
            *(
                SteamPlacement(
                    engine.name,
                    Position(centre.x + dx, centre.y + dy),
                    shape.direction,
                    "generator",
                    *_size(engine, shape.direction),
                )
                for centre in shape.engines
            ),
        ]
        engine_footprints = tuple(
            (x + dx, y + dy, width, height)
            for name, x, y, width, height in shape.footprints
            if name == engine.name
        )
        occupied = body | set(run) | pump_tiles
        # Poles may stand anywhere on the free ring around the block,
        # including the guard tiles: a pole is not a pipe.
        pole_tiles = moved - occupied
        block = SteamBlock(
            tuple(placements),
            engine_footprints,
            frozenset(occupied),
            frozenset(guards),
            frozenset(pole_tiles),
            (
                min(x for x, _ in moved),
                min(y for _, y in moved),
                max(x for x, _ in moved),
                max(y for _, y in moved),
            ),
        )
        return len(run), tile_distance(candidate, outlet), block
    return None
