from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.models import Direction, Position

from .fluid_route_compaction import (
    compact_fluid_pipe_actions,
    validate_fluid_route_connectivity,
)
from .fluid_routing import FluidRouteRequest
from .routing import (
    belt_direction_offset,
    bounded_path,
    bounded_pipe_path,
    direction_between,
    maximum_fluid_route_tiles,
    position_tile,
)


@dataclass
class _RoutingState:
    occupied: set[tuple[int, int]]
    crossing_tiles: set[tuple[int, int]]
    max_underground_distance: int
    owner_player: int
    idempotency_prefix: str
    action_id_prefix: str
    pipe_fluid_by_tile: dict[tuple[int, int], str] = field(default_factory=dict)
    pipe_action_by_tile: dict[tuple[int, int], str] = field(default_factory=dict)
    pipe_entity_by_tile: dict[tuple[int, int], str] = field(default_factory=dict)
    pipe_direction_by_tile: dict[tuple[int, int], int] = field(default_factory=dict)
    actions: list[PlanAction] = field(default_factory=list)
    action_ids_by_route: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class _RouteContext:
    start: tuple[int, int]
    target: tuple[int, int]
    source_leg: tuple[tuple[int, int], ...]
    target_leg: tuple[tuple[int, int], ...]
    source_dependency: str
    incompatible: frozenset[tuple[int, int]]
    existing_underground_tiles: frozenset[tuple[int, int]]
    path_blocked: frozenset[tuple[int, int]]
    surface_path_blocked: frozenset[tuple[int, int]]
    forced_tiles: frozenset[tuple[int, int]]
    main_start: tuple[int, int]
    main_target: tuple[int, int]


