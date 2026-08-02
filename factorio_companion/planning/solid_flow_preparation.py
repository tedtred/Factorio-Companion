from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from factorio_companion.contracts.models.planning import InputAllocation
from factorio_companion.contracts.models.world import InputEndpoint
from factorio_companion.geometry.routing import (
    belt_direction_offset,
    position_distance,
    position_tile,
)
from factorio_companion.models import Direction, Position

from .solid_layout_state import SolidLayoutState
from .types import ProductionNode


@dataclass
class SolidRoutingContext:
    block_specs: dict[str, dict[str, Any]]
    routing_blocked: set[tuple[int, int]]
    machine_footprint_tiles: set[tuple[int, int]]
    source_reservations: dict[str, set[tuple[int, int]]]
    mergeable_endpoint_reservations: dict[str, set[tuple[int, int]]]
    target_reservations: dict[str, set[tuple[int, int]]]
    all_source_reserved: set[tuple[int, int]]
    all_target_reserved: set[tuple[int, int]]
    flow_specs: list[dict[str, Any]]
    block_by_id: dict[str, dict[str, Any]]
    depth_by_block: dict[str, int]
    fixed_input_buses: dict[str, dict[str, Any]]


def prepare_solid_flows(
    state: SolidLayoutState,
    block_specs: dict[str, dict[str, Any]],
    product_node: dict[str, ProductionNode],
    endpoints: tuple[InputEndpoint, ...],
    allocations: tuple[InputAllocation, ...],
) -> SolidRoutingContext:
    (
        routing_blocked,
        machine_footprint_tiles,
        source_reservations,
        mergeable_endpoint_reservations,
        target_reservations,
        all_source_reserved,
        all_target_reserved,
    ) = _prepare_route_reservations(state, block_specs, endpoints)
    flow_specs, block_by_id, depth_by_block = _prepare_flow_specs(
        block_specs,
        product_node,
        endpoints,
        allocations,
    )
    fixed_input_buses = _build_fixed_input_buses(
        state,
        flow_specs,
        source_reservations,
        routing_blocked,
        all_source_reserved,
    )
    return SolidRoutingContext(
        block_specs=block_specs,
        routing_blocked=routing_blocked,
        machine_footprint_tiles=machine_footprint_tiles,
        source_reservations=source_reservations,
        mergeable_endpoint_reservations=mergeable_endpoint_reservations,
        target_reservations=target_reservations,
        all_source_reserved=all_source_reserved,
        all_target_reserved=all_target_reserved,
        flow_specs=flow_specs,
        block_by_id=block_by_id,
        depth_by_block=depth_by_block,
        fixed_input_buses=fixed_input_buses,
    )


def _prepare_route_reservations(
    state: SolidLayoutState,
    block_specs: dict[str, dict[str, Any]],
    endpoints: tuple[InputEndpoint, ...],
) -> tuple[
    set[tuple[int, int]],
    set[tuple[int, int]],
    dict[str, set[tuple[int, int]]],
    dict[str, set[tuple[int, int]]],
    dict[str, set[tuple[int, int]]],
    set[tuple[int, int]],
    set[tuple[int, int]],
]:
    routing_blocked = {
        position_tile(Position.from_dict(preview.get("position")))
        for preview in state.previews
    }
    machine_footprint_tiles: set[tuple[int, int]] = set()
    for preview in state.previews:
        if str(preview.get("role", "")).startswith("machine:"):
            center_x, center_y = position_tile(
                Position.from_dict(preview.get("position"))
            )
            footprint = {
                (center_x + dx, center_y + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)
            }
            machine_footprint_tiles.update(footprint)
            routing_blocked.update(footprint)
    routing_blocked.update(state.site_blocked)
    source_reservations: dict[str, set[tuple[int, int]]] = {}
    mergeable_endpoint_reservations: dict[str, set[tuple[int, int]]] = defaultdict(set)
    for endpoint in endpoints:
        reservation, mergeable = _endpoint_reservation(endpoint)
        source_reservations[endpoint.id] = reservation
        mergeable_endpoint_reservations[endpoint.item].update(mergeable)
    for spec in block_specs.values():
        reserved: set[tuple[int, int]] = set()
        for chest in spec["output_chests"]:
            position = chest["position"]
            axis_x, axis_y = chest["egress_offset"]
            reserved.update(
                position_tile(position.offset(axis_x * distance, axis_y * distance))
                for distance in range(1, 7)
            )
        source_reservations[str(spec["id"])] = reserved
    routing_blocked.update(
        tile
        for source_id, reserved in source_reservations.items()
        if source_id.startswith("block-")
        for tile in reserved
    )
    routing_blocked.update(
        tile
        for endpoint in endpoints
        if endpoint.egress_inserter_position is not None
        and endpoint.egress_belt_position is not None
        for tile in source_reservations[endpoint.id]
    )
    target_reservations: dict[str, set[tuple[int, int]]] = {}
    for spec in block_specs.values():
        for port in spec["ports"]:
            port_position: Position = port["position"]
            target_reservations[str(port["id"])] = {
                position_tile(port_position.offset(-distance, 0))
                for distance in range(1, 5)
            }
    all_source_reserved = {
        tile for reserved in source_reservations.values() for tile in reserved
    }
    all_target_reserved = {
        tile for reserved in target_reservations.values() for tile in reserved
    }
    return (
        routing_blocked,
        machine_footprint_tiles,
        source_reservations,
        mergeable_endpoint_reservations,
        target_reservations,
        all_source_reserved,
        all_target_reserved,
    )


