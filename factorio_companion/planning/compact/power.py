from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from factorio_companion.blueprint_ir import BlueprintEntity, BlueprintIR
from factorio_companion.compact_layout import CompactLayoutError
from factorio_companion.contracts.models.world import (
    GoalSpec,
)
from factorio_companion.geometry.routing import bounded_wire_path
from factorio_companion.geometry_emitters import (
    occupied_tiles,
)
from factorio_companion.models import Position
from factorio_companion.planning.catalog import (
    PrototypeCatalog,
)

from .contracts import position_tile


def ensure_power_coverage(
    catalog: PrototypeCatalog,
    values: tuple[BlueprintIR, ...],
    blocked: set[tuple[int, int]],
    capability_fingerprint: str,
) -> BlueprintIR:
    poles = [
        entity
        for ir in values
        for entity in ir.entities
        if entity.entity_type == "electric-pole"
        or entity.name.endswith("electric-pole")
    ]
    if not poles:
        raise CompactLayoutError("compact factory has no power poles")
    pole_name = poles[0].name
    prototype = catalog.entities.get(pole_name)
    supply_distance = float(getattr(prototype, "supply_area_distance", 0) or 3.5)
    pole_phase = (
        poles[0].position.x - math.floor(poles[0].position.x),
        poles[0].position.y - math.floor(poles[0].position.y),
    )
    consumers = tuple(
        sorted(
            (
                entity
                for ir in values
                for entity in ir.entities
                if entity.entity_type == "inserter"
                or "inserter" in entity.name
                or bool(entity.recipe)
            ),
            key=lambda value: (
                value.position.y,
                value.position.x,
                value.id,
            ),
        )
    )
    pole_positions = [value.position for value in poles]
    uncovered = [
        value
        for value in consumers
        if not covered_by_pole(
            value.position,
            pole_positions,
            supply_distance,
        )
    ]
    additions: list[BlueprintEntity] = []
    occupied = set(blocked)
    while uncovered:
        candidates = {
            (x, y)
            for consumer in uncovered
            for x in range(
                math.ceil(consumer.position.x - supply_distance - pole_phase[0]),
                math.floor(consumer.position.x + supply_distance - pole_phase[0]) + 1,
            )
            for y in range(
                math.ceil(consumer.position.y - supply_distance - pole_phase[1]),
                math.floor(consumer.position.y + supply_distance - pole_phase[1]) + 1,
            )
            if (x, y) not in occupied
        }
        if not candidates:
            first = uncovered[0]
            raise CompactLayoutError(f"no clear electric-pole tile covers {first.id}")
        selected = min(
            candidates,
            key=lambda tile: (
                -sum(
                    abs(value.position.x - (tile[0] + pole_phase[0])) <= supply_distance
                    and abs(value.position.y - (tile[1] + pole_phase[1]))
                    <= supply_distance
                    for value in uncovered
                ),
                min(
                    math.hypot(
                        tile[0] + pole_phase[0] - position.x,
                        tile[1] + pole_phase[1] - position.y,
                    )
                    for position in pole_positions
                ),
                tile[1],
                tile[0],
            ),
        )
        pole = BlueprintEntity(
            f"compact-coverage:pole:{len(additions) + 1:03d}",
            pole_name,
            Position(
                selected[0] + pole_phase[0],
                selected[1] + pole_phase[1],
            ),
            entity_type="electric-pole",
            metadata={
                "item": pole_name,
                "template_role": "power-coverage",
            },
        )
        additions.append(pole)
        pole_positions.append(pole.position)
        occupied.update(occupied_tiles((pole,)))
        uncovered = [
            value
            for value in uncovered
            if not covered_by_pole(
                value.position,
                (pole.position,),
                supply_distance,
            )
        ]
    result = BlueprintIR(
        label="Compact power coverage",
        entities=tuple(additions),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return result


def covered_by_pole(
    position: Position,
    poles: Iterable[Position],
    supply_distance: float,
) -> bool:
    return any(
        abs(position.x - pole.x) <= supply_distance
        and abs(position.y - pole.y) <= supply_distance
        for pole in poles
    )


def connect_power(
    goal: GoalSpec,
    catalog: PrototypeCatalog,
    values: tuple[BlueprintIR, ...],
    existing_power: tuple[tuple[Position, str], ...],
    blocked: set[tuple[int, int]],
    capability_fingerprint: str,
) -> tuple[
    BlueprintIR,
    tuple[dict[str, Any], ...],
    dict[str, dict[str, Any]],
]:
    poles = [
        value
        for ir in values
        for value in ir.entities
        if value.entity_type == "electric-pole" or value.name.endswith("electric-pole")
    ]
    if not poles:
        raise CompactLayoutError("compact factory has no power poles")
    pole_name = poles[0].name
    prototype = catalog.entities.get(pole_name)
    wire_distance = max(
        4.0,
        float(getattr(prototype, "max_wire_distance", 0) or 9) - 0.5,
    )
    source_position, source_name = min(
        existing_power,
        key=lambda value: (
            min(
                math.hypot(
                    value[0].x - pole.position.x,
                    value[0].y - pole.position.y,
                )
                for pole in poles
            ),
            value[0].y,
            value[0].x,
        ),
    )
    entities: list[BlueprintEntity] = []
    route_contracts: list[dict[str, Any]] = []
    target_parents: dict[str, dict[str, Any]] = {}
    connected: list[tuple[Position, str, str]] = [(source_position, source_name, "")]
    remaining = list(sorted(poles, key=lambda value: value.id))
    occupied = set(blocked)
    while remaining:
        target, parent = min(
            ((target, parent) for target in remaining for parent in connected),
            key=lambda value: (
                math.hypot(
                    value[0].position.x - value[1][0].x,
                    value[0].position.y - value[1][0].y,
                ),
                value[0].position.y,
                value[0].position.x,
                value[0].id,
                value[1][0].y,
                value[1][0].x,
            ),
        )
        parent_position, parent_name, parent_entity_id = parent
        distance = math.hypot(
            parent_position.x - target.position.x,
            parent_position.y - target.position.y,
        )
        route_ids: list[str] = []
        if distance > wire_distance:
            margin = math.ceil(wire_distance * 3)
            source_tile = position_tile(parent_position)
            target_tile = position_tile(target.position)
            bounds = (
                min(source_tile[0], target_tile[0]) - margin,
                min(source_tile[1], target_tile[1]) - margin,
                max(source_tile[0], target_tile[0]) + margin,
                max(source_tile[1], target_tile[1]) + margin,
            )
            path = bounded_wire_path(
                parent_position,
                target.position,
                occupied - {source_tile, target_tile},
                wire_distance,
                bounds,
            )
            if not path:
                raise CompactLayoutError(
                    f"no collision-free power chain reaches {target.id}"
                )
            target_phase = (
                target.position.x - math.floor(target.position.x),
                target.position.y - math.floor(target.position.y),
            )
            for raw_position in path[1:-1]:
                position = Position(
                    raw_position.x + target_phase[0],
                    raw_position.y + target_phase[1],
                )
                pole = BlueprintEntity(
                    f"compact-power:pole:{len(entities) + 1:03d}",
                    pole_name,
                    position,
                    entity_type="electric-pole",
                    metadata={
                        "item": pole_name,
                        "template_role": "power-chain",
                        "power_parent_position": (parent_position.to_dict()),
                        "power_parent_entity": parent_name,
                        "power_parent_entity_id": parent_entity_id,
                        "depends_on": ([parent_entity_id] if parent_entity_id else []),
                    },
                )
                entities.append(pole)
                route_ids.append(pole.id)
                occupied.update(occupied_tiles((pole,)))
                connected.append((position, pole_name, pole.id))
                parent_position = position
                parent_name = pole_name
                parent_entity_id = pole.id
        target_parents[target.id] = {
            "power_parent_position": parent_position.to_dict(),
            "power_parent_entity": parent_name,
            "power_parent_entity_id": parent_entity_id,
        }
        connected.append((target.position, target.name, target.id))
        remaining.remove(target)
        route_contracts.append(
            {
                "id": f"compact-power-chain:{target.id}",
                "kind": "power",
                "entity_ids": route_ids,
                "tile_count": len(route_ids),
                "target_entity_id": target.id,
            }
        )
    result = BlueprintIR(
        label="Compact power chain",
        entities=tuple(entities),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return (
        result,
        tuple(route_contracts),
        target_parents,
    )


def bind_power_parent(
    entity: BlueprintEntity,
    parent: dict[str, Any] | None,
) -> BlueprintEntity:
    if not parent:
        return entity
    metadata = dict(entity.metadata)
    metadata.update(parent)
    parent_entity_id = str(parent.get("power_parent_entity_id", ""))
    dependencies = list(metadata.get("depends_on", []))
    if parent_entity_id and parent_entity_id not in dependencies:
        dependencies.append(parent_entity_id)
    metadata["depends_on"] = dependencies
    return replace(entity, metadata=metadata)
