from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import replace

from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.models import Direction, Position

from .routing import belt_direction_offset, direction_between, position_tile


def compact_fluid_pipe_actions(
    actions: Iterable[PlanAction],
    action_ids_by_route: dict[str, tuple[str, ...]],
    *,
    max_underground_distance: int,
) -> tuple[list[PlanAction], dict[str, tuple[str, ...]]]:
    action_list = list(actions)
    action_by_id = {action.id: action for action in action_list}
    tile_by_id = {
        action.id: position_tile(Position.from_dict(action.payload["position"]))
        for action in action_list
    }
    normal_id_by_fluid_tile = {
        (str(action.payload.get("fluid", "")), tile_by_id[action.id]): action.id
        for action in action_list
        if str(action.payload.get("entity", "")) == "pipe"
    }
    route_usage: Counter[str] = Counter()
    protected: set[str] = set()
    for route_ids in action_ids_by_route.values():
        unique_ids = tuple(dict.fromkeys(route_ids))
        route_usage.update(unique_ids)
        if unique_ids:
            protected.update((unique_ids[0], unique_ids[-1]))

    neighbors_by_id: dict[str, tuple[str, ...]] = {}
    for action in action_list:
        if str(action.payload.get("entity", "")) != "pipe":
            protected.add(action.id)
            continue
        tile = tile_by_id[action.id]
        fluid = str(action.payload.get("fluid", ""))
        neighbors = tuple(
            normal_id_by_fluid_tile[(fluid, neighbor)]
            for neighbor in (
                (tile[0] + 1, tile[1]),
                (tile[0], tile[1] + 1),
                (tile[0], tile[1] - 1),
                (tile[0] - 1, tile[1]),
            )
            if (fluid, neighbor) in normal_id_by_fluid_tile
        )
        neighbors_by_id[action.id] = neighbors
        if len(neighbors) != 2 or route_usage[action.id] > 1:
            protected.add(action.id)
            continue
        left = tile_by_id[neighbors[0]]
        right = tile_by_id[neighbors[1]]
        if left[0] != right[0] and left[1] != right[1]:
            protected.add(action.id)

    removed: set[str] = set()
    converted_directions: dict[str, int] = {}
    visited_edges: set[tuple[str, str]] = set()
    for start_id in sorted(protected):
        if start_id not in neighbors_by_id:
            continue
        for neighbor_id in neighbors_by_id[start_id]:
            first_edge = (min(start_id, neighbor_id), max(start_id, neighbor_id))
            if first_edge in visited_edges:
                continue
            chain = [start_id, neighbor_id]
            visited_edges.add(first_edge)
            previous_id = start_id
            current_id = neighbor_id
            while current_id not in protected:
                candidates = [
                    value
                    for value in neighbors_by_id.get(current_id, ())
                    if value != previous_id
                ]
                if len(candidates) != 1:
                    break
                next_id = candidates[0]
                visited_edges.add((min(current_id, next_id), max(current_id, next_id)))
                chain.append(next_id)
                previous_id, current_id = current_id, next_id
            if chain[-1] not in protected or len(chain) < 4:
                continue
            left_index = 1
            final_interior = len(chain) - 2
            while left_index + 2 <= final_interior:
                right_index = min(
                    left_index + max_underground_distance,
                    final_interior,
                )
                if right_index - left_index < 2:
                    break
                left_id = chain[left_index]
                right_id = chain[right_index]
                converted_directions[left_id] = direction_between(
                    tile_by_id[left_id],
                    tile_by_id[chain[left_index - 1]],
                )
                converted_directions[right_id] = direction_between(
                    tile_by_id[right_id],
                    tile_by_id[chain[right_index + 1]],
                )
                removed.update(chain[left_index + 1 : right_index])
                left_index = right_index + 2

    def expanded_dependencies(
        action_id: str,
        visiting: frozenset[str] = frozenset(),
    ) -> tuple[str, ...]:
        if action_id not in removed:
            return (action_id,)
        if action_id in visiting:
            raise ValueError("fluid compaction found a dependency cycle")
        action = action_by_id[action_id]
        expanded: list[str] = []
        for dependency in action.depends_on:
            expanded.extend(expanded_dependencies(dependency, visiting | {action_id}))
        return tuple(dict.fromkeys(expanded))

    compacted: list[PlanAction] = []
    for action in action_list:
        if action.id in removed:
            continue
        dependencies = tuple(
            dict.fromkeys(
                expanded
                for dependency in action.depends_on
                for expanded in expanded_dependencies(dependency)
            )
        )
        direction = converted_directions.get(action.id)
        if direction is None:
            compacted.append(replace(action, depends_on=dependencies))
            continue
        payload = dict(action.payload)
        payload["entity"] = "pipe-to-ground"
        payload["item"] = "pipe-to-ground"
        payload["direction"] = direction
        compacted.append(
            replace(
                action,
                description=(
                    f"Build dedicated {payload.get('fluid', '')} pipe-to-ground."
                ),
                payload=payload,
                depends_on=dependencies,
            )
        )

    compacted_routes: dict[str, tuple[str, ...]] = {}
    for route_id, route_ids in action_ids_by_route.items():
        retained: list[str] = []
        for action_id in route_ids:
            if action_id in removed:
                continue
            if not retained or retained[-1] != action_id:
                retained.append(action_id)
        compacted_routes[route_id] = tuple(retained)
    return compacted, compacted_routes


def validate_fluid_route_connectivity(
    route_id: str,
    action_ids: Iterable[str],
    actions: Iterable[PlanAction],
    *,
    max_underground_distance: int,
) -> None:
    action_by_id = {action.id: action for action in actions}
    route_actions = [action_by_id[action_id] for action_id in action_ids]
    for left, right in zip(route_actions, route_actions[1:], strict=False):
        left_position = position_tile(Position.from_dict(left.payload["position"]))
        right_position = position_tile(Position.from_dict(right.payload["position"]))
        delta_x = right_position[0] - left_position[0]
        delta_y = right_position[1] - left_position[1]
        distance = abs(delta_x) + abs(delta_y)
        left_entity = str(left.payload.get("entity", ""))
        right_entity = str(right.payload.get("entity", ""))
        if distance == 1:
            for action, position, other_position in (
                (left, left_position, right_position),
                (right, right_position, left_position),
            ):
                if action.payload.get("entity") != "pipe-to-ground":
                    continue
                offset = belt_direction_offset(
                    int(action.payload.get("direction", Direction.NORTH))
                )
                if (
                    offset is None
                    or (position[0] + offset[0], position[1] + offset[1])
                    != other_position
                ):
                    raise ValueError(
                        f"fluid route {route_id} connects "
                        f"{action.id} from the closed side"
                    )
            continue
        if (
            distance < 2
            or distance > max_underground_distance
            or left_entity != "pipe-to-ground"
            or right_entity != "pipe-to-ground"
            or (delta_x != 0 and delta_y != 0)
        ):
            raise ValueError(
                f"fluid route {route_id} has disconnected actions "
                f"{left.id} and {right.id}"
            )
        expected_left = direction_between(right_position, left_position)
        expected_right = direction_between(left_position, right_position)
        if (
            int(left.payload.get("direction", -1)) != expected_left
            or int(right.payload.get("direction", -1)) != expected_right
        ):
            raise ValueError(
                f"fluid route {route_id} has misoriented underground pair "
                f"{left.id} and {right.id}"
            )
