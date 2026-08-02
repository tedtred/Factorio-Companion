from __future__ import annotations

import heapq
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from factorio_companion.models import Direction, Position


@dataclass(frozen=True)
class BeltRouteStep:
    position: Position
    entity: str = "transport-belt"
    belt_to_ground_type: str = ""
    direction: int | None = None


@dataclass(frozen=True)
class UndergroundRoute:
    steps: tuple[BeltRouteStep, ...]


def emit_belt_route_steps(
    route: Iterable[BeltRouteStep],
    emit: Callable[
        [BeltRouteStep, int, tuple[str, ...]],
        str,
    ],
    *,
    initial_dependency: str = "",
) -> tuple[str, ...]:
    """Emit a deterministic surface/underground belt action chain."""
    steps = tuple(route)
    action_ids: list[str] = []
    previous_action = initial_dependency
    for index, step in enumerate(steps):
        direction = step.direction
        if direction is None and index + 1 < len(steps):
            direction = direction_between(
                position_tile(step.position),
                position_tile(steps[index + 1].position),
            )
        if direction is None and index > 0:
            direction = direction_between(
                position_tile(steps[index - 1].position),
                position_tile(step.position),
            )
        if direction is None:
            direction = Direction.EAST
        dependencies = (previous_action,) if previous_action else ()
        previous_action = emit(step, int(direction), dependencies)
        action_ids.append(previous_action)
    return tuple(action_ids)


def position_tile(position: Position) -> tuple[int, int]:
    return math.floor(position.x), math.floor(position.y)


def site_blocker_tiles(
    values: Iterable[dict[str, Any]],
) -> set[tuple[int, int]]:
    blocked: set[tuple[int, int]] = set()
    for value in values:
        position = Position.from_dict(value.get("position"))
        box = value.get("bounding_box") or {}
        left_top = box.get("left_top") or box.get("left-top")
        right_bottom = box.get("right_bottom") or box.get("right-bottom")
        if not isinstance(left_top, dict) or not isinstance(
            right_bottom,
            dict,
        ):
            blocked.add(position_tile(position))
            continue
        minimum_x = math.floor(float(left_top.get("x", position.x)))
        minimum_y = math.floor(float(left_top.get("y", position.y)))
        maximum_x = math.ceil(float(right_bottom.get("x", position.x))) - 1
        maximum_y = math.ceil(float(right_bottom.get("y", position.y))) - 1
        blocked.update(
            (x, y)
            for x in range(minimum_x, maximum_x + 1)
            for y in range(minimum_y, maximum_y + 1)
        )
    return blocked


def site_belt_exit_tiles(
    values: Iterable[dict[str, Any]],
) -> set[tuple[int, int]]:
    exits: set[tuple[int, int]] = set()
    for value in values:
        if str(value.get("type", "")) not in {
            "transport-belt",
            "underground-belt",
            "loader",
            "loader-1x1",
            "splitter",
        }:
            continue
        offset = belt_direction_offset(int(value.get("direction", Direction.NORTH)))
        if offset is None:
            continue
        for tile in site_blocker_tiles((value,)):
            exits.add((tile[0] + offset[0], tile[1] + offset[1]))
    return exits


def position_distance(left: Position, right: Position) -> float:
    return math.hypot(left.x - right.x, left.y - right.y)


def direction_between(left: tuple[int, int], right: tuple[int, int]) -> int:
    dx = right[0] - left[0]
    dy = right[1] - left[1]
    if dx > 0:
        return int(Direction.EAST)
    if dx < 0:
        return int(Direction.WEST)
    if dy > 0:
        return int(Direction.SOUTH)
    return int(Direction.NORTH)


def maximum_route_tiles(start: Position, goal: Position) -> int:
    start_tile = position_tile(start)
    goal_tile = position_tile(goal)
    manhattan = abs(goal_tile[0] - start_tile[0]) + abs(goal_tile[1] - start_tile[1])
    return max(manhattan + 24, math.ceil(manhattan * 2.0) + 1)


