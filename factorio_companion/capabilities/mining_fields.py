from __future__ import annotations

import math
from dataclasses import dataclass

from factorio_companion.capabilities.mining_context import MiningPlanContext
from factorio_companion.capabilities.mining_policy import mining_rate_per_drill
from factorio_companion.capabilities.site_support import (
    distance_squared,
    fanout_clearance,
    position_tile,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.models import Direction, Position


@dataclass(frozen=True)
class SelectedDrill:
    drill: Position
    chest: Position
    direction: int
    fluid_port: tuple[Position, int, tuple[Position, ...]] | None
    route_clearance: Position


def emit_mining_fields(ctx: MiningPlanContext) -> None:
    for item, target_rate in sorted(ctx.build_rates.items()):
        if target_rate <= 0:
            continue
        rate_per_drill = (
            mining_rate_per_drill(ctx.catalog, item)
            * ctx.mining_productivity_multiplier
        )
        count = math.ceil(target_rate / rate_per_drill)
        selected = _select_item_drills(ctx, item, count)
        _emit_selected_drills(ctx, item, selected)


def _select_item_drills(
    ctx: MiningPlanContext,
    item: str,
    count: int,
) -> tuple[SelectedDrill, ...]:
    resource = ctx.catalog.resources.get(item)
    requires_fluid = bool(resource and resource.required_fluid)
    samples = [
        Position.from_dict(value.get("position"))
        for value in ctx.samples_by_name.get(item, [])
    ]
    candidate_centers = {
        (
            math.floor(sample.x) + offset_x,
            math.floor(sample.y) + offset_y,
        )
        for sample in samples
        for offset_x in (range(-2, 3) if requires_fluid else (0,))
        for offset_y in (range(-2, 3) if requires_fluid else (0,))
    }
    incompatible_tiles = {
        tile
        for name, tiles in ctx.resource_tiles_by_name.items()
        if name != item
        for tile in tiles
    }
    minimum_spacing = 5 if requires_fluid else (8 if len(samples) >= count * 3 else 4)
    selected = _select_with_spacing_attempts(
        ctx,
        item,
        count,
        candidate_centers,
        incompatible_tiles,
        requires_fluid,
        tuple(dict.fromkeys((minimum_spacing, 4))),
    )
    if len(selected) < count:
        raise MissionStrategyRequired(
            f"could not place {count} non-overlapping {item} drills "
            "inside the surveyed resource patch"
        )
    return selected


def _select_with_spacing_attempts(
    ctx: MiningPlanContext,
    item: str,
    count: int,
    candidate_centers: set[tuple[int, int]],
    incompatible_tiles: set[tuple[int, int]],
    requires_fluid: bool,
    spacing_attempts: tuple[int, ...],
) -> tuple[SelectedDrill, ...]:
    selected: list[SelectedDrill] = []
    base_occupied = set(ctx.workspace.occupied)
    base_egress_tiles = set(ctx.workspace.egress_tiles)
    for drill_spacing in spacing_attempts:
        selected = []
        ctx.workspace.occupied.clear()
        ctx.workspace.occupied.update(base_occupied)
        ctx.workspace.egress_tiles.clear()
        ctx.workspace.egress_tiles.update(base_egress_tiles)
        for x, y in sorted(
            candidate_centers,
            key=lambda value: (
                min(
                    (
                        (value[0] + 0.5 - origin.x) ** 2
                        + (value[1] + 0.5 - origin.y) ** 2
                        for origin in ctx.selection_origins
                    ),
                    default=0.0,
                ),
                value[1],
                value[0],
            ),
        ):
            center = Position(x + 0.5, y + 0.5)
            if _too_close(center, selected, drill_spacing):
                continue
            drill_tiles = _square_tiles(center, 1)
            resource_search_tiles = _square_tiles(center, 2)
            if (
                drill_tiles
                & (
                    ctx.drill_clearance
                    | ctx.workspace.occupied
                    | ctx.workspace.egress_tiles
                )
                or not (
                    resource_search_tiles & ctx.resource_tiles_by_name.get(item, set())
                )
                or resource_search_tiles & incompatible_tiles
            ):
                continue
            output = _select_drill_output(
                ctx,
                item,
                center,
                drill_tiles,
                requires_fluid,
            )
            if output is None:
                continue
            selected.append(output)
            ctx.workspace.reserve_footprint(center, 1)
            ctx.workspace.occupied.add(position_tile(output.chest))
            ctx.workspace.egress_tiles.update(
                _candidate_egress_tiles(
                    ctx,
                    output.chest,
                    output.direction,
                    requires_fluid,
                    output.route_clearance,
                )
            )
            if output.fluid_port is not None:
                ctx.workspace.occupied.add(position_tile(output.fluid_port[0]))
                ctx.workspace.occupied.update(
                    position_tile(position) for position in output.fluid_port[2]
                )
            if len(selected) >= count:
                break
        if len(selected) >= count:
            break
    return tuple(selected)


def _too_close(
    center: Position,
    selected: list[SelectedDrill],
    spacing: int,
) -> bool:
    return any(
        max(
            abs(center.x - prior.drill.x),
            abs(center.y - prior.drill.y),
        )
        < spacing
        for prior in selected
    )


def _square_tiles(position: Position, radius: int) -> set[tuple[int, int]]:
    center_x, center_y = position_tile(position)
    return {
        (x, y)
        for x in range(center_x - radius, center_x + radius + 1)
        for y in range(center_y - radius, center_y + radius + 1)
    }


def _select_drill_output(
    ctx: MiningPlanContext,
    item: str,
    center: Position,
    drill_tiles: set[tuple[int, int]],
    requires_fluid: bool,
) -> SelectedDrill | None:
    resource = ctx.catalog.resources.get(item)
    drill_spec = ctx.catalog.entities.get("electric-mining-drill")
    nearest_origin = min(
        ctx.selection_origins,
        key=lambda origin: (
            distance_squared(center, origin),
            origin.y,
            origin.x,
        ),
        default=ctx.selection_center,
    )
    preferred_direction = _preferred_output_direction(center, nearest_origin)
    for direction in _direction_order(preferred_direction):
        direction_offset = _direction_offset(direction)
        chest = center.offset(direction_offset[0] * 2, direction_offset[1] * 2)
        chest_tile = position_tile(chest)
        base_egress = _base_egress_tiles(
            ctx,
            chest,
            direction_offset,
            requires_fluid,
        )
        for escape_offset in _escape_offsets(direction_offset, requires_fluid):
            escape_position = chest.offset(*escape_offset)
            candidate_egress = {
                *base_egress,
                position_tile(escape_position),
            }
            unavailable = (
                ctx.blocked
                | ctx.workspace.occupied
                | drill_tiles
                | ctx.workspace.egress_tiles
            )
            if chest_tile in unavailable or not candidate_egress.isdisjoint(
                unavailable
            ):
                continue
            fluid_port = (
                _select_fluid_port(
                    ctx,
                    resource.required_fluid,
                    drill_spec,
                    center,
                    direction,
                    unavailable | candidate_egress | {chest_tile},
                )
                if requires_fluid and resource is not None and drill_spec is not None
                else None
            )
            if requires_fluid and fluid_port is None:
                continue
            return SelectedDrill(
                center,
                chest,
                direction,
                fluid_port,
                escape_position,
            )
    return None


def _preferred_output_direction(center: Position, origin: Position) -> int:
    delta_x = origin.x - center.x
    delta_y = origin.y - center.y
    if abs(delta_y) >= abs(delta_x):
        return Direction.NORTH if delta_y <= 0 else Direction.SOUTH
    return Direction.WEST if delta_x <= 0 else Direction.EAST


def _direction_order(preferred: int) -> tuple[int, ...]:
    return {
        Direction.NORTH: (
            Direction.NORTH,
            Direction.WEST,
            Direction.EAST,
            Direction.SOUTH,
        ),
        Direction.SOUTH: (
            Direction.SOUTH,
            Direction.EAST,
            Direction.WEST,
            Direction.NORTH,
        ),
        Direction.WEST: (
            Direction.WEST,
            Direction.NORTH,
            Direction.SOUTH,
            Direction.EAST,
        ),
        Direction.EAST: (
            Direction.EAST,
            Direction.SOUTH,
            Direction.NORTH,
            Direction.WEST,
        ),
    }[preferred]


def _direction_offset(direction: int) -> tuple[int, int]:
    return {
        Direction.EAST: (1, 0),
        Direction.WEST: (-1, 0),
        Direction.SOUTH: (0, 1),
        Direction.NORTH: (0, -1),
    }[direction]


def _base_egress_tiles(
    ctx: MiningPlanContext,
    chest: Position,
    direction_offset: tuple[int, int],
    requires_fluid: bool,
) -> set[tuple[int, int]]:
    distances = (
        range(1, 7)
        if ctx.local_output_buffers
        else (range(1, 3) if requires_fluid else ())
    )
    return {
        position_tile(
            chest.offset(
                direction_offset[0] * distance,
                direction_offset[1] * distance,
            )
        )
        for distance in distances
    }


def _escape_offsets(
    direction_offset: tuple[int, int],
    requires_fluid: bool,
) -> tuple[tuple[int, int], ...]:
    if not requires_fluid:
        return ((0, 0),)
    lateral_offset = (-direction_offset[1], direction_offset[0])
    return (
        (direction_offset[0] * 3, direction_offset[1] * 3),
        (
            direction_offset[0] * 2 + lateral_offset[0],
            direction_offset[1] * 2 + lateral_offset[1],
        ),
        (
            direction_offset[0] * 2 - lateral_offset[0],
            direction_offset[1] * 2 - lateral_offset[1],
        ),
    )


def _candidate_egress_tiles(
    ctx: MiningPlanContext,
    chest: Position,
    direction: int,
    requires_fluid: bool,
    escape_position: Position,
) -> set[tuple[int, int]]:
    return {
        *_base_egress_tiles(
            ctx,
            chest,
            _direction_offset(direction),
            requires_fluid,
        ),
        position_tile(escape_position),
    }


def _select_fluid_port(
    ctx: MiningPlanContext,
    required_fluid: str,
    drill_spec,
    center: Position,
    direction: int,
    unavailable: set[tuple[int, int]],
) -> tuple[Position, int, tuple[Position, ...]] | None:
    from factorio_companion.geometry.fluid_routing import fluid_connection_points

    fluid_source_positions = tuple(
        endpoint.connection_position or endpoint.position
        for endpoint in ctx.used_fluid_endpoints
        if endpoint.fluid == required_fluid
    )
    ports = []
    for port_position, port_direction in fluid_connection_points(
        drill_spec,
        center,
        direction=direction,
    ):
        clearance = fanout_clearance(
            port_position,
            port_direction,
            0,
            forward_distance=1,
        )
        ports.append((port_position, port_direction, clearance))
    ports.sort(
        key=lambda value: (
            min(
                (
                    distance_squared(source, value[0])
                    for source in fluid_source_positions
                ),
                default=0.0,
            ),
            int(value[1]),
            value[0].y,
            value[0].x,
        )
    )
    return next(
        (
            value
            for value in ports
            if {
                position_tile(value[0]),
                *(position_tile(position) for position in value[2]),
            }.isdisjoint(unavailable)
        ),
        None,
    )


def _emit_selected_drills(
    ctx: MiningPlanContext,
    item: str,
    selected: tuple[SelectedDrill, ...],
) -> None:
    resource = ctx.catalog.resources.get(item)
    requires_fluid = bool(resource and resource.required_fluid)
    for index, choice in enumerate(selected, start=1):
        block_id = f"mining-{item}-{index:02d}"
        direction_offset = _direction_offset(choice.direction)
        direct_output = not requires_fluid
        if direct_output:
            chest_action = (
                ctx.workspace.add_build(
                    ctx.chest_name,
                    choice.chest,
                    Direction.NORTH,
                    f"local-buffer:{item}",
                    block_id,
                )
                if ctx.local_output_buffers
                else ""
            )
            drill_action = ctx.workspace.add_build(
                "electric-mining-drill",
                choice.drill,
                choice.direction,
                f"mine:{item}",
                block_id,
                (chest_action,) if chest_action else (),
            )
            egress_inserter_position = None
            egress_belt_position = choice.chest
            route_clearance_tiles = (position_tile(choice.chest),)
        else:
            egress_inserter_position = choice.chest.offset(*direction_offset)
            egress_belt_position = choice.chest.offset(
                direction_offset[0] * 2,
                direction_offset[1] * 2,
            )
            chest_action = ctx.workspace.add_build(
                ctx.chest_name,
                choice.chest,
                Direction.NORTH,
                f"buffer:{item}",
                block_id,
            )
            drill_action = ctx.workspace.add_build(
                "electric-mining-drill",
                choice.drill,
                choice.direction,
                f"mine:{item}",
                block_id,
                (chest_action,),
            )
            route_clearance_tiles = (position_tile(choice.route_clearance),)
        ctx.workspace.source_buffers.setdefault(item, []).append(
            {
                "drill_position": choice.drill,
                "position": choice.chest,
                "chest_action": chest_action,
                "drill_action": drill_action,
                "direct_output": direct_output,
                "direction": choice.direction,
                "fluid_port": choice.fluid_port,
                "route_clearance_tiles": route_clearance_tiles,
                "egress_inserter_position": egress_inserter_position,
                "egress_belt_position": egress_belt_position,
            }
        )
        ctx.workspace.drill_positions.append(choice.drill)