def _endpoint_reservation(
    endpoint: InputEndpoint,
) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    if (
        endpoint.egress_inserter_position is not None
        and endpoint.egress_belt_position is not None
    ):
        egress_offset = belt_direction_offset(
            endpoint.egress_direction
            if endpoint.egress_direction is not None
            else endpoint.direction
        )
        reservation = (
            {
                position_tile(
                    endpoint.position.offset(
                        egress_offset[0] * distance,
                        egress_offset[1] * distance,
                    )
                )
                for distance in range(1, 7)
            }
            if egress_offset is not None
            else {
                position_tile(endpoint.egress_inserter_position),
                position_tile(endpoint.egress_belt_position),
            }
        )
        mergeable = (
            {
                position_tile(
                    endpoint.position.offset(
                        egress_offset[0] * distance,
                        egress_offset[1] * distance,
                    )
                )
                for distance in range(3, 7)
            }
            if egress_offset is not None
            else set()
        )
        return reservation, mergeable
    reservation = {
        position_tile(endpoint.position.offset(axis_x * distance, axis_y * distance))
        for axis_x, axis_y in ((1, 0), (0, 1), (0, -1), (-1, 0))
        for distance in range(1, 5)
    }
    return reservation, set()


def _prepare_flow_specs(
    block_specs: dict[str, dict[str, Any]],
    product_node: dict[str, ProductionNode],
    endpoints: tuple[InputEndpoint, ...],
    allocations: tuple[InputAllocation, ...],
) -> tuple[
    list[dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, int],
]:
    endpoint_by_id = {endpoint.id: endpoint for endpoint in endpoints}
    allocation_remaining = {
        allocation.endpoint_id: allocation.allocated_rate_per_minute
        for allocation in allocations
    }
    flow_specs, terminal_demands = _collect_block_demands(
        block_specs,
        product_node,
    )
    terminal_demands.sort(
        key=lambda demand: (
            -float(demand["rate"]),
            str(demand["item"]),
            str(demand["target_block"]),
            str(demand["port"]["id"]),
        )
    )
    for demand in terminal_demands:
        _allocate_terminal_demand(
            demand,
            allocations,
            allocation_remaining,
            endpoint_by_id,
            flow_specs,
        )
    block_by_id = {str(spec["id"]): spec for spec in block_specs.values()}
    consumers_by_source: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for flow in flow_specs:
        if flow["source_block"]:
            consumers_by_source[str(flow["source_block"])].add(
                (str(flow["target_block"]), str(flow["port"]["id"]))
            )
    if any(len(consumers) > 3 for consumers in consumers_by_source.values()):
        source = min(
            name
            for name, consumers in consumers_by_source.items()
            if len(consumers) > 3
        )
        raise ValueError(f"{source} exceeds the three-flow buffer fanout limit")
    depth_by_block = {
        str(spec["id"]): int(spec["depth"]) for spec in block_specs.values()
    }
    flow_specs.sort(key=lambda flow: _flow_route_key(flow, block_by_id, depth_by_block))
    return flow_specs, block_by_id, depth_by_block


