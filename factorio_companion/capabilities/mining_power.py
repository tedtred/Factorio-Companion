from __future__ import annotations

import math

from factorio_companion.capabilities.mining_context import MiningPlanContext
from factorio_companion.capabilities.site_support import (
    distance_squared,
    position_tile,
    site_water_tiles,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.geometry.routing import bounded_wire_path
from factorio_companion.models import Direction, Position


def emit_mining_power(ctx: MiningPlanContext) -> Position:
    pole_spec = ctx.catalog.entities.get(ctx.pole_name)
    wire_distance = max(4.0, pole_spec.max_wire_distance - 0.5) if pole_spec else 6.0
    anchor_record = min(
        ctx.live_pole_records,
        key=lambda value: min(
            distance_squared(
                Position.from_dict(value.get("position")),
                drill,
            )
            for drill in ctx.workspace.drill_positions
        ),
    )
    power_anchor = Position.from_dict(anchor_record.get("position"))
    anchor_network_id = int(anchor_record.get("electric_network_id", 0) or 0)
    powered_poles = tuple(
        Position.from_dict(value.get("position"))
        for value in ctx.live_pole_records
        if (
            ctx.producer_network_ids
            or anchor_network_id == 0
            or int(value.get("electric_network_id", 0) or 0) == anchor_network_id
        )
    )
    pole_supply_distance = (
        pole_spec.supply_area_distance
        if pole_spec and pole_spec.supply_area_distance > 0
        else 2.5
    )
    pole_targets = _select_pole_targets(
        ctx,
        powered_poles,
        max(1.0, pole_supply_distance + 1.0),
        max(1.0, pole_supply_distance),
    )
    _connect_pole_targets(
        ctx,
        power_anchor,
        powered_poles,
        pole_targets,
        wire_distance,
    )
    return power_anchor


def _select_pole_targets(
    ctx: MiningPlanContext,
    powered_poles: tuple[Position, ...],
    drill_supply_radius: float,
    collection_supply_radius: float,
) -> tuple[Position, ...]:
    pole_targets: list[Position] = []
    power_targets = (
        *(
            (position, drill_supply_radius)
            for position in ctx.workspace.drill_positions
        ),
        *(
            (position, collection_supply_radius)
            for position in ctx.workspace.collection_power_targets
        ),
    )
    for target_position, target_radius in power_targets:
        if any(
            _pole_covers_target(pole, target_position, target_radius)
            for pole in (*powered_poles, *pole_targets)
        ):
            continue
        pole_target = _pole_position_for_target(
            ctx,
            target_position,
            target_radius,
        )
        if pole_target is None:
            raise MissionStrategyRequired(
                "no collision-free pole position covers mining target at "
                f"{target_position.x:g},{target_position.y:g}"
            )
        pole_targets.append(pole_target)
        ctx.workspace.occupied.add(position_tile(pole_target))
    return tuple(pole_targets)


def _pole_covers_target(
    pole: Position,
    target: Position,
    radius: float,
) -> bool:
    return abs(pole.x - target.x) <= radius and abs(pole.y - target.y) <= radius


def _pole_position_for_target(
    ctx: MiningPlanContext,
    target: Position,
    radius: float,
) -> Position | None:
    maximum_offset = math.floor(radius)
    offsets = sorted(
        (
            (offset_x, offset_y)
            for offset_x in range(-maximum_offset, maximum_offset + 1)
            for offset_y in range(-maximum_offset, maximum_offset + 1)
            if max(abs(offset_x), abs(offset_y)) >= 2
        ),
        key=lambda offset: (
            offset[0] * offset[0] + offset[1] * offset[1],
            abs(offset[0]) + abs(offset[1]),
            offset[1],
            offset[0],
        ),
    )
    for offset_x, offset_y in offsets:
        candidate = target.offset(offset_x, offset_y)
        tile = position_tile(candidate)
        if (
            tile not in ctx.workspace.occupied
            and tile not in ctx.blocked
            and tile not in ctx.workspace.belt_tiles
            and tile not in ctx.workspace.egress_tiles
        ):
            return candidate
    return None


def _connect_pole_targets(
    ctx: MiningPlanContext,
    power_anchor: Position,
    powered_poles: tuple[Position, ...],
    pole_targets: tuple[Position, ...],
    wire_distance: float,
) -> None:
    existing_poles = {position_tile(position) for position in powered_poles}
    other_existing_poles = {
        position_tile(Position.from_dict(value.get("position")))
        for value in ctx.pole_records
        if position_tile(Position.from_dict(value.get("position")))
        not in existing_poles
    }
    planned_poles: dict[tuple[int, int], str] = {}
    network_points = list(powered_poles) or [power_anchor]
    network_tiles = {position_tile(position) for position in network_points}
    pole_bounds = (
        math.ceil(float(ctx.zone["left_top_x"])),
        math.ceil(float(ctx.zone["left_top_y"])),
        math.floor(float(ctx.zone["right_bottom_x"])),
        math.floor(float(ctx.zone["right_bottom_y"])),
    )
    for target_index, target in enumerate(
        sorted(pole_targets, key=lambda value: (value.y, value.x)),
        start=1,
    ):
        _connect_pole_target(
            ctx,
            target_index,
            target,
            wire_distance,
            pole_bounds,
            existing_poles,
            other_existing_poles,
            planned_poles,
            network_points,
            network_tiles,
        )


def _connect_pole_target(
    ctx: MiningPlanContext,
    target_index: int,
    target: Position,
    wire_distance: float,
    pole_bounds: tuple[int, int, int, int],
    existing_poles: set[tuple[int, int]],
    other_existing_poles: set[tuple[int, int]],
    planned_poles: dict[tuple[int, int], str],
    network_points: list[Position],
    network_tiles: set[tuple[int, int]],
) -> None:
    power_block_id = f"mining-power-{target_index:03d}"
    connection = min(
        network_points,
        key=lambda value: (
            distance_squared(value, target),
            value.y,
            value.x,
        ),
    )
    previous_action = planned_poles.get(position_tile(connection), "")
    start_tile = position_tile(connection)
    target_tile = position_tile(target)
    pole_blocked = (
        ctx.blocked
        | site_water_tiles(ctx.site_context)
        | ctx.workspace.occupied
        | ctx.workspace.belt_tiles
        | ctx.workspace.egress_tiles
        | other_existing_poles
    )
    pole_blocked.difference_update(existing_poles)
    pole_blocked.difference_update(planned_poles)
    pole_blocked.discard(start_tile)
    pole_blocked.discard(target_tile)
    path = bounded_wire_path(
        connection,
        target,
        pole_blocked,
        wire_distance,
        pole_bounds,
    )
    if not path:
        raise MissionStrategyRequired(
            "no connected pole route reaches mining target at "
            f"{target.x:g},{target.y:g}"
        )
    for point in path[1:]:
        snapped = Position(
            math.floor(point.x) + 0.5,
            math.floor(point.y) + 0.5,
        )
        tile = position_tile(snapped)
        if tile in existing_poles:
            previous_action = ""
            if tile not in network_tiles:
                network_points.append(snapped)
                network_tiles.add(tile)
            continue
        action_id = planned_poles.get(tile)
        if action_id is None:
            dependencies = (previous_action,) if previous_action else ()
            action_id = ctx.workspace.add_build(
                ctx.pole_name,
                snapped,
                Direction.NORTH,
                "mining-power",
                power_block_id,
                dependencies,
            )
            planned_poles[tile] = action_id
            ctx.workspace.occupied.add(tile)
        previous_action = action_id
        if tile not in network_tiles:
            network_points.append(snapped)
            network_tiles.add(tile)
