"""Geometry and belt-routing services shared by rail compilation phases."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from factorio_companion.geometry.routing import (
    BeltRouteStep,
    bounded_path_to_any,
    bounded_path_with_underground_to_any,
    underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, Position


def odd_nearest(value: float) -> int:
    rounded = int(round(value))
    return rounded if rounded % 2 else rounded + 1


def odd_at_or_after(value: float) -> int:
    rounded = math.ceil(value)
    return rounded if rounded % 2 else rounded + 1


def tile(position: Position) -> tuple[int, int]:
    return math.floor(position.x), math.floor(position.y)


def box_tiles(position: Position, radius: int) -> set[tuple[int, int]]:
    center_x, center_y = tile(position)
    return {
        (x, y)
        for x in range(center_x - radius, center_x + radius + 1)
        for y in range(center_y - radius, center_y + radius + 1)
    }


def reserve_box(
    occupied: set[tuple[int, int]],
    position: Position,
    radius: int,
) -> None:
    occupied.update(box_tiles(position, radius))


def reserve_point(
    occupied: set[tuple[int, int]],
    position: Position,
) -> None:
    occupied.add(tile(position))


def direction_between(left: Position, right: Position) -> int:
    left_tile = tile(left)
    right_tile = tile(right)
    if right_tile[0] > left_tile[0]:
        return Direction.EAST
    if right_tile[0] < left_tile[0]:
        return Direction.WEST
    if right_tile[1] > left_tile[1]:
        return Direction.SOUTH
    return Direction.NORTH


def belt_network_ingress_candidates(
    network: dict[tuple[int, int], int],
    blocked: set[tuple[int, int]],
    start: Position,
    *,
    non_ingress: set[tuple[int, int]] | None = None,
) -> tuple[tuple[tuple[int, int], tuple[int, int]], ...]:
    vectors = (
        (0, -1),
        (1, 0),
        (0, 1),
        (-1, 0),
    )
    direction_vectors = {
        int(Direction.NORTH): (0, -1),
        int(Direction.EAST): (1, 0),
        int(Direction.SOUTH): (0, 1),
        int(Direction.WEST): (-1, 0),
    }
    start_tile = tile(start)
    excluded_goals = non_ingress or set()
    candidates: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    for goal, direction in network.items():
        if goal in excluded_goals:
            continue
        outgoing = direction_vectors[int(direction)]
        forbidden = (goal[0] + outgoing[0], goal[1] + outgoing[1])
        for dx, dy in vectors:
            predecessor = (goal[0] + dx, goal[1] + dy)
            if predecessor == forbidden or predecessor in network:
                continue
            if predecessor in blocked and predecessor != start_tile:
                continue
            candidates.add((predecessor, goal))
    return tuple(
        sorted(
            candidates,
            key=lambda value: (
                abs(value[0][0] - start_tile[0]) + abs(value[0][1] - start_tile[1]),
                value[0][1],
                value[0][0],
                value[1][1],
                value[1][0],
            ),
        )
    )


def bounded_path_to_belt_network(
    start: Position,
    network: dict[tuple[int, int], int],
    blocked: set[tuple[int, int]],
    max_length: int,
    *,
    non_ingress: set[tuple[int, int]] | None = None,
) -> list[Position]:
    start_tile = tile(start)
    if start_tile in network:
        return [Position(*start_tile)]
    candidates = belt_network_ingress_candidates(
        network,
        blocked,
        start,
        non_ingress=non_ingress,
    )
    if not candidates:
        return []
    goals = {predecessor for predecessor, _ in candidates}
    path = bounded_path_to_any(start, goals, blocked, max_length - 1)
    if not path:
        return []
    predecessor = tile(path[-1])
    goal = next(goal for candidate, goal in candidates if candidate == predecessor)
    return [*path, Position(*goal)]


def bounded_underground_path_to_belt_network(
    start: Position,
    network: dict[tuple[int, int], int],
    blocked: set[tuple[int, int]],
    max_length: int,
    *,
    max_span: int,
    tunnel_occupancy: set[tuple[int, int, int]],
    endpoint_occupancy: set[tuple[int, int, int]],
    maximum_candidates: int = 512,
    non_ingress: set[tuple[int, int]] | None = None,
):
    candidates = belt_network_ingress_candidates(
        network,
        blocked,
        start,
        non_ingress=non_ingress,
    )[:maximum_candidates]
    goals_by_predecessor: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for predecessor, goal in candidates:
        goals_by_predecessor.setdefault(predecessor, []).append(goal)
    available = set(goals_by_predecessor)
    for _ in range(8):
        route = bounded_path_with_underground_to_any(
            start,
            available,
            blocked - available,
            max_length - 1,
            max_span=max_span,
            tunnel_occupancy=tunnel_occupancy,
            endpoint_occupancy=endpoint_occupancy,
        )
        if route is None or not route.steps:
            return None
        predecessor = tile(route.steps[-1].position)
        final_step = route.steps[-1]
        compatible = []
        for goal in goals_by_predecessor[predecessor]:
            ingress_direction = direction_between(
                final_step.position,
                Position(*goal),
            )
            if (
                final_step.entity != "underground-belt"
                or final_step.direction == ingress_direction
            ):
                compatible.append((goal, ingress_direction))
        if not compatible:
            available.discard(predecessor)
            if not available:
                return None
            continue
        goal, ingress_direction = compatible[0]
        return type(route)(
            (
                *route.steps[:-1],
                replace(final_step, direction=ingress_direction),
                BeltRouteStep(Position(*goal)),
            )
        )
    return None


def foreign_belt_egress_tiles(
    context: dict[str, Any],
) -> set[tuple[int, int]]:
    vectors = {
        int(Direction.NORTH): (0, -1),
        int(Direction.EAST): (1, 0),
        int(Direction.SOUTH): (0, 1),
        int(Direction.WEST): (-1, 0),
    }
    result: set[tuple[int, int]] = set()
    for blocker in context.get("blockers", []):
        entity_type = str(blocker.get("type", ""))
        if entity_type not in {
            "transport-belt",
            "underground-belt",
            "splitter",
        }:
            continue
        blocker_tile = tile(Position.from_dict(blocker.get("position")))
        vector = vectors.get(int(blocker.get("direction", Direction.NORTH)))
        if vector is not None:
            result.add((blocker_tile[0] + vector[0], blocker_tile[1] + vector[1]))
        if entity_type == "splitter":
            result.update(
                {
                    (blocker_tile[0] + dx, blocker_tile[1] + dy)
                    for dx in range(-2, 3)
                    for dy in range(-2, 3)
                }
            )
    return result


def existing_underground_interference(
    context: dict[str, Any],
    *,
    max_span: int,
) -> set[tuple[int, int, int]]:
    result: set[tuple[int, int, int]] = set()
    for blocker in context.get("blockers", []):
        if str(blocker.get("type", "")) != "underground-belt":
            continue
        blocker_tile = tile(Position.from_dict(blocker.get("position")))
        direction = int(blocker.get("direction", Direction.NORTH))
        axis = 0 if direction in {int(Direction.EAST), int(Direction.WEST)} else 1
        for offset in range(-max_span, max_span + 1):
            if axis == 0:
                result.add((blocker_tile[0] + offset, blocker_tile[1], axis))
            else:
                result.add((blocker_tile[0], blocker_tile[1] + offset, axis))
    return result


def rail_underground_occupancy(
    steps: Iterable[BeltRouteStep],
    *,
    max_span: int = 5,
) -> set[tuple[int, int, int]]:
    values = tuple(steps)
    return underground_tunnel_occupancy(values) | rail_underground_endpoint_occupancy(
        values, max_span=max_span
    )


def rail_underground_endpoint_occupancy(
    steps: Iterable[BeltRouteStep],
    *,
    max_span: int = 5,
) -> set[tuple[int, int, int]]:
    result: set[tuple[int, int, int]] = set()
    for step in steps:
        if step.entity != "underground-belt":
            continue
        step_tile = tile(step.position)
        direction = int(
            step.direction if step.direction is not None else Direction.NORTH
        )
        axis = 0 if direction in {int(Direction.EAST), int(Direction.WEST)} else 1
        for offset in range(-max_span, max_span + 1):
            if axis == 0:
                result.add((step_tile[0] + offset, step_tile[1], axis))
            else:
                result.add((step_tile[0], step_tile[1] + offset, axis))
    return result


def distance_squared(left: Position, right: Position) -> float:
    return (left.x - right.x) ** 2 + (left.y - right.y) ** 2


def route_is_simple_and_new(
    steps: tuple[BeltRouteStep, ...],
    planned_belts: set[tuple[int, int]],
) -> bool:
    tiles = tuple(tile(step.position) for step in steps)
    return len(tiles) == len(set(tiles)) and not (set(tiles[:-1]) & planned_belts)