def maximum_fluid_route_tiles(start: Position, goal: Position) -> int:
    start_tile = position_tile(start)
    goal_tile = position_tile(goal)
    manhattan = abs(goal_tile[0] - start_tile[0]) + abs(goal_tile[1] - start_tile[1])
    return max(manhattan + 24, math.ceil(manhattan * 2.25) + 1)


def _route_search_margin(
    start_tile: tuple[int, int],
    goal_tile: tuple[int, int],
    max_length: int,
) -> int:
    direct_steps = abs(goal_tile[0] - start_tile[0]) + abs(goal_tile[1] - start_tile[1])
    detour_steps = max(0, max_length - direct_steps - 1)
    return max(64, min(192, detour_steps // 2 + 16))


def bounded_pipe_path(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    underground_crossings: set[tuple[int, int]],
    max_length: int,
    *,
    max_underground_distance: int,
    underground_mouth_blocked: set[tuple[int, int]] | None = None,
) -> tuple[
    list[Position],
    set[tuple[tuple[int, int], tuple[int, int]]],
]:
    start_tile = position_tile(start)
    goal_tile = position_tile(goal)
    forbidden_mouths = underground_mouth_blocked or set()
    if not underground_crossings:
        return (
            bounded_path(start, goal, blocked, max_length),
            set(),
        )
    if start_tile == goal_tile:
        return [Position(*start_tile)], set()
    margin = _route_search_margin(
        start_tile,
        goal_tile,
        max_length,
    )
    min_x = min(start_tile[0], goal_tile[0]) - margin
    max_x = max(start_tile[0], goal_tile[0]) + margin
    min_y = min(start_tile[1], goal_tile[1]) - margin
    max_y = max(start_tile[1], goal_tile[1]) + margin

    def in_bounds(tile: tuple[int, int]) -> bool:
        return min_x <= tile[0] <= max_x and min_y <= tile[1] <= max_y

    def heuristic(tile: tuple[int, int]) -> int:
        return abs(goal_tile[0] - tile[0]) + abs(goal_tile[1] - tile[1])

    queue: list[tuple[int, int, int, int]] = [(heuristic(start_tile), 0, *start_tile)]
    costs = {start_tile: 0}
    previous: dict[
        tuple[int, int],
        tuple[
            tuple[int, int],
            tuple[tuple[int, int], ...],
            tuple[tuple[int, int], tuple[int, int]] | None,
        ],
    ] = {}
    directions = ((1, 0), (0, 1), (0, -1), (-1, 0))
    while queue:
        _, cost, x, y = heapq.heappop(queue)
        current = (x, y)
        if current == goal_tile:
            segments: list[
                tuple[
                    tuple[int, int],
                    tuple[tuple[int, int], ...],
                    tuple[
                        tuple[int, int],
                        tuple[int, int],
                    ]
                    | None,
                ]
            ] = []
            cursor = current
            while cursor != start_tile:
                prior, segment, underground = previous[cursor]
                segments.append((prior, segment, underground))
                cursor = prior
            segments.reverse()
            tiles = [start_tile]
            underground_edges: set[tuple[tuple[int, int], tuple[int, int]]] = set()
            for _, segment, underground in segments:
                tiles.extend(segment)
                if underground is not None:
                    underground_edges.add(underground)
            return (
                [Position(px, py) for px, py in tiles],
                underground_edges,
            )
        if cost != costs.get(current):
            continue
        for dx, dy in directions:
            adjacent = (x + dx, y + dy)
            candidates: list[
                tuple[
                    tuple[int, int],
                    int,
                    tuple[tuple[int, int], ...],
                    tuple[
                        tuple[int, int],
                        tuple[int, int],
                    ]
                    | None,
                ]
            ] = []
            if adjacent not in blocked or adjacent == goal_tile:
                candidates.append((adjacent, 1, (adjacent,), None))

            first_crossing = (x + dx * 2, y + dy * 2)
            if (
                adjacent not in blocked
                and adjacent not in forbidden_mouths
                and first_crossing in underground_crossings
            ):
                for crossing_distance in range(
                    2,
                    max_underground_distance + 2,
                ):
                    crossing_tile = (
                        x + dx * crossing_distance,
                        y + dy * crossing_distance,
                    )
                    if not in_bounds(crossing_tile):
                        break
                    if crossing_tile in underground_crossings:
                        continue
                    right_mouth = crossing_tile
                    mouth_distance = crossing_distance - 1
                    departure = (
                        right_mouth[0] + dx,
                        right_mouth[1] + dy,
                    )
                    if (
                        mouth_distance > max_underground_distance
                        or right_mouth in blocked
                        or right_mouth in forbidden_mouths
                        or departure in blocked
                        or not in_bounds(departure)
                    ):
                        break
                    candidates.append(
                        (
                            departure,
                            crossing_distance + 1,
                            (
                                adjacent,
                                right_mouth,
                                departure,
                            ),
                            (adjacent, right_mouth),
                        )
                    )
                    break
            for candidate, edge_cost, segment, underground in candidates:
                if not in_bounds(candidate):
                    continue
                next_cost = cost + edge_cost
                if next_cost > max_length:
                    continue
                if next_cost >= costs.get(candidate, max_length + 1):
                    continue
                costs[candidate] = next_cost
                if underground is not None:
                    left_mouth, right_mouth = underground
                    costs[left_mouth] = min(
                        costs.get(left_mouth, max_length + 1),
                        cost + 1,
                    )
                    costs[right_mouth] = min(
                        costs.get(right_mouth, max_length + 1),
                        next_cost - 1,
                    )
                previous[candidate] = (
                    current,
                    segment,
                    underground,
                )
                heapq.heappush(
                    queue,
                    (
                        next_cost + heuristic(candidate),
                        next_cost,
                        candidate[0],
                        candidate[1],
                    ),
                )
    return [], set()


def bounded_path(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    max_length: int,
    *,
    prefer_goal: bool = False,
) -> list[Position]:
    start_tile = position_tile(start)
    goal_tile = position_tile(goal)
    if start_tile == goal_tile:
        return [Position(*start_tile)]
    direct_steps = abs(goal_tile[0] - start_tile[0]) + abs(goal_tile[1] - start_tile[1])
    if direct_steps + 1 > max_length:
        return []
    margin = _route_search_margin(
        start_tile,
        goal_tile,
        max_length,
    )
    min_x = min(start_tile[0], goal_tile[0]) - margin
    max_x = max(start_tile[0], goal_tile[0]) + margin
    min_y = min(start_tile[1], goal_tile[1]) - margin
    max_y = max(start_tile[1], goal_tile[1]) + margin
    start_heuristic = abs(goal_tile[0] - start_tile[0]) + abs(
        goal_tile[1] - start_tile[1]
    )
    queue: list[tuple[int, int, int, int, int]] = [
        (
            start_heuristic,
            start_heuristic if prefer_goal else 0,
            0,
            *start_tile,
        )
    ]
    costs = {start_tile: 0}
    previous: dict[tuple[int, int], tuple[int, int]] = {}
    expansions = 0
    max_expansions = max(4096, min(32768, max_length * 48)) if prefer_goal else None
    while queue:
        _, _, cost, x, y = heapq.heappop(queue)
        current = (x, y)
        if current == goal_tile:
            path = [current]
            while path[-1] != start_tile:
                path.append(previous[path[-1]])
            path.reverse()
            if len(path) > max_length:
                return []
            return [Position(px, py) for px, py in path]
        if cost != costs.get(current):
            continue
        expansions += 1
        if max_expansions is not None and expansions > max_expansions:
            return []
        for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0)):
            candidate = (x + dx, y + dy)
            if not (min_x <= candidate[0] <= max_x and min_y <= candidate[1] <= max_y):
                continue
            if candidate in blocked and candidate != goal_tile:
                continue
            next_cost = cost + 1
            if next_cost + 1 > max_length:
                continue
            heuristic = abs(goal_tile[0] - candidate[0]) + abs(
                goal_tile[1] - candidate[1]
            )
            if next_cost + heuristic + 1 > max_length:
                continue
            if next_cost >= costs.get(candidate, max_length + margin * 4):
                continue
            costs[candidate] = next_cost
            previous[candidate] = current
            heapq.heappush(
                queue,
                (
                    next_cost + heuristic,
                    heuristic if prefer_goal else next_cost,
                    next_cost,
                    candidate[0],
                    candidate[1],
                ),
            )
    return []


