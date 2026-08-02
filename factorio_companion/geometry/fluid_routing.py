from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace

from factorio_companion.contracts.models.planning import (
    PlanAction,
)
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import EntitySpec, MachineSpec

from .routing import (
    belt_direction_offset,
    bounded_path,
    bounded_pipe_path,
    direction_between,
    maximum_fluid_route_tiles,
    position_tile,
)


def fluid_connection_positions(
    entity: EntitySpec | MachineSpec,
    position: Position,
    *,
    direction: int = 0,
    production_type: str = "",
    fluidbox_index: int = 0,
) -> tuple[Position, ...]:
    return tuple(
        point
        for point, _ in fluid_connection_points(
            entity,
            position,
            direction=direction,
            production_type=production_type,
            fluidbox_index=fluidbox_index,
        )
    )


def fluid_connection_points(
    entity: EntitySpec | MachineSpec,
    position: Position,
    *,
    direction: int = 0,
    production_type: str = "",
    fluidbox_index: int = 0,
) -> tuple[tuple[Position, int], ...]:
    orientation = (int(direction) // 4) % 4
    result: list[tuple[Position, int]] = []
    for fluidbox in entity.fluidboxes:
        if production_type and fluidbox.production_type != production_type:
            continue
        if fluidbox_index and fluidbox.index != fluidbox_index:
            continue
        for connection in fluidbox.pipe_connections:
            if not connection.positions:
                continue
            relative = connection.positions[
                min(orientation, len(connection.positions) - 1)
            ]
            connection_direction = (int(connection.direction) + int(direction)) % 16
            offset = belt_direction_offset(connection_direction)
            if offset is None:
                continue
            result.append(
                (
                    Position(
                        position.x + relative.x + offset[0],
                        position.y + relative.y + offset[1],
                    ),
                    connection_direction,
                )
            )
    return tuple(result)


@dataclass(frozen=True)
class FluidRouteRequest:
    id: str
    fluid: str
    source: Position
    target: Position
    source_dependency: str = ""
    target_dependency: str = ""
    block_id: str = ""
    source_clearance: tuple[Position, ...] = ()
    target_clearance: tuple[Position, ...] = ()


def compile_fluid_pipe_routes(
    routes: Iterable[FluidRouteRequest],
    *,
    blocked_tiles: Iterable[tuple[int, int]] = (),
    underground_crossing_tiles: Iterable[tuple[int, int]] = (),
    max_underground_distance: int = 10,
    owner_player: int = 0,
    idempotency_prefix: str = "fluid-route",
    action_id_prefix: str = "pipe",
    fluid_priority: tuple[str, ...] = (),
    compact_straight_runs: bool = False,
    grow_from_existing_network: bool = False,
) -> tuple[tuple[PlanAction, ...], dict[str, tuple[str, ...]]]:
    occupied = set(blocked_tiles)
    crossing_tiles = set(underground_crossing_tiles)
    pipe_fluid_by_tile: dict[tuple[int, int], str] = {}
    pipe_action_by_tile: dict[tuple[int, int], str] = {}
    pipe_entity_by_tile: dict[tuple[int, int], str] = {}
    pipe_direction_by_tile: dict[tuple[int, int], int] = {}
    actions: list[PlanAction] = []
    action_ids_by_route: dict[str, tuple[str, ...]] = {}
    priority = {fluid: index for index, fluid in enumerate(fluid_priority)}
    ordered_routes = sorted(
        routes,
        key=lambda value: (
            priority.get(value.fluid, len(priority)) if priority else 0,
            abs(position_tile(value.source)[0] - position_tile(value.target)[0])
            + abs(position_tile(value.source)[1] - position_tile(value.target)[1]),
            value.fluid,
            position_tile(value.source),
            position_tile(value.target),
            value.id,
        ),
    )
    port_fluid_by_tile: dict[tuple[int, int], str] = {}
    for route in ordered_routes:
        for tile in (
            position_tile(position)
            for position in (
                route.source,
                route.target,
                *route.source_clearance,
                *route.target_clearance,
            )
        ):
            existing = port_fluid_by_tile.get(tile)
            if existing is not None and existing != route.fluid:
                raise ValueError(
                    f"fluid port {tile[0]},{tile[1]} is assigned to both "
                    f"{existing} and {route.fluid}"
                )
            port_fluid_by_tile[tile] = route.fluid
    for tile, fluid in port_fluid_by_tile.items():
        for other, other_fluid in port_fluid_by_tile.items():
            if fluid != other_fluid and (
                abs(tile[0] - other[0]) + abs(tile[1] - other[1]) <= 1
            ):
                raise ValueError(
                    f"{fluid} port {tile[0]},{tile[1]} touches "
                    f"{other_fluid} port {other[0]},{other[1]}"
                )

    for route in ordered_routes:
        if not route.id or not route.fluid:
            raise ValueError("fluid routes require nonempty IDs and fluid names")
        declared_start = position_tile(route.source)
        target = position_tile(route.target)
        start = declared_start
        source_clearance = route.source_clearance
        source_dependency = route.source_dependency
        network_starts = [
            tile
            for tile, fluid in pipe_fluid_by_tile.items()
            if grow_from_existing_network
            and fluid == route.fluid
            and pipe_entity_by_tile.get(tile) == "pipe"
            and any(
                (
                    (tile[0] + dx, tile[1] + dy) not in occupied
                    or (tile[0] + dx, tile[1] + dy) == target
                )
                for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0))
            )
        ]
        network_starts.sort(
            key=lambda tile: (
                abs(tile[0] - target[0]) + abs(tile[1] - target[1]),
                tile[1],
                tile[0],
            )
        )
        incompatible = {
            (tile[0] + dx, tile[1] + dy)
            for tile, fluid in pipe_fluid_by_tile.items()
            if fluid != route.fluid
            for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))
        }
        incompatible.update(
            (tile[0] + dx, tile[1] + dy)
            for tile, fluid in port_fluid_by_tile.items()
            if fluid != route.fluid
            for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))
        )
        if start in incompatible or target in incompatible:
            raise ValueError(
                f"{route.fluid} port for {route.id} touches an incompatible "
                "planned fluid network"
            )
        target_leg = [
            target,
            *(position_tile(position) for position in route.target_clearance),
        ]
        existing_underground_tiles = {
            tile
            for tile, entity_name in pipe_entity_by_tile.items()
            if entity_name == "pipe-to-ground"
        }
        declared_distance = abs(declared_start[0] - target[0]) + abs(
            declared_start[1] - target[1]
        )
        for network_start in network_starts[:64]:
            network_distance = abs(network_start[0] - target[0]) + abs(
                network_start[1] - target[1]
            )
            if network_distance >= declared_distance:
                continue
            forced_candidate = {network_start, *target_leg}
            candidate_blocked = (
                occupied | incompatible | existing_underground_tiles
            ) - forced_candidate
            if not bounded_path(
                Position(network_start[0] + 0.5, network_start[1] + 0.5),
                Position(target_leg[-1][0] + 0.5, target_leg[-1][1] + 0.5),
                candidate_blocked,
                2000,
            ):
                continue
            start = network_start
            source_clearance = ()
            source_dependency = pipe_action_by_tile[network_start]
            break
        source_leg = [
            start,
            *(position_tile(position) for position in source_clearance),
        ]
        for leg in (source_leg, target_leg):
            for left, right in zip(leg, leg[1:], strict=False):
                if abs(left[0] - right[0]) + abs(left[1] - right[1]) != 1:
                    raise ValueError(
                        f"fluid route {route.id} has non-adjacent port clearance"
                    )
        main_start = source_leg[-1]
        main_target = target_leg[-1]
        forced_tiles = set(source_leg) | set(target_leg)
        path_blocked = (
            occupied | incompatible | existing_underground_tiles
        ) - forced_tiles
        surface_path_blocked = set(path_blocked)
        path: list[Position] = []
        underground_edges: set[tuple[tuple[int, int], tuple[int, int]]] = set()
        underground_direction_by_tile: dict[
            tuple[int, int],
            int,
        ] = {}
        geometry_conflicts: set[tuple[int, int]] = set()
        for _ in range(9):
            path, underground_edges = bounded_pipe_path(
                Position(main_start[0] + 0.5, main_start[1] + 0.5),
                Position(main_target[0] + 0.5, main_target[1] + 0.5),
                path_blocked,
                crossing_tiles - incompatible - forced_tiles,
                2000,
                max_underground_distance=max_underground_distance,
                underground_mouth_blocked={
                    tile
                    for tile, entity_name in pipe_entity_by_tile.items()
                    if entity_name != "pipe-to-ground"
                },
            )
            if not path:
                break
            underground_direction_by_tile = {}
            geometry_conflicts = set()
            for left, right in sorted(underground_edges):
                for tile, direction in (
                    (left, direction_between(right, left)),
                    (right, direction_between(left, right)),
                ):
                    existing_direction = underground_direction_by_tile.get(tile)
                    if (
                        existing_direction is not None
                        and existing_direction != direction
                    ):
                        geometry_conflicts.add(tile)
                    underground_direction_by_tile[tile] = direction
            for tile, direction in underground_direction_by_tile.items():
                if tile not in pipe_fluid_by_tile:
                    continue
                if (
                    pipe_entity_by_tile.get(tile) != "pipe-to-ground"
                    or pipe_direction_by_tile.get(tile) != direction
                ):
                    geometry_conflicts.add(tile)
            candidate_tiles = [
                *source_leg[:-1],
                *(position_tile(position) for position in path),
                *reversed(target_leg[:-1]),
            ]
            for tile in candidate_tiles:
                if tile not in pipe_fluid_by_tile:
                    continue
                expected_entity = (
                    "pipe-to-ground"
                    if tile in underground_direction_by_tile
                    else "pipe"
                )
                expected_direction = underground_direction_by_tile.get(
                    tile,
                    int(Direction.NORTH),
                )
                if (
                    pipe_entity_by_tile.get(tile) != expected_entity
                    or pipe_direction_by_tile.get(tile) != expected_direction
                ):
                    geometry_conflicts.add(tile)
            for index, tile in enumerate(candidate_tiles):
                entity_name = (
                    "pipe-to-ground"
                    if tile in underground_direction_by_tile
                    else pipe_entity_by_tile.get(tile, "pipe")
                )
                if entity_name != "pipe-to-ground":
                    continue
                direction = underground_direction_by_tile.get(
                    tile,
                    pipe_direction_by_tile.get(
                        tile,
                        int(Direction.NORTH),
                    ),
                )
                offset = belt_direction_offset(direction)
                if offset is None:
                    geometry_conflicts.add(tile)
                    continue
                surface_neighbor = (
                    tile[0] + offset[0],
                    tile[1] + offset[1],
                )
                for neighbor_index in (index - 1, index + 1):
                    if not 0 <= neighbor_index < len(candidate_tiles):
                        continue
                    neighbor = candidate_tiles[neighbor_index]
                    if (
                        abs(neighbor[0] - tile[0]) + abs(neighbor[1] - tile[1]) == 1
                        and neighbor != surface_neighbor
                    ):
                        geometry_conflicts.add(tile)
            if not geometry_conflicts:
                break
            path_blocked.update(geometry_conflicts)
        if not path:
            path = bounded_path(
                Position(main_start[0] + 0.5, main_start[1] + 0.5),
                Position(main_target[0] + 0.5, main_target[1] + 0.5),
                surface_path_blocked,
                2000,
            )
            underground_edges = set()
            underground_direction_by_tile = {}
            geometry_conflicts = set()
        if path and geometry_conflicts:
            raise ValueError(
                f"fluid route {route.id} has no reusable underground endpoint geometry"
            )
        if not path:
            neighbor_state = {
                f"{start[0] + dx},{start[1] + dy}": {
                    "occupied": (start[0] + dx, start[1] + dy) in occupied,
                    "incompatible": (
                        start[0] + dx,
                        start[1] + dy,
                    )
                    in incompatible,
                }
                for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0))
            }
            target_neighbor_state = {
                f"{target[0] + dx},{target[1] + dy}": {
                    "occupied": (target[0] + dx, target[1] + dy) in occupied,
                    "incompatible": (
                        target[0] + dx,
                        target[1] + dy,
                    )
                    in incompatible,
                }
                for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0))
            }
            direct_blockers: list[tuple[tuple[int, int], bool, bool]] = []
            direct_tiles: Iterable[tuple[int, int]]
            if main_start[0] == main_target[0]:
                direct_tiles = (
                    (main_start[0], y)
                    for y in range(
                        min(main_start[1], main_target[1]),
                        max(main_start[1], main_target[1]) + 1,
                    )
                )
            elif main_start[1] == main_target[1]:
                direct_tiles = (
                    (x, main_start[1])
                    for x in range(
                        min(main_start[0], main_target[0]),
                        max(main_start[0], main_target[0]) + 1,
                    )
                )
            else:
                direct_tiles = ()
            for tile in direct_tiles:
                if tile in path_blocked:
                    direct_blockers.append(
                        (tile, tile in occupied, tile in incompatible)
                    )
            raise ValueError(
                f"could not route {route.fluid} pipe {route.id} "
                f"from {main_start} to {main_target}; "
                f"source neighbors={neighbor_state}; "
                f"target neighbors={target_neighbor_state}; "
                f"direct blockers={direct_blockers[:32]}"
            )
        path_tiles = [
            *source_leg[:-1],
            *(position_tile(position) for position in path),
            *reversed(target_leg[:-1]),
        ]
        path_tiles = [
            tile
            for index, tile in enumerate(path_tiles)
            if index == 0 or tile != path_tiles[index - 1]
        ]
        route_goal = target
        route_goal_position = Position(
            route_goal[0] + 0.5,
            route_goal[1] + 0.5,
        )
        route_distance = (
            sum(
                abs(left[0] - right[0]) + abs(left[1] - right[1])
                for left, right in zip(path_tiles, path_tiles[1:], strict=False)
            )
            + 1
        )
        if route_distance > maximum_fluid_route_tiles(
            route.source,
            route_goal_position,
        ):
            route_bounds = [
                (
                    tile,
                    tile in occupied,
                    tile in incompatible,
                )
                for tile in (
                    (x, y)
                    for x in range(
                        min(main_start[0], main_target[0]),
                        max(main_start[0], main_target[0]) + 1,
                    )
                    for y in range(
                        min(main_start[1], main_target[1]),
                        max(main_start[1], main_target[1]) + 1,
                    )
                )
                if tile in occupied or tile in incompatible
            ][:24]
            raise ValueError(
                f"fluid route {route.id} uses {len(path_tiles)} pipes for a "
                f"{route_distance} routed tiles, a disproportionately long "
                f"detour from {start} to "
                f"{route_goal} (limit "
                f"{maximum_fluid_route_tiles(route.source, route_goal_position)}); "
                f"first direct-bounds blockers={route_bounds}"
            )

        route_actions: list[str] = []
        previous = source_dependency
        for tile in path_tiles:
            position = Position(tile[0] + 0.5, tile[1] + 0.5)
            entity_name = (
                "pipe-to-ground" if tile in underground_direction_by_tile else "pipe"
            )
            entity_direction = underground_direction_by_tile.get(
                tile,
                int(Direction.NORTH),
            )
            existing_fluid = pipe_fluid_by_tile.get(tile)
            if existing_fluid is not None:
                if existing_fluid != route.fluid:
                    raise ValueError(
                        f"pipe tile {tile[0]},{tile[1]} mixes "
                        f"{existing_fluid} with {route.fluid}"
                    )
                if (
                    pipe_entity_by_tile.get(tile) != entity_name
                    or pipe_direction_by_tile.get(tile) != entity_direction
                ):
                    raise ValueError(
                        f"fluid route {route.id} reuses {tile[0]},{tile[1]} "
                        "with incompatible underground geometry"
                    )
                previous = pipe_action_by_tile[tile]
                route_actions.append(previous)
                continue
            action_id = f"{action_id_prefix}-{len(actions):04d}-{route.fluid}"
            dependencies = tuple(
                dict.fromkeys(
                    value
                    for value in (
                        previous,
                        route.target_dependency,
                    )
                    if value
                )
            )
            actions.append(
                PlanAction(
                    id=action_id,
                    type="build",
                    description=(f"Build dedicated {route.fluid} {entity_name}."),
                    payload={
                        "entity": entity_name,
                        "item": entity_name,
                        "position": position.to_dict(),
                        "direction": entity_direction,
                        "owner_player": owner_player,
                        "fluid": route.fluid,
                        "flow_id": route.id,
                        "block_id": route.block_id,
                    },
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    depends_on=dependencies,
                    idempotency_key=(
                        f"{idempotency_prefix}:{route.id}:{tile[0]}:{tile[1]}"
                    ),
                )
            )
            pipe_fluid_by_tile[tile] = route.fluid
            pipe_action_by_tile[tile] = action_id
            pipe_entity_by_tile[tile] = entity_name
            pipe_direction_by_tile[tile] = entity_direction
            route_actions.append(action_id)
            previous = action_id
        _validate_fluid_route_connectivity(
            route.id,
            route_actions,
            actions,
            max_underground_distance=max_underground_distance,
        )
        action_ids_by_route[route.id] = tuple(route_actions)

    if compact_straight_runs:
        actions, action_ids_by_route = _compact_fluid_pipe_actions(
            actions,
            action_ids_by_route,
            max_underground_distance=max_underground_distance,
        )
        for route_id, route_action_ids in action_ids_by_route.items():
            _validate_fluid_route_connectivity(
                route_id,
                route_action_ids,
                actions,
                max_underground_distance=max_underground_distance,
            )
    return tuple(actions), action_ids_by_route


def _compact_fluid_pipe_actions(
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
        (
            str(action.payload.get("fluid", "")),
            tile_by_id[action.id],
        ): action.id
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
            first_edge = (
                min(start_id, neighbor_id),
                max(start_id, neighbor_id),
            )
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
                visited_edges.add(
                    (
                        min(current_id, next_id),
                        max(current_id, next_id),
                    )
                )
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
            expanded.extend(
                expanded_dependencies(
                    dependency,
                    visiting | {action_id},
                )
            )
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


def _validate_fluid_route_connectivity(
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
                    or (
                        position[0] + offset[0],
                        position[1] + offset[1],
                    )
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
        expected_left = direction_between(
            right_position,
            left_position,
        )
        expected_right = direction_between(
            left_position,
            right_position,
        )
        if (
            int(left.payload.get("direction", -1)) != expected_left
            or int(right.payload.get("direction", -1)) != expected_right
        ):
            raise ValueError(
                f"fluid route {route_id} has misoriented underground pair "
                f"{left.id} and {right.id}"
            )
