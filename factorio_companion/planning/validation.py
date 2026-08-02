from __future__ import annotations

import math
from collections.abc import Iterable

from factorio_companion.contracts.models.planning import (
    MaterialFlow,
    PlanAction,
)
from factorio_companion.geometry.routing import (
    belt_direction_offset,
    direction_between,
    maximum_route_tiles,
    position_tile,
)
from factorio_companion.models import Direction, Position

from .catalog import PrototypeCatalog
from .types import LayoutTopologyError


def material_flow_verification_timing(
    actions: Iterable[PlanAction],
    flows: Iterable[MaterialFlow],
    catalog: PrototypeCatalog,
) -> tuple[int, int]:
    action_by_id = {action.id: action for action in actions}
    default_belt_speed = 0.03125
    transport_belt = catalog.entities.get("transport-belt")
    if transport_belt is not None and transport_belt.belt_speed > 0:
        default_belt_speed = transport_belt.belt_speed
    longest_transit_ticks = 0
    for flow in flows:
        belt_steps: list[tuple[Position, float]] = []
        for action_id in flow.action_ids:
            action = action_by_id.get(action_id)
            if action is None:
                continue
            entity_name = str(action.payload.get("entity", ""))
            entity = catalog.entities.get(entity_name)
            entity_type = entity.type if entity is not None else entity_name
            if entity_type not in {
                "transport-belt",
                "underground-belt",
                "loader",
                "loader-1x1",
            }:
                continue
            speed = (
                entity.belt_speed
                if entity is not None and entity.belt_speed > 0
                else default_belt_speed
            )
            belt_steps.append(
                (
                    Position.from_dict(action.payload.get("position")),
                    speed,
                )
            )
        if not belt_steps:
            continue
        transit_ticks = math.ceil(1 / belt_steps[0][1])
        for (left, left_speed), (right, right_speed) in zip(
            belt_steps,
            belt_steps[1:],
            strict=False,
        ):
            distance_tiles = max(
                abs(right.x - left.x),
                abs(right.y - left.y),
            )
            transit_ticks += math.ceil(distance_tiles / min(left_speed, right_speed))
        longest_transit_ticks = max(longest_transit_ticks, transit_ticks)
    warmup_ticks = max(3600, longest_transit_ticks + 600)
    window_ticks = 7200
    deadline_ticks = max(21600, warmup_ticks + window_ticks * 2)
    return warmup_ticks, deadline_ticks


def validate_material_flows(
    actions: Iterable[PlanAction],
    flows: Iterable[MaterialFlow],
) -> None:
    action_by_id = {action.id: action for action in actions}
    material_by_belt_tile: dict[tuple[int, int], str] = {}
    for flow in flows:
        ordered_belts: list[PlanAction] = []
        for action_id in flow.action_ids:
            action = action_by_id.get(action_id)
            if action is None:
                raise ValueError(
                    f"material flow {flow.id} references missing action {action_id}"
                )
            if action.payload.get("entity") in {
                "transport-belt",
                "underground-belt",
            }:
                ordered_belts.append(action)
        if not ordered_belts:
            raise ValueError(f"material flow {flow.id} has no transport belt actions")
        inter_port_belts = [
            action
            for action in ordered_belts
            if action.payload.get("template_role") == "inter-port-route"
            and ":internal:" not in str(action.payload.get("flow_id", ""))
        ]
        route_groups: dict[str, list[PlanAction]] = {}
        for action in inter_port_belts:
            route_groups.setdefault(
                str(action.payload.get("flow_id", "")),
                [],
            ).append(action)
        bounded_routes = tuple(route_groups.values()) or (ordered_belts,)
        for detour_belts in bounded_routes:
            route_start = Position.from_dict(detour_belts[0].payload.get("position"))
            route_end = Position.from_dict(detour_belts[-1].payload.get("position"))
            if len(detour_belts) > maximum_route_tiles(
                route_start,
                route_end,
            ):
                raise ValueError(
                    f"material flow {flow.id} route "
                    f"{detour_belts[0].payload.get('flow_id', '')} uses "
                    f"{len(detour_belts)} belts for a disproportionately "
                    "long detour"
                )
        for belt in ordered_belts:
            tile = position_tile(Position.from_dict(belt.payload.get("position")))
            existing_item = material_by_belt_tile.get(tile)
            if existing_item is not None and existing_item != flow.item:
                raise ValueError(
                    f"belt tile {tile[0]},{tile[1]} mixes "
                    f"{existing_item} with {flow.item}"
                )
            material_by_belt_tile[tile] = flow.item
        for current, following in zip(ordered_belts, ordered_belts[1:], strict=False):
            current_tile = position_tile(
                Position.from_dict(current.payload.get("position"))
            )
            following_tile = position_tile(
                Position.from_dict(following.payload.get("position"))
            )
            current_entity = str(current.payload.get("entity", ""))
            following_entity = str(following.payload.get("entity", ""))
            if (
                current_entity == "underground-belt"
                and following_entity == "underground-belt"
                and current.payload.get("belt_to_ground_type") == "input"
                and following.payload.get("belt_to_ground_type") == "output"
            ):
                expected_direction = int(
                    current.payload.get("direction", Direction.NORTH)
                )
                actual_direction = int(
                    following.payload.get("direction", Direction.NORTH)
                )
                delta_x = following_tile[0] - current_tile[0]
                delta_y = following_tile[1] - current_tile[1]
                distance_tiles = abs(delta_x) + abs(delta_y)
                if (
                    expected_direction != actual_direction
                    or distance_tiles < 2
                    or distance_tiles > 5
                    or direction_between(
                        current_tile,
                        following_tile,
                    )
                    != expected_direction
                ):
                    raise ValueError(
                        f"material flow {flow.id} has an invalid underground-belt pair"
                    )
                continue
            if (
                abs(current_tile[0] - following_tile[0])
                + abs(current_tile[1] - following_tile[1])
                != 1
            ):
                raise ValueError(
                    f"material flow {flow.id} has non-adjacent belt actions "
                    f"{current.id} and {following.id}"
                )
            expected_direction = direction_between(current_tile, following_tile)
            actual_direction = int(current.payload.get("direction", Direction.NORTH))
            if actual_direction != expected_direction:
                raise ValueError(
                    f"material flow {flow.id} belt {current.id} points "
                    f"{actual_direction}, expected {expected_direction}"
                )


def validate_dedicated_belt_connections(actions: Iterable[PlanAction]) -> None:
    belt_by_tile = {
        position_tile(Position.from_dict(action.payload.get("position"))): action
        for action in actions
        if action.payload.get("entity") in {"transport-belt", "underground-belt"}
    }
    for tile, action in belt_by_tile.items():
        material = str(action.payload.get("material_item", ""))
        if (
            action.payload.get("entity") == "underground-belt"
            and action.payload.get("belt_to_ground_type") == "input"
        ):
            continue
        offset = belt_direction_offset(
            int(action.payload.get("direction", Direction.NORTH))
        )
        if not material or offset is None:
            continue
        following = belt_by_tile.get((tile[0] + offset[0], tile[1] + offset[1]))
        if following is None:
            continue
        following_material = str(following.payload.get("material_item", ""))
        if following_material and following_material != material:
            raise LayoutTopologyError(
                f"belt connection {action.id} -> {following.id} mixes "
                f"{material} with {following_material}"
            )


def measured_rate_per_minute(
    start_count: float,
    end_count: float,
    elapsed_ticks: int,
) -> float:
    if elapsed_ticks <= 0:
        return 0.0
    return max(0.0, end_count - start_count) * 3600 / elapsed_ticks