def _bounded_path_with_underground_once(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    max_length: int,
    max_span: int = 5,
    tunnel_occupancy: set[tuple[int, int, int]] | None = None,
    endpoint_occupancy: set[tuple[int, int, int]] | None = None,
    goal_tiles: set[tuple[int, int]] | None = None,
) -> UndergroundRoute | None:
    start_tile = position_tile(start)
    targets = set(goal_tiles or {position_tile(goal)})
    if not targets:
        return None
    occupied_tunnels = tunnel_occupancy or set()
    occupied_endpoints = endpoint_occupancy or set()
    margin = 64
    minimum_x = min(start_tile[0], *(tile[0] for tile in targets)) - margin
    maximum_x = max(start_tile[0], *(tile[0] for tile in targets)) + margin
    minimum_y = min(start_tile[1], *(tile[1] for tile in targets)) - margin
    maximum_y = max(start_tile[1], *(tile[1] for tile in targets)) + margin
    goal_min_x = min(tile[0] for tile in targets)
    goal_max_x = max(tile[0] for tile in targets)
    goal_min_y = min(tile[1] for tile in targets)
    goal_max_y = max(tile[1] for tile in targets)
    direction_specs: tuple[tuple[int, int, int], ...] = (
        (1, 0, Direction.EAST),
        (0, 1, Direction.SOUTH),
        (0, -1, Direction.NORTH),
        (-1, 0, Direction.WEST),
    )

    # The third state value is the direction of an underground output. Values
    # above 100 retain that direction for one more surface step so consecutive
    # endpoints cannot pair ambiguously or immediately double back.
    start_state = (start_tile[0], start_tile[1], -1)
    costs = {start_state: 0}
    previous: dict[
        tuple[int, int, int],
        tuple[tuple[int, int, int], str, int | None],
    ] = {}

    def heuristic(tile: tuple[int, int]) -> int:
        delta_x = max(goal_min_x - tile[0], 0, tile[0] - goal_max_x)
        delta_y = max(goal_min_y - tile[1], 0, tile[1] - goal_max_y)
        manhattan = delta_x + delta_y
        return math.ceil((2 * manhattan) / max_span)

    start_heuristic = heuristic(start_tile)
    queue: list[tuple[int, int, int, int, int, int]] = [
        (
            start_heuristic,
            start_heuristic,
            0,
            start_tile[0],
            start_tile[1],
            -1,
        )
    ]

    def tunnel_conflicts(
        state: tuple[int, int, int],
        entrance: tuple[int, int],
        exit_tile: tuple[int, int],
    ) -> bool:
        axis = 0 if entrance[1] == exit_tile[1] else 1
        minimum = min(entrance[axis], exit_tile[axis])
        maximum = max(entrance[axis], exit_tile[axis])
        fixed = entrance[1 - axis]
        candidate_tiles = {
            (
                value if axis == 0 else fixed,
                fixed if axis == 0 else value,
                axis,
            )
            for value in range(minimum, maximum + 1)
        }
        return bool(candidate_tiles & occupied_tunnels)

    goal_state: tuple[int, int, int] | None = None
    expansions = 0
    max_expansions = max(
        4096,
        min(131072, max_length * 192),
    )
    while queue:
        _, _, cost, x, y, forced_direction = heapq.heappop(queue)
        current = (x, y, forced_direction)
        if cost != costs.get(current):
            continue
        expansions += 1
        if expansions > max_expansions:
            return None
        if (x, y) in targets:
            goal_state = current
            break
        if cost >= max_length:
            continue

        normal_specs = direction_specs
        cooling_down = forced_direction >= 100
        output_direction = forced_direction - 100 if cooling_down else forced_direction
        if cooling_down:
            reverse_direction = (output_direction + 8) % 16
            normal_specs = tuple(
                spec for spec in direction_specs if int(spec[2]) != reverse_direction
            )
        elif forced_direction >= 0:
            normal_specs = tuple(
                spec for spec in direction_specs if int(spec[2]) == forced_direction
            )
        for dx, dy, _ in normal_specs:
            candidate_tile = (x + dx, y + dy)
            parent_record = previous.get(current)
            if parent_record is not None and candidate_tile == (
                parent_record[0][0],
                parent_record[0][1],
            ):
                continue
            if not (
                minimum_x <= candidate_tile[0] <= maximum_x
                and minimum_y <= candidate_tile[1] <= maximum_y
            ):
                continue
            if candidate_tile in blocked and candidate_tile not in targets:
                continue
            candidate = (
                candidate_tile[0],
                candidate_tile[1],
                100 + forced_direction
                if forced_direction >= 0 and not cooling_down
                else -1,
            )
            next_cost = cost + 1
            if next_cost >= costs.get(candidate, max_length + 1):
                continue
            costs[candidate] = next_cost
            previous[candidate] = (current, "surface", None)
            heapq.heappush(
                queue,
                (
                    next_cost + heuristic(candidate_tile),
                    heuristic(candidate_tile),
                    next_cost,
                    candidate_tile[0],
                    candidate_tile[1],
                    candidate[2],
                ),
            )

        if forced_direction != -1:
            continue
        for dx, dy, direction in direction_specs:
            parent_record = previous.get(current)
            if (x, y) != start_tile:
                if parent_record is None:
                    continue
                parent = parent_record[0]
                if (parent[0], parent[1]) != (x - dx, y - dy):
                    continue
            for span in range(2, max_span + 1):
                exit_tile = (x + dx * span, y + dy * span)
                axis = 0 if dy == 0 else 1
                if not (
                    minimum_x <= exit_tile[0] <= maximum_x
                    and minimum_y <= exit_tile[1] <= maximum_y
                ):
                    continue
                if exit_tile in targets:
                    continue
                if exit_tile in blocked and exit_tile not in targets:
                    continue
                if (x, y, axis) in occupied_endpoints or (
                    exit_tile[0],
                    exit_tile[1],
                    axis,
                ) in occupied_endpoints:
                    continue
                if tunnel_conflicts(current, (x, y), exit_tile):
                    continue
                tunnel_tiles = {
                    (x + dx * distance, y + dy * distance)
                    for distance in range(1, span)
                }
                if not (tunnel_tiles & blocked):
                    continue
                candidate = (
                    exit_tile[0],
                    exit_tile[1],
                    int(direction),
                )
                next_cost = cost + 2
                if next_cost > max_length or next_cost >= costs.get(
                    candidate, max_length + 1
                ):
                    continue
                costs[candidate] = next_cost
                previous[candidate] = (
                    current,
                    "underground",
                    int(direction),
                )
                heapq.heappush(
                    queue,
                    (
                        next_cost + heuristic(exit_tile),
                        heuristic(exit_tile),
                        next_cost,
                        exit_tile[0],
                        exit_tile[1],
                        int(direction),
                    ),
                )

    if goal_state is None:
        return None
    states = [goal_state]
    transitions: list[tuple[str, int | None]] = []
    while states[-1] != start_state:
        parent, transition, transition_direction = previous[states[-1]]
        transitions.append((transition, transition_direction))
        states.append(parent)
    states.reverse()
    transitions.reverse()

    steps = [BeltRouteStep(Position(state[0], state[1])) for state in states]
    for index, (transition, transition_direction) in enumerate(transitions):
        if transition != "underground":
            continue
        steps[index] = BeltRouteStep(
            steps[index].position,
            "underground-belt",
            "input",
            transition_direction,
        )
        steps[index + 1] = BeltRouteStep(
            steps[index + 1].position,
            "underground-belt",
            "output",
            transition_direction,
        )
    return UndergroundRoute(tuple(steps))


