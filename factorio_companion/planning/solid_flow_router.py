from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from factorio_companion.contracts.models.planning import MaterialFlow
from factorio_companion.contracts.models.world import InputEndpoint
from factorio_companion.geometry.routing import (
    BeltRouteStep,
    bounded_path,
    bounded_path_via,
    bounded_path_with_underground,
    direction_between,
    maximum_route_tiles,
    position_distance,
    position_tile,
    underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, Position

from .catalog import PrototypeCatalog
from .solid_flow_preparation import SolidRoutingContext
from .solid_layout_state import SolidLayoutState


@dataclass
class _FlowRuntime:
    source_use_count: Counter[str] = field(default_factory=Counter)
    used_source_chests: dict[str, set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )
    target_use_count: Counter[str] = field(default_factory=Counter)
    source_route_sources: dict[str, list[tuple[Position, str]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    terminal_route_tails: dict[
        tuple[str, str, str],
        dict[tuple[int, int], tuple[Position, tuple[str, ...]]],
    ] = field(default_factory=lambda: defaultdict(dict))
    completed_bus_routes: dict[tuple[str, str, str], tuple[str, ...]] = field(
        default_factory=dict
    )
    material_flows: list[MaterialFlow] = field(default_factory=list)


@dataclass(frozen=True)
class _FlowSource:
    flow_id: str
    port_key: str
    bus_context: dict[str, Any] | None
    bus_route_key: tuple[str, str, str] | None
    target: Position
    source_key: str
    terminal_merge_key: tuple[str, str, str] | None
    terminal_network: dict[
        tuple[int, int],
        tuple[Position, tuple[str, ...]],
    ]
    source_position: Position
    source_dependency: str
    source_block_id: str
    choices: tuple[tuple[Position, Position, int], ...]


@dataclass(frozen=True)
class _SelectedRoute:
    target: Position
    inserter_position: Position
    direction: int
    path: tuple[Position, ...]
    underground_route: Any = None


def route_material_flows(
    state: SolidLayoutState,
    context: SolidRoutingContext,
    catalog: PrototypeCatalog,
    *,
    column_spacing: int,
    maximum_depth: int,
    route_variant: int,
) -> tuple[MaterialFlow, ...]:
    runtime = _FlowRuntime()
    for index, flow in enumerate(context.flow_specs, start=1):
        source = _prepare_flow_source(flow, index, context, state, runtime)
        if source is None:
            continue
        selected, attempts = _select_flow_route(
            flow,
            index,
            source,
            state,
            context,
            catalog,
            column_spacing=column_spacing,
            maximum_depth=maximum_depth,
            route_variant=route_variant,
        )
        if selected is None:
            _raise_flow_route_error(flow, source, context, attempts)
        _emit_selected_route(
            flow,
            source,
            selected,
            state,
            context,
            runtime,
        )
    return tuple(runtime.material_flows)


def _prepare_flow_source(
    flow: dict[str, Any],
    index: int,
    context: SolidRoutingContext,
    state: SolidLayoutState,
    runtime: _FlowRuntime,
) -> _FlowSource | None:
    flow_id = f"flow-{index:03d}-{flow['item']}"
    port_key = str(flow["port"]["id"])
    bus_context = (
        context.fixed_input_buses.get(str(flow["item"]))
        if flow["source_endpoint"]
        else None
    )
    bus_route_key = (
        (str(flow["item"]), str(flow["target_block"]), port_key)
        if bus_context is not None
        else None
    )
    if bus_route_key is not None and bus_route_key in runtime.completed_bus_routes:
        runtime.material_flows.append(
            MaterialFlow(
                flow_id,
                str(flow["item"]),
                float(flow["rate"]),
                str(flow["source_endpoint"]),
                "",
                str(flow["target_block"]),
                port_key,
                runtime.completed_bus_routes[bus_route_key],
            )
        )
        return None
    runtime.target_use_count[port_key] += 1
    target_position = flow["port"]["position"]
    target = Position(target_position.x, target_position.y)
    source_key = (
        f"input-bus:{flow['item']}:{flow['target_block']}:{port_key}"
        if bus_context is not None
        else str(flow["source_endpoint"] or flow["source_block"])
    )
    terminal_merge_key = (
        (str(flow["item"]), str(flow["target_block"]), port_key)
        if bus_context is None
        else None
    )
    terminal_network = (
        runtime.terminal_route_tails[terminal_merge_key]
        if terminal_merge_key is not None
        else {}
    )
    use_index = runtime.source_use_count[source_key]
    runtime.source_use_count[source_key] += 1
    source_position, source_dependency, source_block_id, dedicated_source = (
        _initial_flow_source(flow, target, bus_context, port_key, runtime)
    )
    should_branch = bool(
        bus_context is None
        and flow["source_endpoint"]
        and flow["source"].egress_inserter_position is not None
        and flow["source"].egress_belt_position is not None
    )
    if not flow["source_endpoint"]:
        should_branch = not dedicated_source
    branched_source = bus_context is not None
    if use_index > 0 and should_branch and runtime.source_route_sources.get(source_key):
        branch_candidates = [
            value
            for value in runtime.source_route_sources[source_key]
            if any(
                position_tile(value[0].offset(dx, dy)) not in state.occupied
                and position_tile(value[0].offset(dx * 2, dy * 2)) not in state.occupied
                and position_tile(value[0].offset(dx * 2, dy * 2))
                not in context.routing_blocked
                for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0))
            )
        ]
        source_position, source_dependency = min(
            branch_candidates or runtime.source_route_sources[source_key],
            key=lambda value: (
                position_distance(value[0], target),
                value[0].x,
                value[0].y,
                value[1],
            ),
        )
        branched_source = True
    choices = _source_choices(
        flow,
        source_position,
        target,
        bus_context,
        branched_source,
    )
    return _FlowSource(
        flow_id=flow_id,
        port_key=port_key,
        bus_context=bus_context,
        bus_route_key=bus_route_key,
        target=target,
        source_key=source_key,
        terminal_merge_key=terminal_merge_key,
        terminal_network=terminal_network,
        source_position=source_position,
        source_dependency=source_dependency,
        source_block_id=source_block_id,
        choices=choices,
    )


def _initial_flow_source(
    flow: dict[str, Any],
    target: Position,
    bus_context: dict[str, Any] | None,
    port_key: str,
    runtime: _FlowRuntime,
) -> tuple[Position, str, str, bool]:
    if bus_context is not None:
        branch_x = bus_context["branch_x_by_target"][
            (str(flow["target_block"]), port_key)
        ]
        return (
            Position(branch_x + 0.5, bus_context["bus_y"] + 0.5),
            bus_context["bus_actions"][branch_x],
            str(flow["target_block"]),
            False,
        )
    if flow["source_endpoint"]:
        return flow["source"].position, "", str(flow["target_block"]), False
    source_key = str(flow["source_block"])
    source_chests = (
        [flow["source_chest"]]
        if flow.get("source_chest") is not None
        else flow["source"]["output_chests"]
    )
    available_chests = [
        value
        for value in source_chests
        if str(value["action_id"]) not in runtime.used_source_chests[source_key]
    ]
    source_chest = min(
        available_chests or source_chests,
        key=lambda value: (
            position_distance(value["position"], target),
            value["position"].x,
            value["position"].y,
            str(value["action_id"]),
        ),
    )
    dedicated_source = bool(available_chests)
    if dedicated_source:
        runtime.used_source_chests[source_key].add(str(source_chest["action_id"]))
    return (
        source_chest["position"],
        str(source_chest["action_id"]),
        str(flow["source_block"]),
        dedicated_source,
    )


def _source_choices(
    flow: dict[str, Any],
    source_position: Position,
    target: Position,
    bus_context: dict[str, Any] | None,
    branched_source: bool,
) -> tuple[tuple[Position, Position, int], ...]:
    choices: tuple[tuple[Position, Position, int], ...] = (
        (source_position.offset(1, 0), source_position.offset(2, 0), Direction.WEST),
        (source_position.offset(0, 1), source_position.offset(0, 2), Direction.NORTH),
        (source_position.offset(0, -1), source_position.offset(0, -2), Direction.SOUTH),
        (source_position.offset(-1, 0), source_position.offset(-2, 0), Direction.EAST),
    )
    if bus_context is not None:
        choices = (
            (choices[1], choices[0], choices[3], choices[2])
            if target.y >= source_position.y
            else (choices[2], choices[0], choices[3], choices[1])
        )
    if flow["source_endpoint"] and not branched_source:
        endpoint: InputEndpoint = flow["source"]
        if (
            endpoint.egress_inserter_position is not None
            and endpoint.egress_belt_position is not None
        ):
            outward_direction = (
                endpoint.egress_direction
                if endpoint.egress_direction is not None
                else endpoint.direction
            )
            inserter_direction = {
                Direction.NORTH: Direction.SOUTH,
                Direction.EAST: Direction.WEST,
                Direction.SOUTH: Direction.NORTH,
                Direction.WEST: Direction.EAST,
            }.get(outward_direction, Direction.WEST)
            choices = (
                (
                    endpoint.egress_inserter_position,
                    endpoint.egress_belt_position,
                    inserter_direction,
                ),
            )
    if (
        flow["source_endpoint"]
        and len(choices) > 1
        and source_position.y - target.y > 12
    ):
        choices = (choices[3], choices[2], choices[0], choices[1])
    return choices


def _select_flow_route(
    flow: dict[str, Any],
    index: int,
    source: _FlowSource,
    state: SolidLayoutState,
    context: SolidRoutingContext,
    catalog: PrototypeCatalog,
    *,
    column_spacing: int,
    maximum_depth: int,
    route_variant: int,
) -> tuple[_SelectedRoute | None, list[dict[str, Any]]]:
    target_candidates = _target_candidates(source, state, context)
    selected: _SelectedRoute | None = None
    selected_score: tuple[Any, ...] | None = None
    attempts: list[dict[str, Any]] = []
    own_reserved = context.source_reservations.get(source.source_key, set())
    own_target_reserved = context.target_reservations.get(source.port_key, set())
    incompatible_exits = {
        tile
        for tile, materials in state.belt_exit_materials.items()
        if any(material != str(flow["item"]) for material in materials)
    }
    for candidate_target, belt_target in target_candidates:
        for inserter_position, start, direction in source.choices:
            if _route_endpoints_blocked(
                candidate_target,
                belt_target,
                inserter_position,
                start,
                state,
                context,
                own_reserved,
                incompatible_exits,
            ):
                attempts.append(
                    {
                        "target": position_tile(candidate_target),
                        "inserter": position_tile(inserter_position),
                        "start": position_tile(start),
                        "blocked": True,
                    }
                )
                continue
            candidate = _find_route_candidate(
                flow,
                index,
                candidate_target,
                belt_target,
                inserter_position,
                start,
                direction,
                source.source_position,
                state,
                context,
                catalog,
                own_reserved,
                own_target_reserved,
                incompatible_exits,
                column_spacing=column_spacing,
                maximum_depth=maximum_depth,
                route_variant=route_variant,
            )
            if candidate is None:
                attempts.append(
                    {
                        "target": position_tile(candidate_target),
                        "inserter": position_tile(inserter_position),
                        "start": position_tile(start),
                        "blocked": False,
                    }
                )
                continue
            downstream_count = len(
                source.terminal_network.get(
                    position_tile(belt_target),
                    (belt_target, ()),
                )[1]
            )
            step_count = (
                len(candidate.underground_route.steps)
                if candidate.underground_route is not None
                else len(candidate.path)
            )
            score = (
                step_count + downstream_count,
                step_count,
                position_tile(candidate_target)[1],
                position_tile(candidate_target)[0],
                position_tile(inserter_position)[1],
                position_tile(inserter_position)[0],
                int(direction),
            )
            if selected_score is None or score < selected_score:
                selected = candidate
                selected_score = score
            if not source.terminal_network:
                break
        if selected is not None and not source.terminal_network:
            break
    return selected, attempts


def _target_candidates(
    source: _FlowSource,
    state: SolidLayoutState,
    context: SolidRoutingContext,
) -> tuple[tuple[Position, Position], ...]:
    if source.terminal_network:
        belt_targets = [
            value[0]
            for _, value in sorted(
                source.terminal_network.items(),
                key=lambda item: (
                    position_distance(source.source_position, item[1][0]),
                    item[0][1],
                    item[0][0],
                ),
            )[:16]
        ]
    else:
        belt_targets = [source.target]
    candidates: list[tuple[Position, Position]] = []
    for belt_target in belt_targets:
        for dx, dy in ((-1, 0), (0, -1), (0, 1), (1, 0)):
            approach = belt_target.offset(dx, dy)
            if (
                position_tile(approach) not in state.occupied
                and position_tile(approach) not in context.routing_blocked
            ):
                candidates.append((approach, belt_target))
        if not source.terminal_network:
            candidates.append((belt_target, belt_target))
    unique = {
        (position_tile(target), position_tile(belt_target)): (target, belt_target)
        for target, belt_target in candidates
    }
    return tuple(
        sorted(
            unique.values(),
            key=lambda value: (
                position_distance(source.source_position, value[0]),
                position_distance(value[0], value[1]),
                value[0].y,
                value[0].x,
                value[1].y,
                value[1].x,
            ),
        )[:4]
    )


def _route_endpoints_blocked(
    candidate_target: Position,
    belt_target: Position,
    inserter_position: Position,
    start: Position,
    state: SolidLayoutState,
    context: SolidRoutingContext,
    own_reserved: set[tuple[int, int]],
    incompatible_exits: set[tuple[int, int]],
) -> bool:
    return bool(
        position_tile(candidate_target) == position_tile(inserter_position)
        or position_tile(belt_target) == position_tile(inserter_position)
        or position_tile(inserter_position) in state.occupied
        or position_tile(start) in state.occupied
        or position_tile(inserter_position) in state.site_blocked
        or position_tile(start) in state.site_blocked
        or position_tile(candidate_target) in state.site_blocked
        or position_tile(start) in incompatible_exits
        or position_tile(candidate_target) in incompatible_exits
        or (
            position_tile(inserter_position) in context.routing_blocked
            and position_tile(inserter_position) not in own_reserved
        )
        or (
            position_tile(start) in context.routing_blocked
            and position_tile(start) not in own_reserved
        )
    )


def _find_route_candidate(
    flow: dict[str, Any],
    index: int,
    candidate_target: Position,
    belt_target: Position,
    inserter_position: Position,
    start: Position,
    direction: int,
    source_position: Position,
    state: SolidLayoutState,
    context: SolidRoutingContext,
    catalog: PrototypeCatalog,
    own_reserved: set[tuple[int, int]],
    own_target_reserved: set[tuple[int, int]],
    incompatible_exits: set[tuple[int, int]],
    *,
    column_spacing: int,
    maximum_depth: int,
    route_variant: int,
) -> _SelectedRoute | None:
    source_tile = position_tile(source_position)
    start_tile = position_tile(start)
    escape_dx = max(-1, min(1, start_tile[0] - source_tile[0]))
    escape_dy = max(-1, min(1, start_tile[1] - source_tile[1]))
    escape_length = (
        6
        if flow["source_endpoint"]
        else max(5, column_spacing - 11)
        if (escape_dx, escape_dy) == (1, 0)
        else 2
    )
    allowed_escape = {
        (
            source_tile[0] + escape_dx * distance,
            source_tile[1] + escape_dy * distance,
        )
        for distance in range(1, escape_length + 1)
    }
    usable_source_reservation = (
        allowed_escape if flow["source_endpoint"] else own_reserved
    )
    compatible_source_reservation = (
        context.mergeable_endpoint_reservations.get(str(flow["item"]), set())
        if flow["source_endpoint"]
        else set()
    )
    path_blocked = _flow_path_blockers(
        candidate_target,
        inserter_position,
        start,
        state,
        context,
        allowed_escape,
        usable_source_reservation,
        compatible_source_reservation,
        own_target_reserved,
        incompatible_exits,
    )
    preferred_variants = _preferred_route_variants(
        flow,
        index,
        start,
        candidate_target,
        context,
        maximum_depth,
        route_variant,
    )
    route_limit = maximum_route_tiles(start, candidate_target)
    candidate_path: list[Position] = []
    for candidate_variant in preferred_variants:
        candidate_path = bounded_path_via(
            start,
            candidate_target,
            path_blocked,
            route_limit,
            candidate_variant,
            prefer_goal=True,
        )
        if candidate_path:
            break
    if candidate_path and len(candidate_path) > route_limit:
        candidate_path = []
    if not candidate_path:
        direct_path = bounded_path(
            start,
            candidate_target,
            set(),
            route_limit,
            prefer_goal=True,
        )
        if _direct_path_is_clear(
            direct_path,
            candidate_target,
            inserter_position,
            state,
            context,
            allowed_escape,
            usable_source_reservation,
            compatible_source_reservation,
            own_target_reserved,
            incompatible_exits,
        ):
            candidate_path = direct_path
    underground_route = None
    underground_entity = catalog.entities.get("underground-belt")
    if (
        not candidate_path
        and underground_entity is not None
        and underground_entity.available
        and "underground-belt" in catalog.items
    ):
        underground_route = bounded_path_with_underground(
            start,
            candidate_target,
            path_blocked,
            route_limit,
            tunnel_occupancy=state.underground_tunnels,
        )
    if not candidate_path and underground_route is None:
        return None
    return _SelectedRoute(
        target=belt_target,
        inserter_position=inserter_position,
        direction=direction,
        path=tuple(candidate_path),
        underground_route=underground_route,
    )


def _flow_path_blockers(
    candidate_target: Position,
    inserter_position: Position,
    start: Position,
    state: SolidLayoutState,
    context: SolidRoutingContext,
    allowed_escape: set[tuple[int, int]],
    usable_source_reservation: set[tuple[int, int]],
    compatible_source_reservation: set[tuple[int, int]],
    own_target_reserved: set[tuple[int, int]],
    incompatible_exits: set[tuple[int, int]],
) -> set[tuple[int, int]]:
    return (
        (
            context.routing_blocked
            - (allowed_escape - state.occupied - context.machine_footprint_tiles)
            - (
                usable_source_reservation
                - state.occupied
                - context.machine_footprint_tiles
            )
            - (
                compatible_source_reservation
                - state.occupied
                - context.machine_footprint_tiles
            )
            - (own_target_reserved - state.occupied - context.machine_footprint_tiles)
            - {position_tile(candidate_target), position_tile(start)}
        )
        | {position_tile(inserter_position)}
        | state.site_blocked
        | incompatible_exits
    )


def _preferred_route_variants(
    flow: dict[str, Any],
    index: int,
    start: Position,
    candidate_target: Position,
    context: SolidRoutingContext,
    maximum_depth: int,
    route_variant: int,
) -> tuple[int, ...]:
    if flow["source_endpoint"]:
        horizontal_distance = abs(candidate_target.x - start.x)
        vertical_distance = abs(candidate_target.y - start.y)
        preferred = (
            (0, 6, 5, 4, 3)
            if vertical_distance >= horizontal_distance
            else (0, 4, 3, 6, 5)
        )
    else:
        preferred = (
            (1, 0)
            if context.depth_by_block[str(flow["target_block"])] == maximum_depth
            else (0,)
        )
    if route_variant:
        mixed_seed = (
            route_variant * 1_103_515_245 + index * 12_345 + route_variant * index * 97
        ) & 0x7FFFFFFF
        seeded_variant = (mixed_seed >> (index % 11)) % 7
        preferred = tuple(dict.fromkeys((seeded_variant, *preferred)))
    return preferred


def _direct_path_is_clear(
    direct_path: list[Position],
    candidate_target: Position,
    inserter_position: Position,
    state: SolidLayoutState,
    context: SolidRoutingContext,
    allowed_escape: set[tuple[int, int]],
    usable_source_reservation: set[tuple[int, int]],
    compatible_source_reservation: set[tuple[int, int]],
    own_target_reserved: set[tuple[int, int]],
    incompatible_exits: set[tuple[int, int]],
) -> bool:
    return all(
        (
            state.entity_by_position.get(position_tile(position)) is None
            or position_tile(position) == position_tile(candidate_target)
        )
        and position_tile(position) not in context.machine_footprint_tiles
        and position_tile(position) not in state.site_blocked
        and position_tile(position) != position_tile(inserter_position)
        and position_tile(position) not in incompatible_exits
        and (
            position_tile(position) not in context.all_source_reserved
            or position_tile(position) in allowed_escape
            or position_tile(position) in usable_source_reservation
            or position_tile(position) in compatible_source_reservation
        )
        and (
            position_tile(position) not in context.all_target_reserved
            or position_tile(position) in own_target_reserved
        )
        for position in direct_path
    )


def _emit_selected_route(
    flow: dict[str, Any],
    source: _FlowSource,
    selected: _SelectedRoute,
    state: SolidLayoutState,
    context: SolidRoutingContext,
    runtime: _FlowRuntime,
) -> None:
    if selected.underground_route is not None:
        state.underground_tunnels.update(
            underground_tunnel_occupancy(selected.underground_route.steps)
        )
    selected_downstream = (
        source.terminal_network.get(
            position_tile(selected.target),
            (selected.target, ()),
        )[1]
        if source.terminal_network
        else ()
    )
    dependencies = (source.source_dependency,) if source.source_dependency else ()
    source_action = state.add(
        "fast-inserter",
        "fast-inserter",
        selected.inserter_position,
        selected.direction,
        f"source:{flow['item']}",
        depends_on=dependencies,
        block_id=source.source_block_id,
        flow_id=source.flow_id,
        filter_item=str(flow["item"]) if flow["source_endpoint"] else "",
    )
    route_actions = [source_action]
    route_belt_sources: list[tuple[Position, str]] = []
    route_belt_chain: list[tuple[Position, str]] = []
    previous_action = source_action
    route_steps = (
        list(selected.underground_route.steps)
        if selected.underground_route is not None
        else [BeltRouteStep(position) for position in selected.path]
    )
    for path_index, route_step in enumerate(route_steps):
        belt_direction = _route_step_direction(
            route_steps,
            path_index,
            selected.target,
        )
        belt_action = state.add(
            route_step.entity,
            route_step.entity,
            route_step.position,
            belt_direction,
            f"route:{flow['item']}",
            depends_on=(previous_action,),
            block_id=str(flow["target_block"]),
            flow_id=source.flow_id,
            port_id=str(flow["port"]["id"]),
            belt_to_ground_type=route_step.belt_to_ground_type,
        )
        route_actions.append(belt_action)
        route_belt_chain.append((route_step.position, belt_action))
        if route_step.entity == "transport-belt":
            route_belt_sources.append((route_step.position, belt_action))
        previous_action = belt_action
    new_route_belt_chain = list(route_belt_chain)
    target_action = state.action_by_position.get(position_tile(selected.target))
    if selected_downstream:
        for action_id in selected_downstream:
            if action_id not in route_actions:
                route_actions.append(action_id)
        route_belt_sources.append((selected.target, selected_downstream[0]))
        route_belt_chain.append((selected.target, selected_downstream[0]))
    elif target_action and target_action not in route_actions:
        route_actions.append(target_action)
        route_belt_sources.append((selected.target, target_action))
        route_belt_chain.append((selected.target, target_action))
    _update_terminal_network(
        source,
        selected,
        target_action,
        selected_downstream,
        new_route_belt_chain,
        route_belt_sources,
    )
    context.routing_blocked.add(position_tile(selected.inserter_position))
    context.routing_blocked.update(position_tile(step.position) for step in route_steps)
    runtime.source_route_sources[source.source_key].extend(route_belt_sources)
    flow_action_ids = tuple(dict.fromkeys(route_actions))
    if source.bus_route_key is not None:
        runtime.completed_bus_routes[source.bus_route_key] = flow_action_ids
    runtime.material_flows.append(
        MaterialFlow(
            source.flow_id,
            str(flow["item"]),
            float(flow["rate"]),
            str(flow["source_endpoint"]),
            str(flow["source_block"]),
            str(flow["target_block"]),
            str(flow["port"]["id"]),
            flow_action_ids,
        )
    )


def _route_step_direction(
    steps: list[BeltRouteStep],
    index: int,
    target: Position,
) -> int:
    step = steps[index]
    if step.direction is not None:
        return step.direction
    if index + 1 < len(steps):
        return direction_between(
            position_tile(step.position),
            position_tile(steps[index + 1].position),
        )
    if position_tile(step.position) != position_tile(target):
        return direction_between(
            position_tile(step.position),
            position_tile(target),
        )
    if index > 0:
        return direction_between(
            position_tile(steps[index - 1].position),
            position_tile(step.position),
        )
    return Direction.EAST


def _update_terminal_network(
    source: _FlowSource,
    selected: _SelectedRoute,
    target_action: str | None,
    selected_downstream: tuple[str, ...],
    new_route_belt_chain: list[tuple[Position, str]],
    route_belt_sources: list[tuple[Position, str]],
) -> None:
    if source.terminal_merge_key is None:
        return
    downstream = selected_downstream or ((target_action,) if target_action else ())
    if downstream:
        source.terminal_network.setdefault(
            position_tile(selected.target),
            (selected.target, tuple(downstream)),
        )
    new_action_ids = [action_id for _, action_id in new_route_belt_chain]
    branch_action_ids = {action_id for _, action_id in route_belt_sources}
    for source_index, (position, action_id) in enumerate(new_route_belt_chain):
        if action_id not in branch_action_ids:
            continue
        source.terminal_network[position_tile(position)] = (
            position,
            tuple(new_action_ids[source_index:]) + tuple(downstream),
        )


def _raise_flow_route_error(
    flow: dict[str, Any],
    source: _FlowSource,
    context: SolidRoutingContext,
    attempts: list[dict[str, Any]],
) -> None:
    target_tile = position_tile(source.target)
    neighbor_state = {
        str(tile): tile in context.routing_blocked
        for tile in (
            (target_tile[0] + 1, target_tile[1]),
            (target_tile[0] - 1, target_tile[1]),
            (target_tile[0], target_tile[1] + 1),
            (target_tile[0], target_tile[1] - 1),
        )
    }
    raise ValueError(
        f"could not route {flow['item']} from {source.source_key} "
        f"to {flow['target_block']} at {target_tile}; "
        f"target neighbors={neighbor_state}; attempts={attempts}"
    )