def compile_fluid_pipe_routes_impl(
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
    state = _RoutingState(
        occupied=set(blocked_tiles),
        crossing_tiles=set(underground_crossing_tiles),
        max_underground_distance=max_underground_distance,
        owner_player=owner_player,
        idempotency_prefix=idempotency_prefix,
        action_id_prefix=action_id_prefix,
    )
    ordered_routes, port_fluids = _prepare_fluid_routes(
        routes,
        fluid_priority,
    )
    for route in ordered_routes:
        _compile_route(
            route,
            state,
            port_fluids,
            grow_from_existing_network=grow_from_existing_network,
        )

    if compact_straight_runs:
        state.actions, state.action_ids_by_route = compact_fluid_pipe_actions(
            state.actions,
            state.action_ids_by_route,
            max_underground_distance=max_underground_distance,
        )
        for route_id, route_action_ids in state.action_ids_by_route.items():
            validate_fluid_route_connectivity(
                route_id,
                route_action_ids,
                state.actions,
                max_underground_distance=max_underground_distance,
            )
    return tuple(state.actions), state.action_ids_by_route


def _prepare_fluid_routes(
    routes: Iterable[FluidRouteRequest],
    fluid_priority: tuple[str, ...],
) -> tuple[
    tuple[FluidRouteRequest, ...],
    dict[tuple[int, int], str],
]:
    priority = {fluid: index for index, fluid in enumerate(fluid_priority)}
    ordered_routes = tuple(
        sorted(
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
    return ordered_routes, port_fluid_by_tile


def _compile_route(
    route: FluidRouteRequest,
    state: _RoutingState,
    port_fluids: dict[tuple[int, int], str],
    *,
    grow_from_existing_network: bool,
) -> None:
    if not route.id or not route.fluid:
        raise ValueError("fluid routes require nonempty IDs and fluid names")
    context = _prepare_route_context(
        route,
        state,
        port_fluids,
        grow_from_existing_network=grow_from_existing_network,
    )
    path, underground_directions, geometry_conflicts = _find_route_path(
        route,
        context,
        state,
    )
    if path and geometry_conflicts:
        raise ValueError(
            f"fluid route {route.id} has no reusable underground endpoint geometry"
        )
    path_tiles = _require_route_path(
        route,
        context,
        state,
        path,
        underground_directions,
    )
    route_actions = _emit_route_actions(
        route,
        context,
        state,
        path_tiles,
        underground_directions,
    )
    validate_fluid_route_connectivity(
        route.id,
        route_actions,
        state.actions,
        max_underground_distance=state.max_underground_distance,
    )
    state.action_ids_by_route[route.id] = tuple(route_actions)


def _prepare_route_context(
    route: FluidRouteRequest,
    state: _RoutingState,
    port_fluids: dict[tuple[int, int], str],
    *,
    grow_from_existing_network: bool,
) -> _RouteContext:
    declared_start = position_tile(route.source)
    target = position_tile(route.target)
    start = declared_start
    source_clearance = route.source_clearance
    source_dependency = route.source_dependency
    network_starts = [
        tile
        for tile, fluid in state.pipe_fluid_by_tile.items()
        if grow_from_existing_network
        and fluid == route.fluid
        and state.pipe_entity_by_tile.get(tile) == "pipe"
        and any(
            (
                (tile[0] + dx, tile[1] + dy) not in state.occupied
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
        for tile, fluid in state.pipe_fluid_by_tile.items()
        if fluid != route.fluid
        for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))
    }
    incompatible.update(
        (tile[0] + dx, tile[1] + dy)
        for tile, fluid in port_fluids.items()
        if fluid != route.fluid
        for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))
    )
    if start in incompatible or target in incompatible:
        raise ValueError(
            f"{route.fluid} port for {route.id} touches an incompatible "
            "planned fluid network"
        )
    target_leg = (
        target,
        *(position_tile(position) for position in route.target_clearance),
    )
    existing_underground_tiles = {
        tile
        for tile, entity_name in state.pipe_entity_by_tile.items()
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
            state.occupied | incompatible | existing_underground_tiles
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
        source_dependency = state.pipe_action_by_tile[network_start]
        break
    source_leg = (
        start,
        *(position_tile(position) for position in source_clearance),
    )
    _validate_clearance_legs(route.id, source_leg, target_leg)
    main_start = source_leg[-1]
    main_target = target_leg[-1]
    forced_tiles = set(source_leg) | set(target_leg)
    path_blocked = (
        state.occupied | incompatible | existing_underground_tiles
    ) - forced_tiles
    return _RouteContext(
        start=start,
        target=target,
        source_leg=source_leg,
        target_leg=target_leg,
        source_dependency=source_dependency,
        incompatible=frozenset(incompatible),
        existing_underground_tiles=frozenset(existing_underground_tiles),
        path_blocked=frozenset(path_blocked),
        surface_path_blocked=frozenset(path_blocked),
        forced_tiles=frozenset(forced_tiles),
        main_start=main_start,
        main_target=main_target,
    )


def _validate_clearance_legs(
    route_id: str,
    source_leg: tuple[tuple[int, int], ...],
    target_leg: tuple[tuple[int, int], ...],
) -> None:
    for leg in (source_leg, target_leg):
        for left, right in zip(leg, leg[1:], strict=False):
            if abs(left[0] - right[0]) + abs(left[1] - right[1]) != 1:
                raise ValueError(
                    f"fluid route {route_id} has non-adjacent port clearance"
                )


def _find_route_path(
    route: FluidRouteRequest,
    context: _RouteContext,
    state: _RoutingState,
) -> tuple[
    list[Position],
    dict[tuple[int, int], int],
    set[tuple[int, int]],
]:
    path_blocked = set(context.path_blocked)
    path: list[Position] = []
    underground_direction_by_tile: dict[tuple[int, int], int] = {}
    geometry_conflicts: set[tuple[int, int]] = set()
    for _ in range(9):
        path, underground_edges = bounded_pipe_path(
            Position(context.main_start[0] + 0.5, context.main_start[1] + 0.5),
            Position(context.main_target[0] + 0.5, context.main_target[1] + 0.5),
            path_blocked,
            state.crossing_tiles
            - set(context.incompatible)
            - set(context.forced_tiles),
            2000,
            max_underground_distance=state.max_underground_distance,
            underground_mouth_blocked={
                tile
                for tile, entity_name in state.pipe_entity_by_tile.items()
                if entity_name != "pipe-to-ground"
            },
        )
        if not path:
            break
        underground_direction_by_tile, geometry_conflicts = (
            _underground_geometry_conflicts(
                context,
                state,
                path,
                underground_edges,
            )
        )
        if not geometry_conflicts:
            break
        path_blocked.update(geometry_conflicts)
    if not path:
        path = bounded_path(
            Position(context.main_start[0] + 0.5, context.main_start[1] + 0.5),
            Position(context.main_target[0] + 0.5, context.main_target[1] + 0.5),
            set(context.surface_path_blocked),
            2000,
        )
        underground_direction_by_tile = {}
        geometry_conflicts = set()
    return path, underground_direction_by_tile, geometry_conflicts


def _underground_geometry_conflicts(
    context: _RouteContext,
    state: _RoutingState,
    path: list[Position],
    underground_edges: set[tuple[tuple[int, int], tuple[int, int]]],
) -> tuple[dict[tuple[int, int], int], set[tuple[int, int]]]:
    directions: dict[tuple[int, int], int] = {}
    conflicts: set[tuple[int, int]] = set()
    for left, right in sorted(underground_edges):
        for tile, direction in (
            (left, direction_between(right, left)),
            (right, direction_between(left, right)),
        ):
            existing_direction = directions.get(tile)
            if existing_direction is not None and existing_direction != direction:
                conflicts.add(tile)
            directions[tile] = direction
    for tile, direction in directions.items():
        if tile not in state.pipe_fluid_by_tile:
            continue
        if (
            state.pipe_entity_by_tile.get(tile) != "pipe-to-ground"
            or state.pipe_direction_by_tile.get(tile) != direction
        ):
            conflicts.add(tile)
    candidate_tiles = _candidate_path_tiles(context, path)
    for tile in candidate_tiles:
        if tile not in state.pipe_fluid_by_tile:
            continue
        expected_entity = "pipe-to-ground" if tile in directions else "pipe"
        expected_direction = directions.get(tile, int(Direction.NORTH))
        if (
            state.pipe_entity_by_tile.get(tile) != expected_entity
            or state.pipe_direction_by_tile.get(tile) != expected_direction
        ):
            conflicts.add(tile)
    _check_underground_surface_sides(
        candidate_tiles,
        directions,
        state,
        conflicts,
    )
    return directions, conflicts


def _check_underground_surface_sides(
    candidate_tiles: list[tuple[int, int]],
    directions: dict[tuple[int, int], int],
    state: _RoutingState,
    conflicts: set[tuple[int, int]],
) -> None:
    for index, tile in enumerate(candidate_tiles):
        entity_name = (
            "pipe-to-ground"
            if tile in directions
            else state.pipe_entity_by_tile.get(tile, "pipe")
        )
        if entity_name != "pipe-to-ground":
            continue
        direction = directions.get(
            tile,
            state.pipe_direction_by_tile.get(tile, int(Direction.NORTH)),
        )
        offset = belt_direction_offset(direction)
        if offset is None:
            conflicts.add(tile)
            continue
        surface_neighbor = (tile[0] + offset[0], tile[1] + offset[1])
        for neighbor_index in (index - 1, index + 1):
            if not 0 <= neighbor_index < len(candidate_tiles):
                continue
            neighbor = candidate_tiles[neighbor_index]
            if (
                abs(neighbor[0] - tile[0]) + abs(neighbor[1] - tile[1]) == 1
                and neighbor != surface_neighbor
            ):
                conflicts.add(tile)


def _candidate_path_tiles(
    context: _RouteContext,
    path: list[Position],
) -> list[tuple[int, int]]:
    return [
        *context.source_leg[:-1],
        *(position_tile(position) for position in path),
        *reversed(context.target_leg[:-1]),
    ]


def _require_route_path(
    route: FluidRouteRequest,
    context: _RouteContext,
    state: _RoutingState,
    path: list[Position],
    underground_directions: dict[tuple[int, int], int],
) -> list[tuple[int, int]]:
    if not path:
        _raise_unroutable(route, context, state)
    path_tiles = _candidate_path_tiles(context, path)
    path_tiles = [
        tile
        for index, tile in enumerate(path_tiles)
        if index == 0 or tile != path_tiles[index - 1]
    ]
    route_goal_position = Position(
        context.target[0] + 0.5,
        context.target[1] + 0.5,
    )
    route_distance = (
        sum(
            abs(left[0] - right[0]) + abs(left[1] - right[1])
            for left, right in zip(path_tiles, path_tiles[1:], strict=False)
        )
        + 1
    )
    route_limit = maximum_fluid_route_tiles(route.source, route_goal_position)
    if route_distance > route_limit:
        route_bounds = [
            (tile, tile in state.occupied, tile in context.incompatible)
            for tile in (
                (x, y)
                for x in range(
                    min(context.main_start[0], context.main_target[0]),
                    max(context.main_start[0], context.main_target[0]) + 1,
                )
                for y in range(
                    min(context.main_start[1], context.main_target[1]),
                    max(context.main_start[1], context.main_target[1]) + 1,
                )
            )
            if tile in state.occupied or tile in context.incompatible
        ][:24]
        raise ValueError(
            f"fluid route {route.id} uses {len(path_tiles)} pipes for a "
            f"{route_distance} routed tiles, a disproportionately long "
            f"detour from {context.start} to {context.target} (limit "
            f"{route_limit}); first direct-bounds blockers={route_bounds}"
        )
    return path_tiles


def _raise_unroutable(
    route: FluidRouteRequest,
    context: _RouteContext,
    state: _RoutingState,
) -> None:
    neighbor_state = {
        f"{context.start[0] + dx},{context.start[1] + dy}": {
            "occupied": (context.start[0] + dx, context.start[1] + dy)
            in state.occupied,
            "incompatible": (context.start[0] + dx, context.start[1] + dy)
            in context.incompatible,
        }
        for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0))
    }
    target_neighbor_state = {
        f"{context.target[0] + dx},{context.target[1] + dy}": {
            "occupied": (context.target[0] + dx, context.target[1] + dy)
            in state.occupied,
            "incompatible": (context.target[0] + dx, context.target[1] + dy)
            in context.incompatible,
        }
        for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0))
    }
    direct_blockers: list[tuple[tuple[int, int], bool, bool]] = []
    if context.main_start[0] == context.main_target[0]:
        direct_tiles: Iterable[tuple[int, int]] = (
            (context.main_start[0], y)
            for y in range(
                min(context.main_start[1], context.main_target[1]),
                max(context.main_start[1], context.main_target[1]) + 1,
            )
        )
    elif context.main_start[1] == context.main_target[1]:
        direct_tiles = (
            (x, context.main_start[1])
            for x in range(
                min(context.main_start[0], context.main_target[0]),
                max(context.main_start[0], context.main_target[0]) + 1,
            )
        )
    else:
        direct_tiles = ()
    for tile in direct_tiles:
        if tile in context.path_blocked:
            direct_blockers.append(
                (tile, tile in state.occupied, tile in context.incompatible)
            )
    raise ValueError(
        f"could not route {route.fluid} pipe {route.id} "
        f"from {context.main_start} to {context.main_target}; "
        f"source neighbors={neighbor_state}; "
        f"target neighbors={target_neighbor_state}; "
        f"direct blockers={direct_blockers[:32]}"
    )


