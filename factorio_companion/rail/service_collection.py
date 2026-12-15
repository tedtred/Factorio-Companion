"""Mining-field grouping and belt collection phases for rail services."""

from __future__ import annotations

import math

from factorio_companion.geometry.routing import (
    BeltRouteStep,
    bounded_path_with_underground,
    underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, Position

from .routing import (
    bounded_path_to_belt_network,
    bounded_underground_path_to_belt_network,
    direction_between,
    rail_underground_endpoint_occupancy,
    route_is_simple_and_new,
    tile,
)
from .service_state import RailServiceState
from .types import RailPlanningError


def prepare_mining_groups(
    state: RailServiceState,
    selected_drills: list[Position],
) -> None:
    assembly = state.assembly
    service = state.service
    state.selected_drills = selected_drills
    for drill in selected_drills:
        center_x, center_y = tile(drill)
        assembly.planned_tiles.update(
            (x, y)
            for x in range(center_x - 1, center_x + 2)
            for y in range(center_y - 1, center_y + 2)
        )
    for drill in sorted(
        selected_drills,
        key=lambda position: (position.y, position.x),
    ):
        horizontal = (
            (Direction.EAST, (2, 0))
            if service.line_x >= drill.x
            else (Direction.WEST, (-2, 0))
        )
        opposite = (
            (Direction.WEST, (-2, 0))
            if horizontal[0] == Direction.EAST
            else (Direction.EAST, (2, 0))
        )
        candidates = (
            horizontal,
            (Direction.SOUTH, (0, 2)),
            (Direction.NORTH, (0, -2)),
            opposite,
        )
        unavailable = (
            assembly.blocked_world
            | assembly.planned_tiles
            | assembly.planned_belts
            | assembly.water
            | state.other_service_reservations
        )
        assigned = next(
            (
                option
                for option in candidates
                if tile(drill.offset(*option[1])) not in unavailable
            ),
            None,
        )
        if assigned is None:
            raise RailPlanningError(
                f"selected {service.item} drill at "
                f"{drill.x:g},{drill.y:g} has no legal output tile"
            )
        ordered_options = tuple(dict.fromkeys((assigned, *candidates)))
        state.drill_output_options[tile(drill)] = ordered_options
        assembly.planned_tiles.add(tile(drill.offset(*assigned[1])))

    for x, y in sorted(
        state.station_power_consumers,
        key=lambda power_tile: (power_tile[1], power_tile[0]),
    ):
        consumer = Position(x + 0.5, y + 0.5)
        if any(
            abs(point.x - consumer.x) <= assembly.pole_supply_radius
            and abs(point.y - consumer.y) <= assembly.pole_supply_radius
            for point in (
                *assembly.existing_power,
                *(value[1] for value in assembly.power_targets),
            )
        ):
            continue
        assembly.reserve_power_target(
            state.block_id,
            consumer,
            assembly.pole_supply_radius,
            excluded=state.station_reserved_tiles,
        )
    use_outside_order = state.routing_order == "outside-in" or (
        state.routing_order == "first-service-outside"
        and state.first_service_by_item[service.item] == service.service_id
    )
    if use_outside_order:
        routing_targets = tuple(
            sorted(
                state.loader_targets,
                key=lambda target: (
                    -abs(target.x - service.line_x),
                    target.y,
                    target.x,
                ),
            )
        )
        drills_by_x = sorted(
            selected_drills,
            key=lambda position: (
                -state.source_side * (position.x - service.line_x),
                -position.y,
                position.x,
            ),
        )
    else:
        routing_targets = tuple(
            sorted(
                state.loader_targets,
                key=lambda target: (
                    abs(target.x - service.line_x),
                    target.y,
                    target.x,
                ),
            )
        )
        drills_by_x = sorted(
            selected_drills,
            key=lambda position: (
                state.source_side * (position.x - service.line_x),
                -position.y,
                position.x,
            ),
        )
    group_count = len(routing_targets)
    group_size, larger_groups = divmod(len(drills_by_x), group_count)
    spatial_groups: list[list[Position]] = []
    group_start = 0
    for index in range(group_count):
        group_end = group_start + group_size + (1 if index < larger_groups else 0)
        spatial_groups.append(drills_by_x[group_start:group_end])
        group_start = group_end
    ordered_drill_groups = tuple(
        tuple(
            sorted(
                drills,
                key=lambda drill: (
                    -(abs(drill.x - target.x) + abs(drill.y - target.y)),
                    drill.y,
                    drill.x,
                ),
            )
        )
        for drills, target in zip(spatial_groups, routing_targets, strict=False)
    )
    group_networks = [
        {tile(target): int(state.approach_direction)} for target in routing_targets
    ]
    assembly.planned_tiles.difference_update(
        {
            tile(drill.offset(*state.drill_output_options[tile(drill)][0][1]))
            for drill in selected_drills
        }
    )
    state.group_records = tuple(
        (
            group_index,
            ordered_drills,
            target,
            network,
        )
        for group_index, (ordered_drills, target, network) in enumerate(
            zip(ordered_drill_groups, routing_targets, group_networks, strict=False),
            start=1,
        )
    )


def plan_collection_backbone(
    state: RailServiceState,
    group_index: int,
    ordered_drills: tuple[Position, ...],
    target: Position,
    network: dict[tuple[int, int], int],
    reserved_belts: set[tuple[int, int]],
    reserved_tunnels: set[tuple[int, int, int]],
    reserved_endpoints: set[tuple[int, int, int]],
) -> tuple[BeltRouteStep, ...]:
    assembly = state.assembly
    service = state.service
    minimum_drill_x = min(tile(drill)[0] - 1 for drill in ordered_drills)
    maximum_drill_x = max(tile(drill)[0] + 1 for drill in ordered_drills)
    minimum_drill_y = min(tile(drill)[1] for drill in ordered_drills)
    maximum_drill_y = max(tile(drill)[1] for drill in ordered_drills)
    group_center_x = (minimum_drill_x + maximum_drill_x) / 2
    target_side = 1 if target.x >= group_center_x else -1
    near_x = maximum_drill_x + 1 if target_side > 0 else minimum_drill_x - 1
    far_x = minimum_drill_x - 1 if target_side > 0 else maximum_drill_x + 1
    trunk_x_candidates = tuple(
        dict.fromkeys(
            (
                near_x,
                near_x + target_side,
                far_x,
                far_x - target_side,
            )
        )
    )
    target_is_south = target.y >= (minimum_drill_y + maximum_drill_y) / 2
    collection_endpoints = tuple(
        pair
        for margin in (3, 4, 2, 5, 6, 8)
        for pair in (
            (
                minimum_drill_y - margin,
                maximum_drill_y + margin,
            )
            if target_is_south
            else (
                maximum_drill_y + margin,
                minimum_drill_y - margin,
            ),
            (
                maximum_drill_y + margin,
                minimum_drill_y - margin,
            )
            if target_is_south
            else (
                minimum_drill_y - margin,
                maximum_drill_y + margin,
            ),
        )
    )
    candidates: list[tuple[int, int, int, tuple[BeltRouteStep, ...]]] = []
    diagnostics: list[str] = []
    for trunk_x in trunk_x_candidates:
        trunk_blocked = (
            assembly.blocked_world
            | assembly.planned_tiles
            | reserved_belts
            | assembly.water
            | state.other_service_reservations
        )
        for entry_y, exit_y in collection_endpoints:
            entry_tile = (trunk_x, entry_y)
            exit_tile = (trunk_x, exit_y)
            if entry_tile in trunk_blocked or exit_tile in trunk_blocked:
                diagnostics.append(f"x={trunk_x} exit={exit_y} has a blocked endpoint")
                continue
            collection = bounded_path_with_underground(
                Position(trunk_x + 0.5, entry_y + 0.5),
                Position(trunk_x + 0.5, exit_y + 0.5),
                trunk_blocked - {entry_tile, exit_tile},
                max(64, abs(exit_y - entry_y) + 64),
                max_span=5,
                tunnel_occupancy=reserved_tunnels,
                endpoint_occupancy=reserved_endpoints,
            )
            if collection is None or not route_is_simple_and_new(
                collection.steps,
                reserved_belts,
            ):
                diagnostics.append(f"x={trunk_x} exit={exit_y} has no collection lane")
                continue
            collection_tiles = {tile(step.position) for step in collection.steps}
            local_tunnels = reserved_tunnels | underground_tunnel_occupancy(
                collection.steps
            )
            local_endpoints = reserved_endpoints | rail_underground_endpoint_occupancy(
                collection.steps
            )
            routing_blocked = (
                trunk_blocked | set(network) | (collection_tiles - {exit_tile})
            )
            route = bounded_path_to_belt_network(
                Position(trunk_x + 0.5, exit_y + 0.5),
                network,
                routing_blocked - {exit_tile},
                8192,
                non_ingress=assembly.non_ingress_belts,
            )
            route_steps = tuple(BeltRouteStep(position) for position in route)
            if not route_steps and state.supports_underground:
                underground = bounded_underground_path_to_belt_network(
                    Position(trunk_x + 0.5, exit_y + 0.5),
                    network,
                    routing_blocked - {exit_tile},
                    8192,
                    max_span=5,
                    tunnel_occupancy=local_tunnels,
                    endpoint_occupancy=local_endpoints,
                    non_ingress=assembly.non_ingress_belts,
                )
                if underground is not None:
                    route_steps = underground.steps
            backbone = (*collection.steps[:-1], *route_steps)
            if not route_steps or not route_is_simple_and_new(
                tuple(backbone),
                reserved_belts,
            ):
                diagnostics.append(f"x={trunk_x} exit={exit_y} has no route")
                continue
            if _turns_into_tunnel(backbone):
                # The lane out starts with a tunnel at the collection's last
                # tile, pointing another way than the collection arrives. A
                # tunnel entrance only takes a belt from straight behind.
                diagnostics.append(
                    f"x={trunk_x} exit={exit_y} would side-load a tunnel entrance"
                )
                continue
            candidates.append((len(backbone), trunk_x, exit_y, tuple(backbone)))
    if not candidates:
        raise RailPlanningError(
            f"could not route {service.item} loading feeder "
            f"{group_index} collection backbone: " + "; ".join(diagnostics[:8])
        )
    return min(candidates, key=lambda candidate: candidate[:3])[3]


def _turns_into_tunnel(steps: tuple[BeltRouteStep, ...]) -> bool:
    """Whether a belt in the route runs into the side of a tunnel entrance."""

    for current, following in zip(steps, steps[1:], strict=False):
        if (
            following.entity != "underground-belt"
            or following.belt_to_ground_type != "input"
            or following.direction is None
        ):
            continue
        if current.entity == "underground-belt" and (
            current.belt_to_ground_type == "input"
        ):
            continue
        arriving = (
            int(current.direction)
            if current.direction is not None
            else direction_between(
                Position(
                    math.floor(current.position.x) + 0.5,
                    math.floor(current.position.y) + 0.5,
                ),
                Position(
                    math.floor(following.position.x) + 0.5,
                    math.floor(following.position.y) + 0.5,
                ),
            )
        )
        if arriving != int(following.direction):
            return True
    return False


def plan_collection_backbones(state: RailServiceState) -> None:
    assembly = state.assembly
    reserved_belts = set(assembly.planned_belts)
    reserved_tunnels = set(assembly.underground_tunnels)
    reserved_endpoints = set(assembly.underground_endpoints)
    for group_index, ordered_drills, target, network in state.group_records:
        backbone = plan_collection_backbone(
            state,
            group_index,
            ordered_drills,
            target,
            network,
            reserved_belts,
            reserved_tunnels,
            reserved_endpoints,
        )
        state.group_backbones[group_index] = backbone
        reserved_belts.update(tile(step.position) for step in backbone[:-1])
        reserved_tunnels.update(underground_tunnel_occupancy(backbone))
        reserved_endpoints.update(rail_underground_endpoint_occupancy(backbone))
    for _, _, _, network in state.group_records:
        state.service_network.update(network)
    for backbone in state.group_backbones.values():
        for current, following in zip(backbone, backbone[1:], strict=False):
            current_position = Position(
                math.floor(current.position.x) + 0.5,
                math.floor(current.position.y) + 0.5,
            )
            following_position = Position(
                math.floor(following.position.x) + 0.5,
                math.floor(following.position.y) + 0.5,
            )
            state.service_network[tile(current_position)] = (
                int(current.direction)
                if current.direction is not None
                else direction_between(current_position, following_position)
            )
    state.future_backbone_non_ingress = {
        tile(step.position)
        for backbone in state.group_backbones.values()
        for step in backbone[:-1]
        if step.entity == "underground-belt"
    }
    state.future_backbone_tiles = set().union(
        *(
            {tile(step.position) for step in backbone[:-1]}
            for backbone in state.group_backbones.values()
        )
    )
    assembly.planned_tiles.update(state.future_backbone_tiles)
    for backbone in state.group_backbones.values():
        assembly.underground_tunnels.update(underground_tunnel_occupancy(backbone))
        assembly.underground_endpoints.update(
            rail_underground_endpoint_occupancy(backbone)
        )


def _direct_route_candidates(
    state: RailServiceState,
    output_options: tuple[tuple[int, tuple[int, int]], ...],
    drill: Position,
    network: dict[tuple[int, int], int],
) -> list[tuple[int, int, Position, int, tuple[BeltRouteStep, ...]]]:
    assembly = state.assembly
    candidates = []
    for option_index, (direction, offset) in enumerate(output_options):
        output = drill.offset(*offset)
        output_tile = tile(output)
        routing_blocked = (
            assembly.blocked_world
            | assembly.planned_tiles
            | assembly.planned_belts
            | assembly.water
            | set(network)
            | state.other_service_reservations
        )
        if output_tile in routing_blocked and output_tile not in network:
            continue
        route = bounded_path_to_belt_network(
            output,
            network,
            routing_blocked - {output_tile},
            8192,
            non_ingress=(
                assembly.non_ingress_belts | state.future_backbone_non_ingress
            ),
        )
        route_steps = tuple(BeltRouteStep(position) for position in route)
        if route and route_is_simple_and_new(
            route_steps,
            assembly.planned_belts,
        ):
            candidates.append(
                (len(route), option_index, output, direction, route_steps)
            )
    return candidates


def _existing_network_candidates(
    state: RailServiceState,
    output_options: tuple[tuple[int, tuple[int, int]], ...],
    drill: Position,
) -> list[tuple[int, int, Position, int, tuple[BeltRouteStep, ...]]]:
    candidates = []
    for option_index, (direction, offset) in enumerate(output_options):
        output = drill.offset(*offset)
        output_tile = tile(output)
        if (
            output_tile in state.service_network
            and output_tile not in state.assembly.blocked_world
            and output_tile not in state.assembly.water
            and output_tile not in state.other_service_reservations
        ):
            candidates.append(
                (
                    1,
                    option_index,
                    output,
                    direction,
                    (BeltRouteStep(output),),
                )
            )
    return candidates


def _underground_route_candidates(
    state: RailServiceState,
    output_options: tuple[tuple[int, tuple[int, int]], ...],
    drill: Position,
    network: dict[tuple[int, int], int],
) -> list[tuple[int, int, Position, int, tuple[BeltRouteStep, ...]]]:
    assembly = state.assembly
    candidates = []
    if not state.supports_underground:
        return candidates
    for option_index, (direction, offset) in enumerate(output_options):
        output = drill.offset(*offset)
        output_tile = tile(output)
        routing_blocked = (
            assembly.blocked_world
            | assembly.planned_tiles
            | assembly.planned_belts
            | assembly.water
            | set(network)
            | state.other_service_reservations
        )
        if output_tile in routing_blocked and output_tile not in network:
            continue
        underground = bounded_underground_path_to_belt_network(
            output,
            network,
            routing_blocked - {output_tile},
            8192,
            max_span=5,
            tunnel_occupancy=assembly.underground_tunnels,
            endpoint_occupancy=assembly.underground_endpoints,
            non_ingress=(
                assembly.non_ingress_belts | state.future_backbone_non_ingress
            ),
        )
        if underground is None or not route_is_simple_and_new(
            underground.steps,
            assembly.planned_belts,
        ):
            continue
        candidates.append(
            (
                len(underground.steps),
                option_index,
                output,
                direction,
                underground.steps,
            )
        )
    return candidates


def _drill_route_candidates(
    state: RailServiceState,
    drill: Position,
    network: dict[tuple[int, int], int],
) -> list[tuple[int, int, Position, int, tuple[BeltRouteStep, ...]]]:
    output_options = state.drill_output_options[tile(drill)]
    candidates = _direct_route_candidates(
        state,
        output_options,
        drill,
        network,
    )
    if not candidates:
        candidates = _existing_network_candidates(
            state,
            output_options,
            drill,
        )
    if not candidates:
        candidates = _underground_route_candidates(
            state,
            output_options,
            drill,
            network,
        )
    if not candidates:
        candidates = _direct_route_candidates(
            state,
            output_options,
            drill,
            state.service_network,
        )
    if not candidates:
        candidates = _underground_route_candidates(
            state,
            output_options,
            drill,
            state.service_network,
        )
    return candidates


def _build_drill_route(
    state: RailServiceState,
    drill: Position,
    direction: int,
    route: tuple[BeltRouteStep, ...],
    flow_id: str,
    network: dict[tuple[int, int], int],
) -> None:
    assembly = state.assembly
    service = state.service
    downstream_belt = ""
    for current, following in reversed(tuple(zip(route, route[1:], strict=False))):
        current_position = Position(
            math.floor(current.position.x) + 0.5,
            math.floor(current.position.y) + 0.5,
        )
        following_position = Position(
            math.floor(following.position.x) + 0.5,
            math.floor(following.position.y) + 0.5,
        )
        belt_direction = (
            int(current.direction)
            if current.direction is not None
            else direction_between(current_position, following_position)
        )
        route_extra = {
            "material_item": service.item,
            "flow_id": flow_id,
        }
        if current.belt_to_ground_type:
            route_extra["belt_to_ground_type"] = current.belt_to_ground_type
        downstream_belt = assembly.add_build(
            current.entity,
            current_position,
            belt_direction,
            f"{service.item}:mine-to-loader",
            state.block_id,
            depends_on=(downstream_belt,) if downstream_belt else (),
            extra=route_extra,
        )
        assembly.planned_belts.add(tile(current_position))
        network[tile(current_position)] = belt_direction
        state.service_network[tile(current_position)] = belt_direction
    assembly.add_build(
        "electric-mining-drill",
        drill,
        direction,
        f"{service.item}:mine",
        state.block_id,
        depends_on=(downstream_belt,) if downstream_belt else (),
    )
    assembly.drill_contracts.append(drill.to_dict())
    assembly.underground_tunnels.update(underground_tunnel_occupancy(route))
    assembly.underground_endpoints.update(rail_underground_endpoint_occupancy(route))


def build_mining_routes(state: RailServiceState) -> None:
    assembly = state.assembly
    service = state.service
    for group_index, ordered_drills, _target, network in state.group_records:
        backbone = state.group_backbones[group_index]
        assembly.planned_tiles.difference_update(
            tile(step.position) for step in backbone[:-1]
        )
        flow_id = f"{service.service_id}-feeder-{group_index}"
        backbone_previous = ""
        for current, following in zip(backbone, backbone[1:], strict=False):
            current_position = Position(
                math.floor(current.position.x) + 0.5,
                math.floor(current.position.y) + 0.5,
            )
            following_position = Position(
                math.floor(following.position.x) + 0.5,
                math.floor(following.position.y) + 0.5,
            )
            belt_direction = (
                int(current.direction)
                if current.direction is not None
                else direction_between(current_position, following_position)
            )
            extra = {
                "material_item": service.item,
                "flow_id": flow_id,
            }
            if current.belt_to_ground_type:
                extra["belt_to_ground_type"] = current.belt_to_ground_type
            backbone_previous = assembly.add_build(
                current.entity,
                current_position,
                belt_direction,
                f"{service.item}:collection-backbone",
                state.block_id,
                depends_on=(backbone_previous,) if backbone_previous else (),
                extra=extra,
            )
            assembly.planned_belts.add(tile(current_position))
            network[tile(current_position)] = belt_direction
        assembly.underground_tunnels.update(underground_tunnel_occupancy(backbone))
        assembly.underground_endpoints.update(
            rail_underground_endpoint_occupancy(backbone)
        )

        for drill_index, drill in enumerate(ordered_drills, start=1):
            candidates = _drill_route_candidates(state, drill, network)
            if not candidates:
                output_diagnostics = []
                for direction, offset in state.drill_output_options[tile(drill)]:
                    output_tile = tile(drill.offset(*offset))
                    blockers = []
                    if output_tile in assembly.blocked_world:
                        blockers.append("world")
                    if output_tile in assembly.planned_tiles:
                        blockers.append("planned")
                    if output_tile in assembly.planned_belts:
                        blockers.append("belt")
                    if output_tile in assembly.water:
                        blockers.append("water")
                    if output_tile in network:
                        blockers.append("network")
                    if output_tile in state.future_backbone_tiles:
                        blockers.append("future-backbone")
                    output_diagnostics.append(
                        f"{output_tile[0]},{output_tile[1]}="
                        f"{'+'.join(blockers) or 'unroutable'}"
                        f"/{int(direction)}"
                    )
                raise RailPlanningError(
                    f"could not route {service.item} drill "
                    f"{drill_index} at {drill.x:g},{drill.y:g} "
                    f"to loading feeder {group_index}: " + "; ".join(output_diagnostics)
                )
            _, _, _, direction, route = min(candidates)
            _build_drill_route(
                state,
                drill,
                direction,
                route,
                flow_id,
                network,
            )


def reserve_drill_power(state: RailServiceState) -> None:
    assembly = state.assembly
    for drill in sorted(
        state.selected_drills,
        key=lambda position: (position.y, position.x),
    ):
        if any(
            abs(point.x - drill.x) <= assembly.pole_supply_radius
            and abs(point.y - drill.y) <= assembly.pole_supply_radius
            for point in (
                *assembly.existing_power,
                *(value[1] for value in assembly.power_targets),
            )
        ):
            continue
        assembly.reserve_power_target(
            state.block_id,
            drill,
            assembly.pole_supply_radius,
        )
