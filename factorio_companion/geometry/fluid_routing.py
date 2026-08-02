from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.models import Position
from factorio_companion.planning.catalog import EntitySpec, MachineSpec

from .routing import belt_direction_offset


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
    from .fluid_route_compiler import compile_fluid_pipe_routes_impl

    return compile_fluid_pipe_routes_impl(
        routes,
        blocked_tiles=blocked_tiles,
        underground_crossing_tiles=underground_crossing_tiles,
        max_underground_distance=max_underground_distance,
        owner_player=owner_player,
        idempotency_prefix=idempotency_prefix,
        action_id_prefix=action_id_prefix,
        fluid_priority=fluid_priority,
        compact_straight_runs=compact_straight_runs,
        grow_from_existing_network=grow_from_existing_network,
    )


__all__ = [
    "FluidRouteRequest",
    "compile_fluid_pipe_routes",
    "fluid_connection_points",
    "fluid_connection_positions",
]
