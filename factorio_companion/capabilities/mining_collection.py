from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import permutations
from typing import Any

from factorio_companion.capabilities.mining_context import MiningPlanContext
from factorio_companion.capabilities.mining_fluids import (
    append_mining_pipe_actions,
    compile_mining_fluid_network,
)
from factorio_companion.capabilities.mining_policy import mining_rate_per_drill
from factorio_companion.capabilities.site_support import (
    BULK_INSERTER_CHEST_RATE,
    FAST_INSERTER_CHEST_RATE,
    MINING_ENDPOINT_EGRESS_RUNWAY,
    TRANSPORT_BELT_SINGLE_LANE_RATE,
    distance_squared,
    position_tile,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.geometry.routing import (
    BeltRouteStep,
    bounded_path,
    bounded_path_with_underground,
    emit_belt_route_steps,
    maximum_route_tiles,
    underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, Position


@dataclass(frozen=True)
class CollectorLayout:
    line: tuple[Position, ...]
    toward_north: bool
    output_x_values: tuple[float, ...]
    chest_delta: int
    inserter_delta: int
    egress_delta: int
    direction: int
    source_routes: dict[int, tuple[BeltRouteStep, ...]]


def emit_mining_collection(ctx: MiningPlanContext) -> list[dict[str, Any]]:
    collector_inserter, collector_capacity = _collector_inserter(ctx)
    underground_tunnels = _existing_underground_tunnels(ctx)
    pipe_actions, fluid_route_contracts = compile_mining_fluid_network(ctx)
    append_mining_pipe_actions(ctx, pipe_actions)
    for item in sorted(ctx.workspace.source_buffers):
        rate_per_drill = (
            mining_rate_per_drill(ctx.catalog, item)
            * ctx.mining_productivity_multiplier
        )
        if ctx.local_output_buffers:
            _register_local_output_buffers(ctx, item, rate_per_drill)
            continue
        if rate_per_drill > collector_capacity + 1e-6:
            raise MissionStrategyRequired(
                f"{item} drill output {rate_per_drill:g}/min exceeds "
                f"{collector_inserter} collector capacity "
                f"{collector_capacity:g}/min"
            )
        _emit_item_collectors(
            ctx,
            item,
            rate_per_drill,
            collector_inserter,
            collector_capacity,
            underground_tunnels,
        )
    return fluid_route_contracts


def _collector_inserter(ctx: MiningPlanContext) -> tuple[str, float]:
    if "bulk-inserter" in ctx.capabilities.entities:
        return "bulk-inserter", BULK_INSERTER_CHEST_RATE
    if "fast-inserter" in ctx.capabilities.entities:
        return "fast-inserter", FAST_INSERTER_CHEST_RATE
    return "inserter", 45.0


def _existing_underground_tunnels(
    ctx: MiningPlanContext,
) -> set[tuple[int, int, int]]:
    return {
        (tile[0], tile[1], axis)
        for value in ctx.site_context.get("blockers", [])
        if str(value.get("name", "")) == "underground-belt"
        for tile in (position_tile(Position.from_dict(value.get("position"))),)
        for axis in (0, 1)
    }


def _register_local_output_buffers(
    ctx: MiningPlanContext,
    item: str,
    rate_per_drill: float,
) -> None:
    remaining_rate = ctx.build_rates[item]
    for endpoint_index, source in enumerate(
        sorted(
            ctx.workspace.source_buffers[item],
            key=lambda value: (
                value["position"].y,
                value["position"].x,
            ),
        ),
        1,
    ):
        endpoint_rate = min(remaining_rate, rate_per_drill)
        if endpoint_rate <= 0:
            break
        remaining_rate -= endpoint_rate
        chest_position = source["position"]
        endpoint_id = (
            f"fc-mission-input-{ctx.mission.spec.id}-"
            f"{ctx.stage.id}-{item}-{endpoint_index:02d}"
        )
        register_id = f"register-{item}-{endpoint_index:02d}"
        payload = {
            "endpoint_id": endpoint_id,
            "entity": ctx.chest_name,
            "item": item,
            "rate_per_minute": endpoint_rate,
            "position": chest_position.to_dict(),
            "owner_player": ctx.mission.spec.owner_player,
            "block_id": f"mining-{item}-{endpoint_index:02d}",
            "source_mode": "local_output_buffer",
            "source_entity": "electric-mining-drill",
            "source_position": source["drill_position"].to_dict(),
            "source_direction": source["direction"],
        }
        ctx.workspace.actions.append(
            PlanAction(
                register_id,
                "register_input",
                f"Register local {item} mining buffer.",
                payload,
                depends_on=(source["chest_action"], source["drill_action"]),
                idempotency_key=(f"{ctx.mission.spec.id}:{ctx.stage.id}:{register_id}"),
            )
        )
        ctx.workspace.endpoint_contracts.append(
            {
                key: value
                for key, value in payload.items()
                if key not in {"entity", "owner_player", "block_id"}
            }
        )
    if remaining_rate > 1e-6:
        raise MissionStrategyRequired(
            f"{item} local buffers are short {remaining_rate:g}/min"
        )


def _emit_item_collectors(
    ctx: MiningPlanContext,
    item: str,
    rate_per_drill: float,
    collector_inserter: str,
    collector_capacity: float,
    underground_tunnels: set[tuple[int, int, int]],
) -> None:
    sources_per_collector = max(
        1,
        math.floor(TRANSPORT_BELT_SINGLE_LANE_RATE / rate_per_drill + 1e-9),
    )
    source_groups = _group_sources(
        ctx.workspace.source_buffers[item],
        sources_per_collector,
    )
    resource = ctx.catalog.resources.get(item)
    fluid_collector = bool(resource is not None and resource.required_fluid)
    endpoint_capacity = (
        collector_capacity if fluid_collector else min(collector_capacity, 60.0)
    )
    remaining_rate = ctx.build_rates[item]
    endpoint_sequence = 0
    for group_index, sources in enumerate(source_groups, start=1):
        output_bank_count = math.ceil(
            min(remaining_rate, len(sources) * rate_per_drill) / endpoint_capacity
        )
        failures: Counter[str] = Counter()
        layout = _find_collector_layout(
            ctx,
            sources,
            output_bank_count,
            underground_tunnels,
            failures,
        )
        if layout is None:
            summary = ", ".join(
                f"{name}={count}" for name, count in sorted(failures.items())
            )
            raise MissionStrategyRequired(
                f"no compact collector corridor fits {item} group "
                f"{group_index}" + (f" ({summary})" if summary else "")
            )
        remaining_rate, endpoint_sequence = _emit_collector_layout(
            ctx,
            item,
            group_index,
            sources,
            layout,
            rate_per_drill,
            endpoint_capacity,
            remaining_rate,
            endpoint_sequence,
            collector_inserter,
            underground_tunnels,
        )
    if remaining_rate > 1e-6:
        raise MissionStrategyRequired(
            f"{item} collectors are short {remaining_rate:g}/min after grouping"
        )


def _group_sources(
    records: list[dict[str, Any]],
    group_size: int,
) -> tuple[tuple[tuple[int, dict[str, Any]], ...], ...]:
    unassigned = list(
        enumerate(
            sorted(
                records,
                key=lambda value: (
                    value["position"].y,
                    value["position"].x,
                ),
            ),
            start=1,
        )
    )
    groups: list[tuple[tuple[int, dict[str, Any]], ...]] = []
    while unassigned:
        seed = unassigned[0][1]["egress_belt_position"]
        group = tuple(
            sorted(
                unassigned,
                key=lambda value: (
                    distance_squared(
                        value[1]["egress_belt_position"],
                        seed,
                    ),
                    value[1]["position"].y,
                    value[1]["position"].x,
                    value[0],
                ),
            )[:group_size]
        )
        selected_indexes = {source_index for source_index, _ in group}
        unassigned = [value for value in unassigned if value[0] not in selected_indexes]
        groups.append(group)
    return tuple(groups)


def _find_collector_layout(
    ctx: MiningPlanContext,
    sources: tuple[tuple[int, dict[str, Any]], ...],
    output_bank_count: int,
    underground_tunnels: set[tuple[int, int, int]],
    failures: Counter[str],
) -> CollectorLayout | None:
    source_belts = [value["egress_belt_position"] for _, value in sources]
    source_center_y = sum(position.y for position in source_belts) / len(source_belts)
    source_min_y = min(position.y for position in source_belts)
    source_max_y = max(position.y for position in source_belts)
    source_min_x = min(position.x for position in source_belts)
    source_max_x = max(position.x for position in source_belts)
    preferred_north = ctx.selection_center.y <= source_center_y
    for extra_offset in range(0, 65, 4):
        distance_from_sources = 4 + extra_offset
        for toward_north in (preferred_north, not preferred_north):
            selected_layout = None
            line_y = (
                math.floor(source_min_y - distance_from_sources) + 0.5
                if toward_north
                else math.floor(source_max_y + distance_from_sources) + 0.5
            )
            chest_delta = -2 if toward_north else 2
            inserter_delta = -1 if toward_north else 1
            egress_delta = -1 if toward_north else 1
            for output_east in (True, False):
                layout = _evaluate_collector_candidate(
                    ctx,
                    sources,
                    output_bank_count,
                    underground_tunnels,
                    failures,
                    source_min_x,
                    source_max_x,
                    line_y,
                    toward_north,
                    chest_delta,
                    inserter_delta,
                    egress_delta,
                    output_east,
                )
                if layout is not None:
                    selected_layout = layout
            if selected_layout is not None:
                return selected_layout
    return None


def _evaluate_collector_candidate(
    ctx: MiningPlanContext,
    sources: tuple[tuple[int, dict[str, Any]], ...],
    output_bank_count: int,
    underground_tunnels: set[tuple[int, int, int]],
    failures: Counter[str],
    source_min_x: float,
    source_max_x: float,
    line_y: float,
    toward_north: bool,
    chest_delta: int,
    inserter_delta: int,
    egress_delta: int,
    output_east: bool,
) -> CollectorLayout | None:
    first_output_x = source_max_x + 4 if output_east else source_min_x - 4
    output_x_values = tuple(
        first_output_x + (2 * index if output_east else -2 * index)
        for index in range(output_bank_count)
    )
    line_start_x = math.floor(min(source_min_x, *output_x_values)) + 0.5
    line_end_x = math.floor(max(source_max_x, *output_x_values)) + 0.5
    candidate_line = tuple(
        Position(x + 0.5, line_y)
        for x in range(
            math.floor(line_start_x),
            math.floor(line_end_x) + 1,
        )
    )
    bank_positions = {
        position_tile(Position(output_x, line_y + offset))
        for output_x in output_x_values
        for offset in (
            inserter_delta,
            chest_delta,
            *(
                chest_delta + egress_delta * distance
                for distance in range(1, MINING_ENDPOINT_EGRESS_RUNWAY + 1)
            ),
        )
    }
    candidate_tiles = {position_tile(position) for position in candidate_line}
    unavailable = (
        ctx.blocked
        | ctx.workspace.occupied
        | ctx.workspace.belt_tiles
        | ctx.workspace.egress_tiles
    )
    if not all(ctx.in_zone(position) for position in candidate_line):
        failures["outside-zone"] += 1
        return None
    if not candidate_tiles.isdisjoint(unavailable):
        _record_corridor_failures(ctx, candidate_tiles, failures)
        return None
    if not bank_positions.isdisjoint(unavailable):
        failures["output-bank-occupied"] += 1
        return None
    routes = _route_collector_sources(
        ctx,
        sources,
        candidate_line,
        bank_positions,
        underground_tunnels,
    )
    if routes is None:
        failures["source-route-failed"] += 1
        return None
    return CollectorLayout(
        candidate_line,
        toward_north,
        output_x_values,
        chest_delta,
        inserter_delta,
        egress_delta,
        Direction.EAST if output_east else Direction.WEST,
        routes,
    )


def _record_corridor_failures(
    ctx: MiningPlanContext,
    candidate_tiles: set[tuple[int, int]],
    failures: Counter[str],
) -> None:
    failures["corridor-occupied"] += 1
    if candidate_tiles & ctx.blocked:
        failures["corridor-existing"] += 1
        existing_types = {
            blocker_type
            for tile in candidate_tiles & ctx.blocked
            for blocker_type in ctx.blocker_types_by_tile.get(tile, {"water"})
        }
        for blocker_type in existing_types:
            failures["existing-" + blocker_type] += 1
    if candidate_tiles & ctx.workspace.occupied:
        failures["corridor-planned-footprint"] += 1
    if candidate_tiles & ctx.workspace.belt_tiles:
        failures["corridor-planned-belt"] += 1
    if candidate_tiles & ctx.workspace.egress_tiles:
        failures["corridor-egress"] += 1


def _route_collector_sources(
    ctx: MiningPlanContext,
    sources: tuple[tuple[int, dict[str, Any]], ...],
    candidate_line: tuple[Position, ...],
    bank_positions: set[tuple[int, int]],
    underground_tunnels: set[tuple[int, int, int]],
) -> dict[int, tuple[BeltRouteStep, ...]] | None:
    indexed_sources = tuple(sorted(sources, key=lambda value: value[0]))
    route_orders = (
        permutations(indexed_sources)
        if len(indexed_sources) <= 4
        else (indexed_sources,)
    )
    candidate_tiles = {position_tile(position) for position in candidate_line}
    for route_order in route_orders:
        routed_tiles = set(ctx.workspace.belt_tiles) | candidate_tiles
        network_targets = {
            position_tile(position): position for position in candidate_line
        }
        routes: dict[int, tuple[BeltRouteStep, ...]] = {}
        candidate_tunnels = set(underground_tunnels)
        for source_index, source in route_order:
            route_steps = _route_collector_source(
                ctx,
                source,
                network_targets,
                routed_tiles,
                bank_positions,
                candidate_tunnels,
            )
            if not route_steps:
                routes = {}
                break
            routes[source_index] = route_steps
            routed_tiles.update(
                position_tile(step.position) for step in route_steps[:-1]
            )
            candidate_tunnels.update(underground_tunnel_occupancy(route_steps))
            network_targets.update(
                {
                    position_tile(step.position): step.position
                    for step in route_steps[:-1]
                    if step.entity == "transport-belt"
                }
            )
        if len(routes) == len(sources):
            return routes
    return None


def _route_collector_source(
    ctx: MiningPlanContext,
    source: dict[str, Any],
    network_targets: dict[tuple[int, int], Position],
    routed_tiles: set[tuple[int, int]],
    bank_positions: set[tuple[int, int]],
    candidate_tunnels: set[tuple[int, int, int]],
) -> tuple[BeltRouteStep, ...]:
    start = source["egress_belt_position"]
    start_tile = position_tile(start)
    for goal in sorted(
        network_targets.values(),
        key=lambda position: (
            distance_squared(start, position),
            position.y,
            position.x,
        ),
    ):
        goal_tile = position_tile(goal)
        route_blocked = (
            ctx.blocked
            | ctx.workspace.occupied
            | routed_tiles
            | ctx.workspace.egress_tiles
            | bank_positions
        ) - {
            start_tile,
            goal_tile,
            *source.get("route_clearance_tiles", ()),
        }
        candidate = bounded_path(
            start,
            goal,
            route_blocked,
            maximum_route_tiles(start, goal),
        )
        if candidate:
            return tuple(BeltRouteStep(point) for point in candidate)
        underground_entity = ctx.catalog.entities.get("underground-belt")
        if (
            underground_entity is not None
            and underground_entity.available
            and "underground-belt" in ctx.capabilities.entities
        ):
            underground_route = bounded_path_with_underground(
                start,
                goal,
                route_blocked,
                maximum_route_tiles(start, goal),
                tunnel_occupancy=candidate_tunnels,
            )
            if underground_route is not None:
                return underground_route.steps
    return ()


def _emit_collector_layout(
    ctx: MiningPlanContext,
    item: str,
    group_index: int,
    sources: tuple[tuple[int, dict[str, Any]], ...],
    layout: CollectorLayout,
    rate_per_drill: float,
    endpoint_capacity: float,
    remaining_rate: float,
    endpoint_sequence: int,
    collector_inserter: str,
    underground_tunnels: set[tuple[int, int, int]],
) -> tuple[float, int]:
    _reserve_collector_outputs(ctx, layout)
    collector_actions = _emit_collector_line(ctx, item, group_index, layout)
    source_lookup = dict(sources)
    for source_index, route_steps in layout.source_routes.items():
        _emit_source_route(
            ctx,
            item,
            source_index,
            source_lookup[source_index],
            route_steps,
            collector_actions,
            underground_tunnels,
        )
    available_group_rate = min(
        remaining_rate,
        len(sources) * rate_per_drill,
    )
    for output_x in layout.output_x_values:
        endpoint_rate = min(
            remaining_rate,
            available_group_rate,
            endpoint_capacity,
        )
        if endpoint_rate <= 0:
            break
        remaining_rate -= endpoint_rate
        available_group_rate -= endpoint_rate
        endpoint_sequence += 1
        _emit_managed_mining_buffer(
            ctx,
            item,
            endpoint_sequence,
            output_x,
            layout,
            endpoint_rate,
            collector_actions,
            collector_inserter,
        )
    return remaining_rate, endpoint_sequence


def _reserve_collector_outputs(
    ctx: MiningPlanContext,
    layout: CollectorLayout,
) -> None:
    line_y = layout.line[0].y
    ctx.workspace.occupied.update(
        position_tile(Position(output_x, line_y + offset))
        for output_x in layout.output_x_values
        for offset in (layout.inserter_delta, layout.chest_delta)
    )
    ctx.workspace.egress_tiles.update(
        position_tile(
            Position(
                output_x,
                line_y + layout.chest_delta + layout.egress_delta * distance,
            )
        )
        for output_x in layout.output_x_values
        for distance in range(1, MINING_ENDPOINT_EGRESS_RUNWAY + 1)
    )


def _emit_collector_line(
    ctx: MiningPlanContext,
    item: str,
    group_index: int,
    layout: CollectorLayout,
) -> dict[tuple[int, int], str]:
    actions: dict[tuple[int, int], str] = {}
    block_id = f"mining-{item}-collector-{group_index:02d}"
    for position in layout.line:
        action_id = ctx.workspace.add_build(
            "transport-belt",
            position,
            layout.direction,
            f"collector:{item}",
            block_id,
        )
        tile = position_tile(position)
        actions[tile] = action_id
        ctx.workspace.belt_tiles.add(tile)
        ctx.workspace.belt_items[tile] = item
    return actions


def _emit_source_route(
    ctx: MiningPlanContext,
    item: str,
    source_index: int,
    source: dict[str, Any],
    route_steps: tuple[BeltRouteStep, ...],
    collector_actions: dict[tuple[int, int], str],
    underground_tunnels: set[tuple[int, int, int]],
) -> None:
    block_id = f"mining-{item}-source-{source_index:02d}"
    if source.get("direct_output"):
        source_action = source["drill_action"]
    else:
        inserter_position = source["egress_inserter_position"]
        source_direction = {
            Direction.NORTH: Direction.SOUTH,
            Direction.EAST: Direction.WEST,
            Direction.SOUTH: Direction.NORTH,
            Direction.WEST: Direction.EAST,
        }[source["direction"]]
        source_action = ctx.workspace.add_build(
            "inserter",
            inserter_position,
            source_direction,
            f"collect-source:{item}",
            block_id,
            (source["chest_action"], source["drill_action"]),
        )
        ctx.workspace.occupied.add(position_tile(inserter_position))
        ctx.workspace.collection_power_targets.append(inserter_position)
    route_action_ids = emit_belt_route_steps(
        route_steps,
        _make_route_step_emitter(
            ctx,
            collector_actions,
            item,
            block_id,
        ),
        initial_dependency=("" if source.get("direct_output") else source_action),
    )
    if source.get("direct_output") and route_action_ids:
        for action_index, planned in enumerate(ctx.workspace.actions):
            if planned.id == source_action:
                ctx.workspace.actions[action_index] = replace(
                    planned,
                    depends_on=(route_action_ids[0],),
                )
                break
    underground_tunnels.update(underground_tunnel_occupancy(route_steps))


def _make_route_step_emitter(
    ctx: MiningPlanContext,
    collector_actions: dict[tuple[int, int], str],
    item: str,
    block_id: str,
) -> Callable[[BeltRouteStep, int, tuple[str, ...]], str]:
    def emit_route_step(
        step: BeltRouteStep,
        belt_direction: int,
        dependencies: tuple[str, ...],
    ) -> str:
        tile = position_tile(step.position)
        existing_action = collector_actions.get(tile)
        if existing_action is not None:
            return existing_action
        belt_action = ctx.workspace.add_build(
            step.entity,
            Position(
                math.floor(step.position.x) + 0.5,
                math.floor(step.position.y) + 0.5,
            ),
            belt_direction,
            f"route:{item}",
            block_id,
            dependencies,
            belt_to_ground_type=step.belt_to_ground_type,
        )
        ctx.workspace.belt_tiles.add(tile)
        ctx.workspace.belt_items[tile] = item
        collector_actions[tile] = belt_action
        return belt_action

    return emit_route_step


def _emit_managed_mining_buffer(
    ctx: MiningPlanContext,
    item: str,
    endpoint_index: int,
    output_x: float,
    layout: CollectorLayout,
    endpoint_rate: float,
    collector_actions: dict[tuple[int, int], str],
    collector_inserter: str,
) -> None:
    belt_position = Position(output_x, layout.line[0].y)
    inserter_position = belt_position.offset(0, layout.inserter_delta)
    chest_position = belt_position.offset(0, layout.chest_delta)
    egress_inserter_position = chest_position.offset(0, layout.egress_delta)
    egress_belt_position = chest_position.offset(0, layout.egress_delta * 2)
    block_id = f"mining-{item}-buffer-{endpoint_index:02d}"
    chest_action = ctx.workspace.add_build(
        ctx.chest_name,
        chest_position,
        Direction.NORTH,
        f"managed-buffer:{item}",
        block_id,
    )
    ctx.workspace.occupied.add(position_tile(chest_position))
    collector_action = ctx.workspace.add_build(
        collector_inserter,
        inserter_position,
        Direction.SOUTH if layout.toward_north else Direction.NORTH,
        f"managed-collect:{item}",
        block_id,
        (
            chest_action,
            collector_actions[position_tile(belt_position)],
        ),
    )
    ctx.workspace.occupied.add(position_tile(inserter_position))
    ctx.workspace.collection_power_targets.append(inserter_position)
    ctx.workspace.egress_tiles.update(
        position_tile(chest_position.offset(0, layout.egress_delta * distance))
        for distance in range(1, MINING_ENDPOINT_EGRESS_RUNWAY + 1)
    )
    endpoint_id = (
        f"fc-mission-input-{ctx.mission.spec.id}-"
        f"{ctx.stage.id}-{item}-{endpoint_index:02d}"
    )
    register_id = f"register-{item}-{endpoint_index:02d}"
    egress_direction = Direction.NORTH if layout.toward_north else Direction.SOUTH
    payload = {
        "endpoint_id": endpoint_id,
        "entity": ctx.chest_name,
        "item": item,
        "rate_per_minute": endpoint_rate,
        "position": chest_position.to_dict(),
        "owner_player": ctx.mission.spec.owner_player,
        "block_id": block_id,
        "egress_direction": egress_direction,
        "egress_inserter_position": egress_inserter_position.to_dict(),
        "egress_belt_position": egress_belt_position.to_dict(),
    }
    ctx.workspace.actions.append(
        PlanAction(
            register_id,
            "register_input",
            f"Register managed {item} mining buffer.",
            payload,
            depends_on=(collector_action,),
            idempotency_key=(f"{ctx.mission.spec.id}:{ctx.stage.id}:{register_id}"),
        )
    )
    ctx.workspace.endpoint_contracts.append(
        {
            key: value
            for key, value in payload.items()
            if key not in {"entity", "owner_player", "block_id"}
        }
    )
