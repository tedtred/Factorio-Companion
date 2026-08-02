from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from factorio_companion.blueprint_ir import AABB, BlueprintEntity
from factorio_companion.bootstrap.types import BootstrapSite
from factorio_companion.models import Position


def record_bounds(value: dict[str, Any]) -> AABB:
    raw = value.get("bounding_box") or {}
    position = Position.from_dict(value.get("position"))
    if raw:
        left_top = raw.get("left_top") or {}
        right_bottom = raw.get("right_bottom") or {}
        if not isinstance(left_top, dict):
            left_top = {}
        if not isinstance(right_bottom, dict):
            right_bottom = {}
        left = float(
            raw.get(
                "left_top_x",
                raw.get("left", left_top.get("x", position.x - 0.5)),
            )
        )
        top = float(
            raw.get(
                "left_top_y",
                raw.get("top", left_top.get("y", position.y - 0.5)),
            )
        )
        right = float(
            raw.get(
                "right_bottom_x",
                raw.get("right", right_bottom.get("x", position.x + 0.5)),
            )
        )
        bottom = float(
            raw.get(
                "right_bottom_y",
                raw.get("bottom", right_bottom.get("y", position.y + 0.5)),
            )
        )
        if right > left and bottom > top:
            return AABB(left, top, right, bottom)
    return AABB(
        position.x - 0.5,
        position.y - 0.5,
        position.x + 0.5,
        position.y + 0.5,
    )


def record_intersects(value: dict[str, Any], bounds: AABB) -> bool:
    return record_bounds(value).intersects(bounds)


def point_in_bounds(point: Position, bounds: AABB) -> bool:
    return (
        bounds.left <= point.x < bounds.right and bounds.top <= point.y < bounds.bottom
    )


def tile_in_bounds(tile: tuple[int, int], bounds: AABB) -> bool:
    return (
        bounds.left <= tile[0] < bounds.right and bounds.top <= tile[1] < bounds.bottom
    )


def point_in_site(point: Position, site: BootstrapSite) -> bool:
    return (
        site.bounds["left"] + 4 <= point.x <= site.bounds["right"] - 4
        and site.bounds["top"] + 4 <= point.y <= site.bounds["bottom"] - 4
    )


def entity_tiles(entities: Iterable[BlueprintEntity]) -> set[tuple[int, int]]:
    result: set[tuple[int, int]] = set()
    for entity in entities:
        bounds = entity.bounds
        result.update(
            (x, y)
            for x in range(math.floor(bounds.left), math.ceil(bounds.right))
            for y in range(math.floor(bounds.top), math.ceil(bounds.bottom))
        )
    return result


def entity_intersects_tiles(
    entity: BlueprintEntity,
    tiles: set[tuple[int, int]],
) -> bool:
    return bool(entity_tiles((entity,)) & tiles)


def rotate(position: Position, turns: int) -> Position:
    turns %= 4
    if turns == 0:
        return position
    if turns == 1:
        return Position(-position.y, position.x)
    if turns == 2:
        return Position(-position.x, -position.y)
    return Position(position.y, -position.x)


def tile(position: Position) -> tuple[int, int]:
    return int(math.floor(position.x)), int(math.floor(position.y))


def distance(left: Position, right: Position) -> float:
    return math.hypot(left.x - right.x, left.y - right.y)


def bounds_area(bounds: AABB | None) -> float:
    return 0.0 if bounds is None else bounds.width * bounds.height
