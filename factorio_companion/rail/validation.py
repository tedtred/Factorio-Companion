"""Structural validation and dependency binding for rail plans."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.models import Direction, Position

from .routing import tile
from .types import RailPlanningError


def validate_underground_endpoint_clearance(
    actions: Iterable[PlanAction],
    *,
    max_span: int,
) -> None:
    endpoints = []
    for action in actions:
        if action.type != "build" or action.payload.get("entity") != "underground-belt":
            continue
        direction = int(action.payload.get("direction", Direction.NORTH))
        axis = 0 if direction in {int(Direction.EAST), int(Direction.WEST)} else 1
        endpoints.append(
            (
                action.id,
                tile(Position.from_dict(action.payload.get("position"))),
                direction,
                str(action.payload.get("belt_to_ground_type", "")),
                axis,
            )
        )

    def aligned(
        left: tuple[str, tuple[int, int], int, str, int],
        right: tuple[str, tuple[int, int], int, str, int],
    ) -> bool:
        if left[4] != right[4]:
            return False
        axis = left[4]
        return left[1][1 - axis] == right[1][1 - axis]

    def separation(
        left: tuple[str, tuple[int, int], int, str, int],
        right: tuple[str, tuple[int, int], int, str, int],
    ) -> int:
        return abs(left[1][left[4]] - right[1][left[4]])

    direction_vectors = {
        int(Direction.NORTH): (0, -1),
        int(Direction.EAST): (1, 0),
        int(Direction.SOUTH): (0, 1),
        int(Direction.WEST): (-1, 0),
    }

    def compatible_pair(
        left: tuple[str, tuple[int, int], int, str, int],
        right: tuple[str, tuple[int, int], int, str, int],
    ) -> bool:
        if (
            left[2] != right[2]
            or {left[3], right[3]} != {"input", "output"}
            or not aligned(left, right)
        ):
            return False
        entrance = left if left[3] == "input" else right
        exit_endpoint = right if entrance is left else left
        vector = direction_vectors[entrance[2]]
        distance = separation(entrance, exit_endpoint)
        return (
            2 <= distance <= max_span
            and exit_endpoint[1][0] - entrance[1][0] == vector[0] * distance
            and exit_endpoint[1][1] - entrance[1][1] == vector[1] * distance
        )

    partners: dict[str, str] = {}
    for endpoint in endpoints:
        compatible = [
            other
            for other in endpoints
            if other[0] != endpoint[0] and compatible_pair(endpoint, other)
        ]
        if len(compatible) != 1:
            raise RailPlanningError(
                f"underground endpoint {endpoint[0]} has "
                f"{len(compatible)} deterministic partners"
            )
        partners[endpoint[0]] = compatible[0][0]

    for index, endpoint in enumerate(endpoints):
        for other in endpoints[index + 1 :]:
            if (
                not aligned(endpoint, other)
                or separation(endpoint, other) > max_span
                or endpoint[2] == other[2]
            ):
                continue
            if (
                partners.get(endpoint[0]) == other[0]
                and partners.get(other[0]) == endpoint[0]
            ):
                continue
            raise RailPlanningError(
                "underground endpoint auto-pairing clearance conflict "
                f"between {endpoint[0]} and {other[0]}"
            )


def validate_underground_side_ingress(
    actions: Iterable[PlanAction],
) -> None:
    belts: dict[tuple[int, int], PlanAction] = {}
    for action in actions:
        if action.type == "build" and action.payload.get("entity") in {
            "transport-belt",
            "underground-belt",
        }:
            belts[tile(Position.from_dict(action.payload.get("position")))] = action
    vectors = {
        int(Direction.NORTH): (0, -1),
        int(Direction.EAST): (1, 0),
        int(Direction.SOUTH): (0, 1),
        int(Direction.WEST): (-1, 0),
    }
    for belt_tile, source in belts.items():
        if (
            source.payload.get("entity") == "underground-belt"
            and source.payload.get("belt_to_ground_type") == "input"
        ):
            continue
        source_direction = int(source.payload.get("direction", Direction.NORTH))
        vector = vectors[source_direction]
        target = belts.get((belt_tile[0] + vector[0], belt_tile[1] + vector[1]))
        if (
            target is not None
            and target.payload.get("entity") == "underground-belt"
            and int(target.payload.get("direction", Direction.NORTH))
            != source_direction
        ):
            raise RailPlanningError(
                "belt side-loads an underground endpoint between "
                f"{source.id} and {target.id}"
            )


def validate_unique_build_tiles(actions: Iterable[PlanAction]) -> None:
    occupied: dict[tuple[int, int], str] = {}
    rolling_stock = {
        "artillery-wagon",
        "cargo-wagon",
        "fluid-wagon",
        "locomotive",
    }
    for action in actions:
        if action.type != "build":
            continue
        entity = str(action.payload.get("entity", ""))
        position = Position.from_dict(action.payload.get("position"))
        position_tile = tile(position)
        existing = occupied.get(position_tile)
        if existing is None:
            occupied[position_tile] = entity
            continue
        if (existing == "straight-rail" and entity in rolling_stock) or (
            entity == "straight-rail" and existing in rolling_stock
        ):
            continue
        raise RailPlanningError(
            f"planned collision between {existing} and {entity} at "
            f"{position.x:g},{position.y:g}"
        )


def bind_train_activation_dependencies(actions: list[PlanAction]) -> None:
    configurations = [
        (index, action)
        for index, action in enumerate(actions)
        if action.type == "configure_train"
    ]
    for index, configuration in configurations:
        block_id = str(configuration.payload.get("block_id", ""))
        block_actions = [
            action
            for action in actions
            if action.id != configuration.id
            and str(action.payload.get("block_id", "")) == block_id
        ]
        block_ids = {action.id for action in block_actions}
        upstream_ids = {
            dependency
            for action in block_actions
            for dependency in action.depends_on
            if dependency in block_ids
        }
        terminal_ids = tuple(
            action.id for action in block_actions if action.id not in upstream_ids
        )
        actions[index] = replace(
            configuration,
            depends_on=tuple(dict.fromkeys((*configuration.depends_on, *terminal_ids))),
        )


def bind_rolling_stock_activation_dependencies(
    actions: list[PlanAction],
) -> None:
    rolling_stock = {
        "artillery-wagon",
        "cargo-wagon",
        "fluid-wagon",
        "locomotive",
    }
    block_ids = sorted(
        {
            str(action.payload.get("block_id", ""))
            for action in actions
            if action.type == "build" and action.payload.get("entity") in rolling_stock
        }
    )
    for block_id in block_ids:
        rolling_indexes = [
            index
            for index, action in enumerate(actions)
            if action.type == "build"
            and str(action.payload.get("block_id", "")) == block_id
            and action.payload.get("entity") in rolling_stock
        ]
        static_actions = [
            action
            for action in actions
            if action.type == "build"
            and str(action.payload.get("block_id", "")) == block_id
            and action.payload.get("entity") not in rolling_stock
        ]
        static_ids = {action.id for action in static_actions}
        upstream_ids = {
            dependency
            for action in static_actions
            for dependency in action.depends_on
            if dependency in static_ids
        }
        terminal_ids = tuple(
            action.id for action in static_actions if action.id not in upstream_ids
        )
        for index in rolling_indexes:
            action = actions[index]
            actions[index] = replace(
                action,
                depends_on=tuple(dict.fromkeys((*action.depends_on, *terminal_ids))),
            )


def position_in_zone(position: Position, zone: dict[str, Any]) -> bool:
    return float(zone["left_top_x"]) <= position.x <= float(
        zone["right_bottom_x"]
    ) and float(zone["left_top_y"]) <= position.y <= float(zone["right_bottom_y"])


def site_blocked_tiles(context: dict[str, Any]) -> set[tuple[int, int]]:
    blocked: set[tuple[int, int]] = set()
    for value in (
        *context.get("blockers", []),
        *context.get("power_poles", []),
    ):
        position = Position.from_dict(value.get("position"))
        box = value.get("bounding_box") or {}
        left = box.get("left_top") or box.get("left-top")
        right = box.get("right_bottom") or box.get("right-bottom")
        if not isinstance(left, dict) or not isinstance(right, dict):
            blocked.add(tile(position))
            continue
        blocked.update(
            (x, y)
            for x in range(
                math.floor(float(left.get("x", position.x))),
                math.ceil(float(right.get("x", position.x))),
            )
            for y in range(
                math.floor(float(left.get("y", position.y))),
                math.ceil(float(right.get("y", position.y))),
            )
        )
    return blocked


def water_tiles(context: dict[str, Any]) -> set[tuple[int, int]]:
    rows = context.get("water_rows") or []
    if rows and not context.get("water_coverage_complete", False):
        raise RailPlanningError(
            "bounded water coverage was truncated; inspect a smaller rail zone"
        )
    return {
        (x, math.floor(float(row.get("y", 0))))
        for row in rows
        for x in range(
            math.floor(float(row.get("start_x", 0))),
            math.floor(float(row.get("end_x", -1))) + 1,
        )
    }


def preview_area(previews: Iterable[dict[str, Any]]) -> float:
    positions = [
        Position.from_dict(value.get("position"))
        for value in previews
        if value.get("position")
    ]
    if not positions:
        return 0.0
    return (
        max(value.x for value in positions) - min(value.x for value in positions) + 1
    ) * (max(value.y for value in positions) - min(value.y for value in positions) + 1)