def bounded_path_with_underground(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    max_length: int,
    max_span: int = 5,
    tunnel_occupancy: set[tuple[int, int, int]] | None = None,
    endpoint_occupancy: set[tuple[int, int, int]] | None = None,
) -> UndergroundRoute | None:
    return _bounded_path_with_underground_targets(
        start,
        {position_tile(goal)},
        blocked,
        max_length,
        max_span=max_span,
        tunnel_occupancy=tunnel_occupancy,
        endpoint_occupancy=endpoint_occupancy,
    )


def bounded_path_with_underground_to_any(
    start: Position,
    goals: set[tuple[int, int]],
    blocked: set[tuple[int, int]],
    max_length: int,
    max_span: int = 5,
    tunnel_occupancy: set[tuple[int, int, int]] | None = None,
    endpoint_occupancy: set[tuple[int, int, int]] | None = None,
) -> UndergroundRoute | None:
    return _bounded_path_with_underground_targets(
        start,
        goals,
        blocked,
        max_length,
        max_span=max_span,
        tunnel_occupancy=tunnel_occupancy,
        endpoint_occupancy=endpoint_occupancy,
    )


def _bounded_path_with_underground_targets(
    start: Position,
    goals: set[tuple[int, int]],
    blocked: set[tuple[int, int]],
    max_length: int,
    *,
    max_span: int,
    tunnel_occupancy: set[tuple[int, int, int]] | None,
    endpoint_occupancy: set[tuple[int, int, int]] | None,
) -> UndergroundRoute | None:
    targets = set(goals)
    if not targets:
        return None
    retry_blocked = set(blocked)
    start_tile = position_tile(start)
    representative = Position(*min(targets, key=lambda tile: (tile[1], tile[0])))

    for _ in range(8):
        route = _bounded_path_with_underground_once(
            start,
            representative,
            retry_blocked,
            max_length,
            max_span=max_span,
            tunnel_occupancy=tunnel_occupancy,
            endpoint_occupancy=endpoint_occupancy,
            goal_tiles=targets,
        )
        if route is None:
            return None

        positions = tuple(position_tile(step.position) for step in route.steps)
        first_index: dict[tuple[int, int], int] = {}
        loop: tuple[int, int] | None = None
        for index, position in enumerate(positions):
            if position in first_index:
                loop = (first_index[position], index)
                break
            first_index[position] = index
        if loop is None:
            return route

        counts: dict[tuple[int, int], int] = {}
        for position in positions:
            counts[position] = counts.get(position, 0) + 1
        loop_start, loop_end = loop
        candidates = [
            position_tile(step.position)
            for step in route.steps[loop_start + 1 : loop_end]
            if step.entity == "transport-belt"
            and position_tile(step.position) != start_tile
            and position_tile(step.position) not in targets
            and counts[position_tile(step.position)] == 1
        ]
        if not candidates:
            candidates = [
                position
                for position in positions[loop_start + 1 : loop_end]
                if position != start_tile and position not in targets
            ]
        if not candidates:
            return None
        retry_blocked.add(candidates[len(candidates) // 2])

    return None


def underground_tunnel_occupancy(
    steps: Iterable[BeltRouteStep],
) -> set[tuple[int, int, int]]:
    result: set[tuple[int, int, int]] = set()
    values = tuple(steps)
    for current, following in zip(values, values[1:], strict=False):
        if (
            current.entity != "underground-belt"
            or following.entity != "underground-belt"
            or current.belt_to_ground_type != "input"
            or following.belt_to_ground_type != "output"
        ):
            continue
        current_tile = position_tile(current.position)
        following_tile = position_tile(following.position)
        axis = 0 if current_tile[1] == following_tile[1] else 1
        minimum = min(current_tile[axis], following_tile[axis])
        maximum = max(current_tile[axis], following_tile[axis])
        fixed = current_tile[1 - axis]
        result.update(
            (
                value if axis == 0 else fixed,
                fixed if axis == 0 else value,
                axis,
            )
            for value in range(minimum, maximum + 1)
        )
    return result


def bounded_path_to_any(
    start: Position,
    goals: set[tuple[int, int]],
    blocked: set[tuple[int, int]],
    max_length: int,
) -> list[Position]:
    if not goals:
        return []
    start_tile = position_tile(start)
    if start_tile in goals:
        return [Position(*start_tile)]
    margin = 64
    min_x = min(start_tile[0], *(tile[0] for tile in goals)) - margin
    max_x = max(start_tile[0], *(tile[0] for tile in goals)) + margin
    min_y = min(start_tile[1], *(tile[1] for tile in goals)) - margin
    max_y = max(start_tile[1], *(tile[1] for tile in goals)) + margin

    goal_min_x = min(tile[0] for tile in goals)
    goal_max_x = max(tile[0] for tile in goals)
    goal_min_y = min(tile[1] for tile in goals)
    goal_max_y = max(tile[1] for tile in goals)

    def heuristic(tile: tuple[int, int]) -> int:
        delta_x = max(goal_min_x - tile[0], 0, tile[0] - goal_max_x)
        delta_y = max(goal_min_y - tile[1], 0, tile[1] - goal_max_y)
        return delta_x + delta_y

    queue: list[tuple[int, int, int, int]] = [(heuristic(start_tile), 0, *start_tile)]
    costs = {start_tile: 0}
    previous: dict[tuple[int, int], tuple[int, int]] = {}
    while queue:
        _, cost, x, y = heapq.heappop(queue)
        current = (x, y)
        if current in goals:
            path = [current]
            while path[-1] != start_tile:
                path.append(previous[path[-1]])
            path.reverse()
            if len(path) > max_length:
                return []
            return [Position(px, py) for px, py in path]
        if cost != costs.get(current):
            continue
        for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0)):
            candidate = (x + dx, y + dy)
            if not (min_x <= candidate[0] <= max_x and min_y <= candidate[1] <= max_y):
                continue
            if candidate in blocked and candidate not in goals:
                continue
            next_cost = cost + 1
            if next_cost >= costs.get(
                candidate,
                max_length + margin * 4,
            ):
                continue
            costs[candidate] = next_cost
            previous[candidate] = current
            heapq.heappush(
                queue,
                (
                    next_cost + heuristic(candidate),
                    next_cost,
                    candidate[0],
                    candidate[1],
                ),
            )
    return []