def _emit_route_actions(
    route: FluidRouteRequest,
    context: _RouteContext,
    state: _RoutingState,
    path_tiles: list[tuple[int, int]],
    underground_directions: dict[tuple[int, int], int],
) -> list[str]:
    route_actions: list[str] = []
    previous = context.source_dependency
    for tile in path_tiles:
        position = Position(tile[0] + 0.5, tile[1] + 0.5)
        entity_name = "pipe-to-ground" if tile in underground_directions else "pipe"
        entity_direction = underground_directions.get(tile, int(Direction.NORTH))
        existing_fluid = state.pipe_fluid_by_tile.get(tile)
        if existing_fluid is not None:
            if existing_fluid != route.fluid:
                raise ValueError(
                    f"pipe tile {tile[0]},{tile[1]} mixes "
                    f"{existing_fluid} with {route.fluid}"
                )
            if (
                state.pipe_entity_by_tile.get(tile) != entity_name
                or state.pipe_direction_by_tile.get(tile) != entity_direction
            ):
                raise ValueError(
                    f"fluid route {route.id} reuses {tile[0]},{tile[1]} "
                    "with incompatible underground geometry"
                )
            previous = state.pipe_action_by_tile[tile]
            route_actions.append(previous)
            continue
        action_id = f"{state.action_id_prefix}-{len(state.actions):04d}-{route.fluid}"
        dependencies = tuple(
            dict.fromkeys(
                value for value in (previous, route.target_dependency) if value
            )
        )
        state.actions.append(
            PlanAction(
                id=action_id,
                type="build",
                description=f"Build dedicated {route.fluid} {entity_name}.",
                payload={
                    "entity": entity_name,
                    "item": entity_name,
                    "position": position.to_dict(),
                    "direction": entity_direction,
                    "owner_player": state.owner_player,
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
                    f"{state.idempotency_prefix}:{route.id}:{tile[0]}:{tile[1]}"
                ),
            )
        )
        state.pipe_fluid_by_tile[tile] = route.fluid
        state.pipe_action_by_tile[tile] = action_id
        state.pipe_entity_by_tile[tile] = entity_name
        state.pipe_direction_by_tile[tile] = entity_direction
        route_actions.append(action_id)
        previous = action_id
    return route_actions