def _collect_block_demands(
    block_specs: dict[str, dict[str, Any]],
    product_node: dict[str, ProductionNode],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    flow_specs: list[dict[str, Any]] = []
    terminal_demands: list[dict[str, Any]] = []
    for target_name in sorted(
        block_specs,
        key=lambda name: (block_specs[name]["depth"], name),
    ):
        target_spec = block_specs[target_name]
        target_node: ProductionNode = target_spec["node"]
        ports = {str(port["item"]): port for port in target_spec["ports"]}
        for ingredient in sorted(
            target_node.recipe.ingredients,
            key=lambda item: item.name,
        ):
            rate = target_node.crafts_per_minute * ingredient.amount
            source_node = product_node.get(ingredient.name)
            if source_node is None:
                terminal_demands.append(
                    {
                        "item": ingredient.name,
                        "rate": rate,
                        "target_block": target_spec["id"],
                        "port": ports[ingredient.name],
                    }
                )
                continue
            source_spec = block_specs[source_node.recipe.name]
            output_chests = tuple(
                sorted(
                    source_spec["output_chests"],
                    key=lambda chest: (
                        position_distance(
                            chest["position"],
                            ports[ingredient.name]["position"],
                        ),
                        -chest["position"].x,
                        chest["position"].y,
                        str(chest["action_id"]),
                    ),
                )
            )
            if not output_chests:
                raise ValueError(
                    f"{source_node.recipe.name} has no routed output ports"
                )
            per_output_rate = rate / len(output_chests)
            for source_chest in output_chests:
                flow_specs.append(
                    {
                        "item": ingredient.name,
                        "rate": per_output_rate,
                        "source_block": source_spec["id"],
                        "source_endpoint": "",
                        "target_block": target_spec["id"],
                        "port": ports[ingredient.name],
                        "source": source_spec,
                        "source_chest": source_chest,
                    }
                )
    return flow_specs, terminal_demands


def _allocate_terminal_demand(
    demand: dict[str, Any],
    allocations: tuple[InputAllocation, ...],
    allocation_remaining: dict[str, float],
    endpoint_by_id: dict[str, InputEndpoint],
    flow_specs: list[dict[str, Any]],
) -> None:
    remaining = float(demand["rate"])
    while remaining > 1e-6:
        matching = [
            allocation
            for allocation in allocations
            if allocation.item == demand["item"]
            and allocation_remaining.get(allocation.endpoint_id, 0.0) > 1e-6
        ]
        if not matching:
            break
        finishers = [
            allocation
            for allocation in matching
            if allocation_remaining[allocation.endpoint_id] + 1e-6 >= remaining
        ]
        if finishers:
            allocation = min(
                finishers,
                key=lambda value: (
                    endpoint_by_id[value.endpoint_id].position.y,
                    endpoint_by_id[value.endpoint_id].position.x,
                    value.endpoint_id,
                ),
            )
        else:
            allocation = min(
                matching,
                key=lambda value: (
                    -allocation_remaining[value.endpoint_id],
                    endpoint_by_id[value.endpoint_id].position.y,
                    endpoint_by_id[value.endpoint_id].position.x,
                    value.endpoint_id,
                ),
            )
        available = allocation_remaining[allocation.endpoint_id]
        amount = min(available, remaining)
        flow_specs.append(
            {
                "item": demand["item"],
                "rate": amount,
                "source_block": "",
                "source_endpoint": allocation.endpoint_id,
                "target_block": demand["target_block"],
                "port": demand["port"],
                "source": endpoint_by_id[allocation.endpoint_id],
            }
        )
        allocation_remaining[allocation.endpoint_id] = available - amount
        remaining -= amount
    if remaining > 1e-6:
        raise ValueError(
            f"allocated {demand['item']} inputs are short by {remaining:g}/min"
        )


def _flow_route_key(
    flow: dict[str, Any],
    block_by_id: dict[str, dict[str, Any]],
    depth_by_block: dict[str, int],
) -> tuple[Any, ...]:
    target_id = str(flow["target_block"])
    if flow["source_block"]:
        return (
            depth_by_block[target_id],
            target_id,
            0,
            str(flow["item"]),
            str(flow["port"]["id"]),
            position_distance(
                block_by_id[str(flow["source_block"])]["anchor"],
                block_by_id[target_id]["anchor"],
            ),
            str(flow["source_block"]),
        )
    source: InputEndpoint = flow["source"]
    source_type = (
        1
        if source.egress_inserter_position is not None
        and source.egress_belt_position is not None
        else 2
    )
    distance = (
        position_distance(source.position, flow["port"]["position"])
        if source_type == 1
        else abs(source.position.y - block_by_id[target_id]["anchor"].y)
    )
    return (
        depth_by_block[target_id],
        target_id,
        source_type,
        str(flow["item"]),
        str(flow["port"]["id"]),
        distance,
        source.id,
    )


def _build_fixed_input_buses(
    state: SolidLayoutState,
    flow_specs: list[dict[str, Any]],
    source_reservations: dict[str, set[tuple[int, int]]],
    routing_blocked: set[tuple[int, int]],
    all_source_reserved: set[tuple[int, int]],
) -> dict[str, dict[str, Any]]:
    fixed_flows_by_item: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for flow in flow_specs:
        if not flow["source_endpoint"]:
            continue
        endpoint: InputEndpoint = flow["source"]
        if (
            endpoint.egress_direction == Direction.SOUTH
            and endpoint.egress_inserter_position is not None
            and endpoint.egress_belt_position is not None
        ):
            fixed_flows_by_item[str(flow["item"])].append(flow)
    result: dict[str, dict[str, Any]] = {}
    for item, item_flows in sorted(fixed_flows_by_item.items()):
        bus = _try_build_input_bus(
            state,
            item,
            item_flows,
            source_reservations,
            routing_blocked,
            all_source_reserved,
        )
        if bus is not None:
            result[item] = bus
    return result


def _try_build_input_bus(
    state: SolidLayoutState,
    item: str,
    item_flows: list[dict[str, Any]],
    source_reservations: dict[str, set[tuple[int, int]]],
    routing_blocked: set[tuple[int, int]],
    all_source_reserved: set[tuple[int, int]],
) -> dict[str, Any] | None:
    item_endpoints = {
        str(flow["source_endpoint"]): flow["source"] for flow in item_flows
    }
    endpoint_rows = {
        position_tile(endpoint.position)[1] for endpoint in item_endpoints.values()
    }
    if len(item_endpoints) < 2 or len(endpoint_rows) != 1:
        return None
    target_keys = sorted(
        {(str(flow["target_block"]), str(flow["port"]["id"])) for flow in item_flows}
    )
    endpoint_tiles = {
        endpoint_id: position_tile(endpoint.position)
        for endpoint_id, endpoint in item_endpoints.items()
    }
    minimum_x = min(tile[0] for tile in endpoint_tiles.values())
    maximum_x = max(tile[0] for tile in endpoint_tiles.values())
    bus_y = (
        max(
            position_tile(endpoint.egress_belt_position)[1]
            for endpoint in item_endpoints.values()
        )
        + 6
    )
    own_source_reservations = {
        tile
        for endpoint_id in item_endpoints
        for tile in source_reservations[endpoint_id]
    }
    blocked_for_bus = (
        state.site_blocked
        | state.occupied
        | (routing_blocked - own_source_reservations)
    )
    target_positions = {
        (str(flow["target_block"]), str(flow["port"]["id"])): flow["port"]["position"]
        for flow in item_flows
    }
    branch_x_by_target, branch_reservations = _select_bus_branches(
        target_keys,
        target_positions,
        maximum_x,
        bus_y,
        blocked_for_bus,
    )
    if not branch_x_by_target:
        return None
    bus_end_x = max(branch_x_by_target.values())
    proposed_tiles = {(x, bus_y) for x in range(minimum_x, bus_end_x + 1)}
    for endpoint in item_endpoints.values():
        source_x, source_y = position_tile(endpoint.egress_belt_position)
        proposed_tiles.add(position_tile(endpoint.egress_inserter_position))
        proposed_tiles.update((source_x, y) for y in range(source_y, bus_y))
    if proposed_tiles & blocked_for_bus:
        return None
    lane_actions, lane_dependencies = _emit_bus_feeds(
        state,
        item,
        item_endpoints,
        bus_y,
    )
    bus_actions = _emit_bus_lane(
        state,
        item,
        minimum_x,
        bus_end_x,
        bus_y,
        lane_dependencies,
    )
    branch_tiles = {
        tile for reserved in branch_reservations.values() for tile in reserved
    }
    routing_blocked.update(proposed_tiles | branch_tiles)
    all_source_reserved.update(branch_tiles)
    for target_key, reserved in branch_reservations.items():
        source_reservations[f"input-bus:{item}:{target_key[0]}:{target_key[1]}"] = (
            reserved
        )
    return {
        "bus_y": bus_y,
        "branch_x_by_target": branch_x_by_target,
        "bus_actions": bus_actions,
        "lane_actions": lane_actions,
        "branch_reservations_by_target": branch_reservations,
    }


def _select_bus_branches(
    target_keys: list[tuple[str, str]],
    target_positions: dict[tuple[str, str], Position],
    maximum_x: int,
    bus_y: int,
    blocked_for_bus: set[tuple[int, int]],
) -> tuple[
    dict[tuple[str, str], int],
    dict[tuple[str, str], set[tuple[int, int]]],
]:
    branch_x_by_target: dict[tuple[str, str], int] = {}
    reservations: dict[tuple[str, str], set[tuple[int, int]]] = {}
    next_branch_x = maximum_x + 4
    for key in target_keys:
        target_position = target_positions[key]
        exit_y_step = 1 if target_position.y >= bus_y else -1
        for candidate_x in range(next_branch_x, maximum_x + 97):
            exit_tiles = {
                (candidate_x, bus_y),
                (candidate_x, bus_y + exit_y_step),
                (candidate_x, bus_y + exit_y_step * 2),
            }
            if not (exit_tiles & blocked_for_bus):
                branch_x_by_target[key] = candidate_x
                reservations[key] = exit_tiles
                next_branch_x = candidate_x + 4
                break
        else:
            return {}, {}
    return branch_x_by_target, reservations


def _emit_bus_feeds(
    state: SolidLayoutState,
    item: str,
    endpoints: dict[str, InputEndpoint],
    bus_y: int,
) -> tuple[dict[str, tuple[str, ...]], dict[int, str]]:
    lane_actions: dict[str, tuple[str, ...]] = {}
    lane_dependencies: dict[int, str] = {}
    for endpoint_id, endpoint in sorted(
        endpoints.items(),
        key=lambda value: (
            value[1].position.x,
            value[1].position.y,
            value[0],
        ),
    ):
        source_action = state.add(
            "fast-inserter",
            "fast-inserter",
            endpoint.egress_inserter_position,
            Direction.NORTH,
            f"source:{item}",
            block_id=f"input-bus-{item}",
        )
        action_ids = [source_action]
        previous_action = source_action
        source_x, source_y = position_tile(endpoint.egress_belt_position)
        for y in range(source_y, bus_y):
            previous_action = state.add(
                "transport-belt",
                "transport-belt",
                Position(source_x + 0.5, y + 0.5),
                Direction.SOUTH,
                f"route:{item}",
                depends_on=(previous_action,),
                block_id=f"input-bus-{item}",
            )
            action_ids.append(previous_action)
        lane_actions[endpoint_id] = tuple(action_ids)
        lane_dependencies[source_x] = previous_action
    return lane_actions, lane_dependencies


def _emit_bus_lane(
    state: SolidLayoutState,
    item: str,
    minimum_x: int,
    bus_end_x: int,
    bus_y: int,
    lane_dependencies: dict[int, str],
) -> dict[int, str]:
    actions: dict[int, str] = {}
    previous = ""
    for x in range(minimum_x, bus_end_x + 1):
        dependencies = tuple(
            value for value in (previous, lane_dependencies.get(x, "")) if value
        )
        previous = state.add(
            "transport-belt",
            "transport-belt",
            Position(x + 0.5, bus_y + 0.5),
            Direction.EAST,
            f"route:{item}",
            depends_on=dependencies,
            block_id=f"input-bus-{item}",
        )
        actions[x] = previous
    return actions
