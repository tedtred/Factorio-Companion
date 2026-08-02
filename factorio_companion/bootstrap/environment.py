from __future__ import annotations

import math
from typing import Any

from factorio_companion.blueprint_ir import AABB
from factorio_companion.bootstrap.geometry import record_bounds, tile
from factorio_companion.contracts.models.planning import PlanRevision
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import PrototypeCatalog


def is_removable_wreck(value: dict[str, Any]) -> bool:
    return (
        str(value.get("force", "")) == "neutral"
        and str(value.get("type", "")) == "simple-entity-with-owner"
        and str(value.get("name", "")).startswith("crash-site-spaceship-wreck-small-")
    )


def water_tiles(context: dict[str, Any]) -> set[tuple[int, int]]:
    result: set[tuple[int, int]] = set()
    for row in context.get("water_rows", ()):
        y = int(row.get("y", 0))
        result.update(
            (x, y)
            for x in range(
                int(row.get("start_x", 0)),
                int(row.get("end_x", -1)) + 1,
            )
        )
    if not result:
        result.update(
            (
                int(math.floor(float(value.get("x", 0)))),
                int(math.floor(float(value.get("y", 0)))),
            )
            for value in context.get("water_samples", ())
        )
    return result


def hard_blocked_tiles(
    context: dict[str, Any],
    *,
    allow_neutral_wrecks: bool = False,
) -> set[tuple[int, int]]:
    result = set(water_tiles(context))
    for values in (context.get("resource_samples_by_name") or {}).values():
        result.update(
            tile(Position.from_dict(value.get("position"))) for value in values
        )
    for value in context.get("blockers", ()):
        blocker_type = str(value.get("type", ""))
        if blocker_type in {"tree", "simple-entity"}:
            continue
        if allow_neutral_wrecks and is_removable_wreck(value):
            continue
        bounds = record_bounds(value)
        result.update(
            (x, y)
            for x in range(math.floor(bounds.left), math.ceil(bounds.right))
            for y in range(math.floor(bounds.top), math.ceil(bounds.bottom))
        )
    return result


def occupied_tiles(context: dict[str, Any]) -> set[tuple[int, int]]:
    result = set(hard_blocked_tiles(context))
    for value in context.get("blockers", ()):
        bounds = record_bounds(value)
        result.update(
            (x, y)
            for x in range(math.floor(bounds.left), math.ceil(bounds.right))
            for y in range(math.floor(bounds.top), math.ceil(bounds.bottom))
        )
    return result


def guaranteed_natural_output(value: dict[str, Any], item: str) -> int:
    products = value.get("mineable_products")
    if products is None:
        return 1
    guaranteed = 0
    for product in products:
        if (
            str(product.get("type", "item")) != "item"
            or str(product.get("name", "")) != item
            or float(product.get("probability", 1) or 0) < 1
        ):
            continue
        raw_amount = product.get("amount")
        if raw_amount is None:
            raw_amount = product.get("amount_min", 0)
        guaranteed += max(0, math.floor(float(raw_amount or 0)))
    return guaranteed


def natural_key(value: dict[str, Any]) -> str:
    unit_number = int(value.get("unit_number", 0) or 0)
    if unit_number:
        return str(unit_number)
    position = Position.from_dict(value.get("position"))
    return f"{value.get('name', '')}:{position.x:.3f}:{position.y:.3f}"


def natural_obstacles_for_plan(
    plan: PlanRevision,
    context: dict[str, Any],
    catalog: PrototypeCatalog,
    *,
    include_wrecks: bool = False,
) -> tuple[dict[str, Any], ...]:
    footprints: list[AABB] = []
    for preview in plan.entity_previews:
        name = str(preview.get("name", ""))
        prototype = catalog.entities.get(name) or catalog.machines.get(name)
        if prototype is None:
            continue
        position = Position.from_dict(preview.get("position"))
        width = max(1, int(getattr(prototype, "width", 1)))
        height = max(1, int(getattr(prototype, "height", 1)))
        footprints.append(
            AABB(
                position.x - width / 2,
                position.y - height / 2,
                position.x + width / 2,
                position.y + height / 2,
            )
        )
    vectors = {
        Direction.NORTH: (0, -1),
        Direction.EAST: (1, 0),
        Direction.SOUTH: (0, 1),
        Direction.WEST: (-1, 0),
    }
    for action in getattr(plan, "actions", ()):
        if action.type != "register_input":
            continue
        endpoint_position = Position.from_dict(action.payload.get("position"))
        vector = vectors.get(int(action.payload.get("egress_direction", -1)))
        if vector is None:
            continue
        for distance in range(1, 7):
            position = endpoint_position.offset(
                vector[0] * distance,
                vector[1] * distance,
            )
            footprints.append(
                AABB(
                    position.x - 0.5,
                    position.y - 0.5,
                    position.x + 0.5,
                    position.y + 0.5,
                )
            )
    return tuple(
        value
        for value in context.get("blockers", ())
        if (
            str(value.get("type", "")) in {"tree", "simple-entity"}
            or (include_wrecks and is_removable_wreck(value))
        )
        and any(record_bounds(value).intersects(bounds) for bounds in footprints)
    )