def bounded_path_via(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    max_length: int,
    variant: int,
    *,
    prefer_goal: bool = False,
) -> list[Position]:
    if variant == 0:
        return bounded_path(
            start,
            goal,
            blocked,
            max_length,
            prefer_goal=prefer_goal,
        )

    start_x, start_y = position_tile(start)
    goal_x, goal_y = position_tile(goal)
    sign_x = 1 if goal_x >= start_x else -1
    sign_y = 1 if goal_y >= start_y else -1
    mid_x = (start_x + goal_x) // 2
    mid_y = (start_y + goal_y) // 2
    direct_steps = abs(goal_x - start_x) + abs(goal_y - start_y)
    detour_budget = max(0, max_length - direct_steps - 1)
    perimeter_offset = max(
        1,
        min(
            _route_search_margin(
                (start_x, start_y),
                (goal_x, goal_y),
                max_length,
            )
            - 16,
            detour_budget // 2,
        ),
    )
    waypoints = {
        1: (goal_x - sign_x * 8, start_y),
        2: (start_x, goal_y - sign_y * 8),
        3: (
            mid_x,
            min(start_y, goal_y) - perimeter_offset,
        ),
        4: (
            mid_x,
            max(start_y, goal_y) + perimeter_offset,
        ),
        5: (
            min(start_x, goal_x) - perimeter_offset,
            mid_y,
        ),
        6: (
            max(start_x, goal_x) + perimeter_offset,
            mid_y,
        ),
    }
    waypoint = waypoints[variant]
    if waypoint in blocked:
        return []
    first = bounded_path(
        start,
        Position(*waypoint),
        blocked,
        max_length,
        prefer_goal=prefer_goal,
    )
    if not first:
        return []
    first_tiles = {position_tile(position) for position in first[:-1]}
    second = bounded_path(
        Position(*waypoint),
        goal,
        blocked | first_tiles,
        max_length - len(first) + 1,
        prefer_goal=prefer_goal,
    )
    if not second:
        return []
    path = first + second[1:]
    return path if len(path) <= max_length else []


