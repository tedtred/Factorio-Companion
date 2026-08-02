from __future__ import annotations

import math
from dataclasses import dataclass

from factorio_companion.capabilities.site_support import (
    distance_squared,
    position_tile,
    wire_chain_points,
)
from factorio_companion.capabilities.smelting_actions import (
    SmeltingBuildWorkspace,
)
from factorio_companion.capabilities.smelting_layout import SmeltingLayout
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import PrototypeCatalog


@dataclass(frozen=True)
class SmeltingPowerResult:
    anchor: Position
    failed_target: Position | None = None


def route_smelting_power(
    layout: SmeltingLayout,
    workspace: SmeltingBuildWorkspace,
    catalog: PrototypeCatalog,
) -> SmeltingPowerResult:
    draft = layout.draft
    pole_spec = catalog.entities.get(draft.pole_name)
    wire_distance = max(4.0, pole_spec.max_wire_distance - 0.5) if pole_spec else 6.0
    supply_range = max(2.0, pole_spec.supply_area_distance if pole_spec else 2.5)
    pole_records = tuple(draft.context.get("power_poles", []))
    anchor_record = min(
        pole_records,
        key=lambda value: distance_squared(
            Position.from_dict(value.get("position")),
            Position(layout.anchor_x, layout.row_y),
        ),
    )
    power_anchor = Position.from_dict(anchor_record.get("position"))
    anchor_network_id = int(anchor_record.get("electric_network_id", 0) or 0)
    powered_poles = tuple(
        Position.from_dict(value.get("position"))
        for value in pole_records
        if anchor_network_id == 0
        or int(value.get("electric_network_id", 0) or 0) == anchor_network_id
    )
    pole_targets = sorted(
        (
            Position.from_dict(action.payload["position"])
            for action in workspace.actions
            if action.type == "build"
            and catalog.entities.get(str(action.payload.get("entity", "")))
            and catalog.entities[str(action.payload.get("entity", ""))].type
            == "inserter"
        ),
        key=lambda position: (position.y, position.x),
    )
    power_network: list[tuple[Position, str]] = [
        (position, "") for position in powered_poles
    ] or [(power_anchor, "")]
    forbidden = set(
        draft.blocked_world
        | workspace.occupied
        | workspace.belt_tiles
        | workspace.egress_tiles
        | workspace.protected_endpoint_egress
        | set(workspace.input_runway_items)
    )
    coverage_radius = math.floor(supply_range)
    for target in pole_targets:
        if any(
            abs(position.x - target.x) <= supply_range
            and abs(position.y - target.y) <= supply_range
            for position, _ in power_network
        ):
            continue
        destinations = sorted(
            (
                target.offset(offset_x, offset_y)
                for offset_x in range(-coverage_radius, coverage_radius + 1)
                for offset_y in range(-coverage_radius, coverage_radius + 1)
                if position_tile(target.offset(offset_x, offset_y)) not in forbidden
            ),
            key=lambda destination: (
                min(
                    distance_squared(source, destination) for source, _ in power_network
                ),
                distance_squared(destination, target),
                destination.y,
                destination.x,
            ),
        )
        selected: tuple[tuple[Position, ...], str] | None = None
        for destination in destinations:
            for source, previous_action in sorted(
                power_network,
                key=lambda value: (
                    distance_squared(value[0], destination),
                    value[0].y,
                    value[0].x,
                ),
            ):
                points = wire_chain_points(
                    source,
                    destination,
                    forbidden,
                    wire_distance,
                )
                if points:
                    selected = (points, previous_action)
                    break
            if selected is not None:
                break
        if selected is None:
            return SmeltingPowerResult(power_anchor, target)
        points, previous_action = selected
        for point in points:
            pole_action = workspace.add_build(
                draft.pole_name,
                point,
                Direction.NORTH,
                "smelting-power",
                "smelting-power",
                depends_on=((previous_action,) if previous_action else ()),
            )
            forbidden.add(position_tile(point))
            power_network.append((point, pole_action))
            previous_action = pole_action
    return SmeltingPowerResult(power_anchor)
