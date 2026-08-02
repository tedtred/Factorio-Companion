from __future__ import annotations

from dataclasses import dataclass

from factorio_companion.capabilities.site_support import position_tile
from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
)
from factorio_companion.models import Direction, Position


@dataclass(frozen=True)
class IsolatedFluidRoutes:
    actions: tuple[PlanAction, ...]
    route_action_ids: dict[str, tuple[str, ...]]


def compile_isolated_fluid_routes(
    requests: tuple[FluidRouteRequest, ...],
    priorities: tuple[tuple[str, ...], ...],
    blocked_tiles: set[tuple[int, int]],
    underground_crossing_tiles: set[tuple[int, int]],
    owner_player: int,
    idempotency_prefix: str,
    action_prefix: str,
) -> IsolatedFluidRoutes:
    errors: list[str] = []
    for priority in priorities:
        result, failure = _compile_priority(
            requests,
            priority,
            blocked_tiles,
            underground_crossing_tiles,
            owner_player,
            idempotency_prefix,
            action_prefix,
        )
        if result is not None:
            return result
        errors.append(f"{','.join(priority)}: {failure}")
    raise ValueError(" | ".join(errors[:12]))


def _compile_priority(
    requests: tuple[FluidRouteRequest, ...],
    priority: tuple[str, ...],
    blocked_tiles: set[tuple[int, int]],
    underground_crossing_tiles: set[tuple[int, int]],
    owner_player: int,
    idempotency_prefix: str,
    action_prefix: str,
) -> tuple[IsolatedFluidRoutes | None, str]:
    candidate_actions: list[PlanAction] = []
    candidate_route_ids: dict[str, tuple[str, ...]] = {}
    pipe_fluid_by_tile: dict[tuple[int, int], str] = {}
    pipe_action_by_tile: dict[tuple[int, int], PlanAction] = {}
    for fluid in priority:
        result, failure = _compile_fluid_network(
            tuple(request for request in requests if request.fluid == fluid),
            fluid,
            blocked_tiles,
            underground_crossing_tiles,
            pipe_fluid_by_tile,
            pipe_action_by_tile,
            owner_player,
            idempotency_prefix,
            action_prefix,
        )
        if result is None:
            return None, failure
        network_actions, network_route_ids = result
        candidate_actions.extend(network_actions)
        candidate_route_ids.update(network_route_ids)
        network_action_by_tile = _actions_by_tile(network_actions)
        pipe_fluid_by_tile.update((tile, fluid) for tile in network_action_by_tile)
        pipe_action_by_tile.update(network_action_by_tile)
    return (
        IsolatedFluidRoutes(
            tuple(candidate_actions),
            candidate_route_ids,
        ),
        "",
    )


def _compile_fluid_network(
    requests: tuple[FluidRouteRequest, ...],
    fluid: str,
    blocked_tiles: set[tuple[int, int]],
    underground_crossing_tiles: set[tuple[int, int]],
    pipe_fluid_by_tile: dict[tuple[int, int], str],
    pipe_action_by_tile: dict[tuple[int, int], PlanAction],
    owner_player: int,
    idempotency_prefix: str,
    action_prefix: str,
) -> tuple[
    tuple[tuple[PlanAction, ...], dict[str, tuple[str, ...]]] | None,
    str,
]:
    retry_blocked: set[tuple[int, int]] = set()
    conflict: tuple[tuple[int, int], tuple[int, int], str] | None = None
    network_actions: tuple[PlanAction, ...] = ()
    network_route_ids: dict[str, tuple[str, ...]] = {}
    for _ in range(6):
        try:
            network_actions, network_route_ids = compile_fluid_pipe_routes(
                requests,
                blocked_tiles=(blocked_tiles | set(pipe_fluid_by_tile) | retry_blocked),
                underground_crossing_tiles=(
                    underground_crossing_tiles
                    | {
                        tile
                        for tile, action in pipe_action_by_tile.items()
                        if str(action.payload.get("entity", "")) == "pipe"
                    }
                ),
                owner_player=owner_player,
                idempotency_prefix=idempotency_prefix,
                action_id_prefix=(f"{action_prefix}-{fluid.replace('-', '_')}-pipe"),
                fluid_priority=(fluid,),
                compact_straight_runs=True,
            )
        except ValueError as exc:
            return None, f"{fluid}: {exc}"
        network_action_by_tile = _actions_by_tile(network_actions)
        conflict = _first_network_conflict(
            network_action_by_tile,
            pipe_fluid_by_tile,
            pipe_action_by_tile,
        )
        if conflict is None:
            break
        conflict_tile, _, _ = conflict
        if conflict_tile in retry_blocked:
            break
        retry_blocked.add(conflict_tile)
    if conflict is not None:
        tile, other_tile, other_fluid = conflict
        return (
            None,
            f"{fluid}: pipe tile {tile} touches {other_fluid} pipe tile {other_tile}",
        )
    return (network_actions, network_route_ids), ""


def _actions_by_tile(
    actions: tuple[PlanAction, ...],
) -> dict[tuple[int, int], PlanAction]:
    return {
        position_tile(Position.from_dict(action.payload["position"])): action
        for action in actions
    }


def _first_network_conflict(
    network_actions: dict[tuple[int, int], PlanAction],
    pipe_fluids: dict[tuple[int, int], str],
    existing_actions: dict[tuple[int, int], PlanAction],
) -> tuple[tuple[int, int], tuple[int, int], str] | None:
    return next(
        (
            (tile, other_tile, other_fluid)
            for tile, action in sorted(network_actions.items())
            for other_tile, other_fluid in sorted(pipe_fluids.items())
            if _tiles_conflict(
                tile,
                action,
                other_tile,
                existing_actions[other_tile],
            )
        ),
        None,
    )


def _tiles_conflict(
    tile: tuple[int, int],
    action: PlanAction,
    other_tile: tuple[int, int],
    other_action: PlanAction,
) -> bool:
    distance = abs(tile[0] - other_tile[0]) + abs(tile[1] - other_tile[1])
    return distance <= 1 and not (
        distance == 1
        and (
            _closed_underground_side(action, tile, other_tile)
            or _closed_underground_side(other_action, other_tile, tile)
        )
    )


def _closed_underground_side(
    action: PlanAction,
    tile: tuple[int, int],
    other_tile: tuple[int, int],
) -> bool:
    if str(action.payload.get("entity", "")) != "pipe-to-ground":
        return False
    offset_x, offset_y = {
        Direction.NORTH: (0, -1),
        Direction.EAST: (1, 0),
        Direction.SOUTH: (0, 1),
        Direction.WEST: (-1, 0),
    }.get(
        int(action.payload.get("direction", Direction.NORTH)),
        (0, 0),
    )
    return (tile[0] + offset_x, tile[1] + offset_y) != other_tile