def bounded_wire_path(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    max_wire_distance: float,
    bounds: tuple[int, int, int, int],
) -> list[Position]:
    start_tile = position_tile(start)
    goal_tile = position_tile(goal)
    left, top, right, bottom = bounds
    if max_wire_distance < 1:
        return []
    maximum_offset = math.floor(max_wire_distance)
    offsets = sorted(
        (
            (dx, dy)
            for dx in range(-maximum_offset, maximum_offset + 1)
            for dy in range(-maximum_offset, maximum_offset + 1)
            if (dx or dy) and math.hypot(dx, dy) <= max_wire_distance
        ),
        key=lambda value: (
            math.hypot(value[0], value[1]),
            value[1],
            value[0],
        ),
    )
    costs = {start_tile: 0}
    previous: dict[tuple[int, int], tuple[int, int]] = {}

    def heuristic(tile: tuple[int, int]) -> int:
        return math.ceil(
            math.hypot(
                goal_tile[0] - tile[0],
                goal_tile[1] - tile[1],
            )
            / max_wire_distance
        )

    queue: list[tuple[int, int, int, int]] = [
        (heuristic(start_tile), 0, start_tile[1], start_tile[0])
    ]
    while queue:
        _, cost, y, x = heapq.heappop(queue)
        current = (x, y)
        if cost != costs.get(current):
            continue
        if current == goal_tile:
            path = [current]
            while path[-1] != start_tile:
                path.append(previous[path[-1]])
            path.reverse()
            return [Position(px, py) for px, py in path]
        for dx, dy in offsets:
            candidate = (x + dx, y + dy)
            if not (left <= candidate[0] <= right and top <= candidate[1] <= bottom):
                continue
            if candidate in blocked and candidate != goal_tile:
                continue
            next_cost = cost + 1
            if next_cost >= costs.get(candidate, math.inf):
                continue
            costs[candidate] = next_cost
            previous[candidate] = current
            heapq.heappush(
                queue,
                (
                    next_cost + heuristic(candidate),
                    next_cost,
                    candidate[1],
                    candidate[0],
                ),
            )
    return []


def straight_pole_chain(
    start: Position, goal: Position, spacing: float
) -> list[Position]:
    distance = position_distance(start, goal)
    if distance <= spacing:
        return [goal]
    count = math.ceil(distance / spacing)
    return [
        Position(
            round(start.x + (goal.x - start.x) * index / count),
            round(start.y + (goal.y - start.y) * index / count),
        )
        for index in range(1, count + 1)
    ]


def belt_direction_offset(direction: int) -> tuple[int, int] | None:
    return {
        int(Direction.NORTH): (0, -1),
        int(Direction.EAST): (1, 0),
        int(Direction.SOUTH): (0, 1),
        int(Direction.WEST): (-1, 0),
    }.get(direction)
