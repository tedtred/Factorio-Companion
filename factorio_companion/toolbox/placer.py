"""Deterministic placement for composed operations.

Given a count of same-sized entities and a tile to start searching from, the
placer finds free ground, lays the entities out in a block, covers them with
electric poles where they need power, and returns exact tiles. It is pure
geometry over integer tiles, so every result is reproducible and testable
without a game.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Tile = tuple[int, int]
Bounds = tuple[int, int, int, int]


class PlacementError(ValueError):
    """No valid placement exists. The message is safe to show the player."""


@dataclass(frozen=True)
class Footprint:
    """One entity: the top-left tile of its footprint and its size."""

    left: int
    top: int
    width: int
    height: int

    @property
    def center(self) -> tuple[float, float]:
        return (self.left + self.width / 2, self.top + self.height / 2)

    def tiles(self) -> set[Tile]:
        return {
            (x, y)
            for x in range(self.left, self.left + self.width)
            for y in range(self.top, self.top + self.height)
        }


@dataclass(frozen=True)
class BlockLayout:
    footprints: tuple[Footprint, ...]
    lane_tiles: frozenset[Tile]
    bounds: Bounds

    def occupied(self) -> set[Tile]:
        return {tile for footprint in self.footprints for tile in footprint.tiles()}


def grid_shape(count: int, arrangement: str) -> tuple[int, int]:
    """Columns and rows for ``count`` entities."""

    if count < 1:
        raise PlacementError("nothing to place")
    if arrangement == "row":
        return count, 1
    if arrangement == "column":
        return 1, count
    columns = math.ceil(math.sqrt(count))
    return columns, math.ceil(count / columns)


def block_layout(
    origin: Tile,
    count: int,
    width: int,
    height: int,
    arrangement: str = "grid",
    *,
    pole_lanes: bool = False,
) -> BlockLayout:
    """Lay ``count`` entities out from ``origin`` (top-left tile).

    With ``pole_lanes`` a one-tile lane follows every second row, so each row
    touches a lane where poles can stand.
    """

    columns, rows = grid_shape(count, arrangement)
    footprints: list[Footprint] = []
    lanes: set[Tile] = set()
    y = origin[1]
    block_width = columns * width
    for row in range(rows):
        if pole_lanes and row % 2 == 1:
            lanes.update((origin[0] + dx, y) for dx in range(block_width))
            y += 1
        for column in range(columns):
            if len(footprints) == count:
                break
            footprints.append(Footprint(origin[0] + column * width, y, width, height))
        y += height
    if pole_lanes and rows % 2 == 1:
        lanes.update((origin[0] + dx, y) for dx in range(block_width))
        y += 1
    return BlockLayout(
        tuple(footprints),
        frozenset(lanes),
        (origin[0], origin[1], origin[0] + block_width - 1, y - 1),
    )


def _spiral(center: Tile, radius: int):
    yield center
    for ring in range(1, radius + 1):
        for dx in range(-ring, ring + 1):
            yield (center[0] + dx, center[1] - ring)
            yield (center[0] + dx, center[1] + ring)
        for dy in range(-ring + 1, ring):
            yield (center[0] - ring, center[1] + dy)
            yield (center[0] + ring, center[1] + dy)


def find_site(
    near: Tile,
    count: int,
    width: int,
    height: int,
    blocked: set[Tile],
    bounds: Bounds,
    arrangement: str = "grid",
    *,
    pole_lanes: bool = False,
    margin: int = 1,
    search_radius: int = 96,
) -> BlockLayout:
    """The free block closest to ``near`` that fits inside ``bounds``.

    ``margin`` tiles around the block must also be free, which keeps walking
    room and never seals an existing building in.
    """

    left, top, right, bottom = bounds
    probe = block_layout(
        (0, 0), count, width, height, arrangement, pole_lanes=pole_lanes
    )
    block_width = probe.bounds[2] + 1
    block_height = probe.bounds[3] + 1
    for candidate in _spiral(near, search_radius):
        origin = (candidate[0] - block_width // 2, candidate[1] - block_height // 2)
        if (
            origin[0] - margin < left
            or origin[1] - margin < top
            or origin[0] + block_width - 1 + margin > right
            or origin[1] + block_height - 1 + margin > bottom
        ):
            continue
        if any(
            (x, y) in blocked
            for x in range(origin[0] - margin, origin[0] + block_width + margin)
            for y in range(origin[1] - margin, origin[1] + block_height + margin)
        ):
            continue
        return block_layout(
            origin, count, width, height, arrangement, pole_lanes=pole_lanes
        )
    raise PlacementError(
        f"no free {block_width}x{block_height} site within {search_radius} tiles "
        "of the anchor inside the approved zone"
    )


def _covers(pole: Tile, footprint: Footprint, supply: float) -> bool:
    center_x, center_y = pole[0] + 0.5, pole[1] + 0.5
    return (
        footprint.left < center_x + supply
        and footprint.left + footprint.width > center_x - supply
        and footprint.top < center_y + supply
        and footprint.top + footprint.height > center_y - supply
    )


def cover_with_poles(layout: BlockLayout, supply_area_distance: float) -> list[Tile]:
    """Fewest lane tiles (greedy) whose supply areas reach every entity."""

    if supply_area_distance <= 0:
        raise PlacementError("the available electric pole has no supply area")
    uncovered = set(range(len(layout.footprints)))
    candidates = sorted(layout.lane_tiles, key=lambda tile: (tile[1], tile[0]))
    chosen: list[Tile] = []
    while uncovered:
        best: Tile | None = None
        best_cover: set[int] = set()
        for tile in candidates:
            cover = {
                index
                for index in uncovered
                if _covers(tile, layout.footprints[index], supply_area_distance)
            }
            if len(cover) > len(best_cover):
                best, best_cover = tile, cover
        if best is None:
            raise PlacementError("electric poles cannot reach every placed entity")
        chosen.append(best)
        uncovered -= best_cover
    return chosen


def tile_distance(left: Tile, right: Tile) -> float:
    return math.hypot(left[0] - right[0], left[1] - right[1])
