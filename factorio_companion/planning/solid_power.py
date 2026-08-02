from __future__ import annotations

import math

from factorio_companion.geometry.routing import (
    bounded_wire_path,
    position_distance,
    position_tile,
)
from factorio_companion.models import Position

from .catalog import PrototypeCatalog
from .solid_flow_preparation import SolidRoutingContext
from .solid_layout_state import SolidLayoutState
from .types import ProductionNode


def connect_solid_power(
    state: SolidLayoutState,
    context: SolidRoutingContext,
    nodes: list[ProductionNode],
    power_anchor: Position,
    existing_power_anchors: tuple[Position, ...],
    catalog: PrototypeCatalog,
) -> None:
    pole_spec = catalog.entities.get("medium-electric-pole")
    supply_distance = (
        pole_spec.supply_area_distance
        if pole_spec is not None and pole_spec.supply_area_distance > 0
        else 3.5
    )
    wire_distance = max(
        4.0,
        (
            pole_spec.max_wire_distance
            if pole_spec is not None and pole_spec.max_wire_distance > 0
            else 9.0
        )
        - 0.5,
    )
    machine_names = {node.machine.name for node in nodes}
    consumer_names = machine_names | {
        "inserter",
        "fast-inserter",
        "long-handed-inserter",
    }
    power_consumers = [
        (
            Position.from_dict(action.payload.get("position")),
            str(action.payload.get("block_id", "")),
            action.id,
        )
        for action in state.actions
        if action.type == "build"
        and str(action.payload.get("entity", "")) in consumer_names
        and action.payload.get("position") is not None
    ]
    network_positions = list(dict.fromkeys(existing_power_anchors or (power_anchor,)))
    planned_pole_action_by_tile: dict[tuple[int, int], str] = {}
    while True:
        uncovered = [
            consumer
            for consumer in power_consumers
            if not _has_supply(consumer[0], network_positions, supply_distance)
        ]
        if not uncovered:
            return
        target, block_id, action_id = min(
            uncovered,
            key=lambda consumer: (
                min(position_distance(consumer[0], pole) for pole in network_positions),
                consumer[1],
                consumer[0].y,
                consumer[0].x,
                consumer[2],
            ),
        )
        selected_path = _select_pole_path(
            target,
            network_positions,
            context.routing_blocked,
            supply_distance,
            wire_distance,
        )
        if not selected_path:
            raise ValueError(
                f"could not connect electric coverage for {action_id} "
                f"at {target.x},{target.y}"
            )
        previous_action = planned_pole_action_by_tile.get(
            position_tile(selected_path[0]),
            "",
        )
        for point in selected_path[1:]:
            pole_action = state.add(
                "medium-electric-pole",
                "medium-electric-pole",
                point,
                0,
                "power",
                depends_on=((previous_action,) if previous_action else ()),
                block_id=block_id,
            )
            placed = Position(
                math.floor(point.x) + 0.5,
                math.floor(point.y) + 0.5,
            )
            network_positions.append(placed)
            context.routing_blocked.add(position_tile(placed))
            planned_pole_action_by_tile[position_tile(placed)] = pole_action
            previous_action = pole_action
        if not _has_supply(target, network_positions, supply_distance):
            raise ValueError(
                f"electric pole chain does not cover {action_id} "
                f"at {target.x},{target.y}"
            )


def _has_supply(
    position: Position,
    network_positions: list[Position],
    supply_distance: float,
) -> bool:
    return any(
        abs(position.x - pole.x) <= supply_distance
        and abs(position.y - pole.y) <= supply_distance
        for pole in network_positions
    )


def _select_pole_path(
    target: Position,
    network_positions: list[Position],
    routing_blocked: set[tuple[int, int]],
    supply_distance: float,
    wire_distance: float,
) -> list[Position]:
    radius = math.floor(supply_distance)
    candidates = [
        Position(
            math.floor(target.x) + offset_x + 0.5,
            math.floor(target.y) + offset_y + 0.5,
        )
        for offset_y in range(-radius, radius + 1)
        for offset_x in range(-radius, radius + 1)
        if abs(offset_x) <= supply_distance
        and abs(offset_y) <= supply_distance
        and (
            math.floor(target.x) + offset_x,
            math.floor(target.y) + offset_y,
        )
        not in routing_blocked
    ]
    candidates.sort(
        key=lambda candidate: (
            min(position_distance(candidate, pole) for pole in network_positions),
            position_distance(candidate, target),
            candidate.y,
            candidate.x,
        )
    )
    for candidate in candidates:
        sources = sorted(
            network_positions,
            key=lambda source: (
                position_distance(source, candidate),
                source.y,
                source.x,
            ),
        )[:8]
        for network_source in sources:
            source_tile = position_tile(network_source)
            candidate_tile = position_tile(candidate)
            margin = math.ceil(wire_distance * 2)
            bounds = (
                min(source_tile[0], candidate_tile[0]) - margin,
                min(source_tile[1], candidate_tile[1]) - margin,
                max(source_tile[0], candidate_tile[0]) + margin,
                max(source_tile[1], candidate_tile[1]) + margin,
            )
            selected_path = bounded_wire_path(
                network_source,
                candidate,
                routing_blocked,
                wire_distance,
                bounds,
            )
            if selected_path:
                return selected_path
    return []
