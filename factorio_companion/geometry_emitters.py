from __future__ import annotations

import heapq
import math
from typing import Iterable

from .blueprint_ir import (
    AABB,
    BlueprintEntity,
    BlueprintIR,
    BlueprintPort,
    SparseSpatialIndex,
)
from .copilot_models import GeometryTemplateInstance
from .geometry_templates import (
    GeometryTemplateError,
    GeometryTemplateRegistry,
    _entity_dimensions,
    _placement_item,
)
from .models import Position
from .procedural_planner import PrototypeCatalog


DEFAULT_ROUTE_NODE_LIMIT = 4096


def emit_machine_row(
    registry: GeometryTemplateRegistry,
    template_id: str,
    row_id: str,
    position: Position,
    catalog: PrototypeCatalog,
    *,
    machine_count: int,
    machine_spacing: int = 7,
    rotation: int = 0,
    block_id: str = "",
    recipe: str = "",
    machine_name: str = "",
    substitutions: dict[str, str] | None = None,
    port_bindings: dict[str, str] | None = None,
    capability_fingerprint: str = "",
) -> tuple[tuple[GeometryTemplateInstance, ...], BlueprintIR]:
    """Repeat a compact machine cell while sharing coincident belt tiles."""

    count = int(machine_count)
    if count <= 0:
        raise GeometryTemplateError("machine row requires a positive count")
    spacing = max(1, int(machine_spacing))
    turns = int(rotation) % 4
    instances: list[GeometryTemplateInstance] = []
    values: list[BlueprintIR] = []
    for index in range(count):
        local_offset = Position(index * spacing, 0)
        rotated_offset = _rotate_offset(local_offset, turns)
        instance, ir = registry.instantiate(
            template_id,
            f"{row_id}:cell:{index:03d}",
            Position(
                position.x + rotated_offset.x,
                position.y + rotated_offset.y,
            ),
            catalog,
            rotation=turns,
            block_id=block_id,
            recipe=recipe,
            machine_name=machine_name,
            substitutions=substitutions,
            port_bindings=port_bindings,
            capability_fingerprint=capability_fingerprint,
        )
        instances.append(instance)
        values.append(ir)

    entities: list[BlueprintEntity] = []
    route_entity_by_key: dict[
        tuple[str, float, float, int, str],
        BlueprintEntity,
    ] = {}
    for value in values:
        for entity in value.entities:
            role = str(entity.metadata.get("template_role", ""))
            if "-belt" not in role and role not in {
                "input-belt",
                "output-belt",
            }:
                entities.append(entity)
                continue
            key = (
                entity.name,
                float(entity.position.x),
                float(entity.position.y),
                entity.direction,
                entity.belt_to_ground_type,
            )
            previous = route_entity_by_key.get(key)
            if previous is not None:
                if (
                    previous.metadata.get("template_role")
                    != entity.metadata.get("template_role")
                ):
                    raise GeometryTemplateError(
                        f"machine row {row_id} overlaps incompatible "
                        f"belt roles at {entity.position.x:g},"
                        f"{entity.position.y:g}"
                    )
                continue
            route_entity_by_key[key] = entity
            entities.append(entity)

    route_groups: dict[
        tuple[str, str, int, float],
        list[BlueprintEntity],
    ] = {}
    for entity in route_entity_by_key.values():
        role = str(entity.metadata.get("template_role", ""))
        if entity.direction in {4, 12}:
            lane = float(entity.position.y)
        elif entity.direction in {0, 8}:
            lane = float(entity.position.x)
        else:
            continue
        route_groups.setdefault(
            (role, entity.name, entity.direction, lane),
            [],
        ).append(entity)
    existing_route_tiles = {
        (
            entity.name,
            float(entity.position.x),
            float(entity.position.y),
            entity.direction,
        )
        for entity in route_entity_by_key.values()
    }
    bridge_index = 0
    for (
        role,
        entity_name,
        direction,
        lane,
    ), lane_entities in sorted(route_groups.items()):
        coordinates = [
            (
                int(round(value.position.x))
                if direction in {4, 12}
                else int(round(value.position.y))
            )
            for value in lane_entities
        ]
        if not coordinates:
            continue
        sample = min(lane_entities, key=lambda value: value.id)
        for coordinate in range(min(coordinates), max(coordinates) + 1):
            position = (
                Position(coordinate, lane)
                if direction in {4, 12}
                else Position(lane, coordinate)
            )
            key = (
                entity_name,
                float(position.x),
                float(position.y),
                direction,
            )
            if key in existing_route_tiles:
                continue
            bridge_index += 1
            existing_route_tiles.add(key)
            entities.append(
                replace_entity_id(
                    sample,
                    f"{row_id}:bridge:{bridge_index:04d}",
                    position,
                    role,
                )
            )

    ports: list[BlueprintPort] = []
    for index, value in enumerate(values):
        for port in value.ports:
            if port.material_kind == "power":
                ports.append(port)
            elif port.direction == "input" and index == 0:
                ports.append(port)
            elif port.direction == "output" and index == len(values) - 1:
                ports.append(port)
            elif port.direction == "bidirectional" and index in {
                0,
                len(values) - 1,
            }:
                ports.append(port)
    result = BlueprintIR(
        label=row_id,
        description=(
            f"Parametric {count}-machine row from {template_id}."
        ),
        entities=tuple(sorted(entities, key=lambda value: value.id)),
        ports=tuple(sorted(ports, key=lambda value: value.id)),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return tuple(instances), result


def emit_resource_patch_miners(
    emitter_id: str,
    resource_name: str,
    resource_positions: Iterable[Position],
    catalog: PrototypeCatalog,
    *,
    drill_name: str,
    maximum_drills: int,
    coverage_radius: float = 2.49,
    direction: int = 8,
    blockers: Iterable[AABB] = (),
    capability_fingerprint: str = "",
) -> BlueprintIR:
    """Greedily cover observed natural resource tiles with legal drill cells."""

    if int(maximum_drills) <= 0:
        raise GeometryTemplateError("miner emitter requires a positive limit")
    prototype = catalog.entities.get(drill_name) or catalog.machines.get(
        drill_name
    )
    if prototype is None or not getattr(prototype, "available", False):
        raise GeometryTemplateError(
            f"mining drill {drill_name} is unavailable"
        )
    resource_tiles = {
        (int(round(value.x)), int(round(value.y)))
        for value in resource_positions
    }
    if not resource_tiles:
        raise GeometryTemplateError(
            f"resource patch {resource_name} has no observed tiles"
        )
    width, height, entity_type = _entity_dimensions(
        catalog,
        drill_name,
    )
    blocked_index: SparseSpatialIndex[None] = SparseSpatialIndex()
    for index, bounds in enumerate(blockers):
        blocked_index.add(f"blocker:{index:04d}", bounds, None)
    placed_index: SparseSpatialIndex[None] = SparseSpatialIndex()
    remaining = set(resource_tiles)
    entities: list[BlueprintEntity] = []
    ports: list[BlueprintPort] = []
    candidates = tuple(sorted(resource_tiles, key=lambda value: (value[1], value[0])))
    radius = max(0.5, float(coverage_radius))
    for drill_index in range(int(maximum_drills)):
        scored: list[
            tuple[int, int, int, tuple[int, int], AABB, set[tuple[int, int]]]
        ] = []
        for candidate in candidates:
            position = Position(candidate[0], candidate[1])
            bounds = AABB(
                position.x - width / 2,
                position.y - height / 2,
                position.x + width / 2,
                position.y + height / 2,
            )
            if blocked_index.query(bounds) or placed_index.query(bounds):
                continue
            covered = {
                tile
                for tile in remaining
                if (
                    abs(tile[0] - candidate[0]) <= radius
                    and abs(tile[1] - candidate[1]) <= radius
                )
            }
            if not covered:
                continue
            scored.append(
                (
                    -len(covered),
                    candidate[1],
                    candidate[0],
                    candidate,
                    bounds,
                    covered,
                )
            )
        if not scored:
            break
        _negative_count, _y, _x, center, bounds, covered = min(scored)
        entity_id = f"{emitter_id}:miner:{drill_index:03d}"
        position = Position(center[0], center[1])
        placed_index.add(entity_id, bounds, None)
        entities.append(
            BlueprintEntity(
                id=entity_id,
                name=drill_name,
                position=position,
                direction=int(direction) % 16,
                entity_type=entity_type,
                width=width,
                height=height,
                metadata={
                    "item": _placement_item(catalog, drill_name),
                    "resource": resource_name,
                    "template_role": "natural-resource-miner",
                    "covered_resource_tiles": len(covered),
                },
            )
        )
        output_offset = _direction_offset(int(direction) % 16)
        if output_offset is None:
            raise GeometryTemplateError(
                f"mining drill direction {direction} is not cardinal"
            )
        output_distance = (
            height / 2 + 0.5
            if output_offset[1]
            else width / 2 + 0.5
        )
        ports.append(
            BlueprintPort(
                id=f"{emitter_id}:output:{drill_index:03d}",
                material_kind="item",
                direction="output",
                position=Position(
                    position.x + output_offset[0] * output_distance,
                    position.y + output_offset[1] * output_distance,
                ),
                facing=int(direction) % 16,
                capacity_per_minute=900,
                material_name=resource_name,
            )
        )
        remaining.difference_update(covered)
        if not remaining:
            break
    if not entities:
        raise GeometryTemplateError(
            f"no mining drill fits observed {resource_name} patch"
        )
    result = BlueprintIR(
        label=emitter_id,
        description=(
            f"Natural {resource_name} patch coverage with "
            f"{len(entities)} {drill_name}."
        ),
        entities=tuple(entities),
        ports=tuple(ports),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return result


def emit_port_connection(
    route_id: str,
    source: BlueprintPort,
    target: BlueprintPort,
    *,
    entity_name: str,
    entity_type: str,
    item_name: str = "",
    blocked_tiles: Iterable[tuple[int, int]] = (),
    maximum_tiles: int | None = None,
    node_limit: int = DEFAULT_ROUTE_NODE_LIMIT,
    capability_fingerprint: str = "",
) -> BlueprintIR:
    if source.material_kind != target.material_kind:
        raise GeometryTemplateError(
            f"route {route_id} connects unlike material kinds"
        )
    if source.material_kind not in {"item", "fluid"}:
        raise GeometryTemplateError(
            f"route {route_id} cannot route {source.material_kind}"
        )
    if (
        source.material_name
        and target.material_name
        and source.material_name != target.material_name
    ):
        raise GeometryTemplateError(
            f"route {route_id} connects unlike materials"
        )
    start = _tile(source.position)
    goal = _tile(target.position)
    manhattan = _manhattan(start, goal)
    limit = (
        int(maximum_tiles)
        if maximum_tiles is not None
        else math.ceil(1.5 * manhattan + 12)
    )
    if limit < manhattan:
        raise GeometryTemplateError(
            f"route {route_id} tile limit is shorter than Manhattan distance"
        )
    path = _bounded_astar(
        start,
        goal,
        set(blocked_tiles),
        maximum_tiles=limit,
        node_limit=max(1, int(node_limit)),
    )
    if not path:
        raise GeometryTemplateError(
            f"route {route_id} has no path within {limit} tiles and "
            f"{node_limit} expanded nodes"
        )
    material_name = source.material_name or target.material_name
    entities: list[BlueprintEntity] = []
    for index, tile in enumerate(path):
        direction = 0
        if source.material_kind == "item":
            if index + 1 < len(path):
                direction = _direction_between(tile, path[index + 1])
            elif len(path) > 1:
                direction = _direction_between(path[index - 1], tile)
            else:
                direction = (target.facing + 8) % 16
        entities.append(
            BlueprintEntity(
                id=f"{route_id}:segment:{index:04d}",
                name=entity_name,
                position=Position(tile[0], tile[1]),
                direction=direction,
                entity_type=entity_type,
                metadata={
                    "item": item_name or entity_name,
                    "flow_id": route_id,
                    "material_kind": source.material_kind,
                    "material_name": material_name,
                    "template_role": "inter-port-route",
                    "route_index": index,
                },
            )
        )
    result = BlueprintIR(
        label=route_id,
        description=(
            f"Bounded {source.material_kind} route for "
            f"{material_name or 'unbound material'}."
        ),
        entities=tuple(entities),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate().require()
    return result


def emit_pole_chain(
    chain_id: str,
    start: Position,
    target: Position,
    catalog: PrototypeCatalog,
    *,
    pole_name: str,
    maximum_wire_distance: float | None = None,
    capability_fingerprint: str = "",
) -> BlueprintIR:
    prototype = catalog.entities.get(pole_name)
    if prototype is None or not prototype.available:
        raise GeometryTemplateError(
            f"electric pole {pole_name} is unavailable"
        )
    wire_distance = float(
        maximum_wire_distance
        if maximum_wire_distance is not None
        else prototype.max_wire_distance
    )
    if wire_distance <= 0:
        raise GeometryTemplateError(
            f"electric pole {pole_name} has no wire distance"
        )
    spacing = max(1.0, wire_distance * 0.9)
    distance = math.hypot(target.x - start.x, target.y - start.y)
    count = max(1, math.ceil(distance / spacing))
    width, height, entity_type = _entity_dimensions(catalog, pole_name)
    positions: list[Position] = []
    seen: set[tuple[int, int]] = set()
    for index in range(1, count + 1):
        tile = (
            int(round(start.x + (target.x - start.x) * index / count)),
            int(round(start.y + (target.y - start.y) * index / count)),
        )
        if tile in seen:
            continue
        seen.add(tile)
        positions.append(Position(tile[0], tile[1]))
    entities = tuple(
        BlueprintEntity(
            id=f"{chain_id}:pole:{index:03d}",
            name=pole_name,
            position=position,
            entity_type=entity_type or "electric-pole",
            width=width,
            height=height,
            metadata={
                "item": _placement_item(catalog, pole_name),
                "template_role": "power-chain",
                "chain_id": chain_id,
            },
        )
        for index, position in enumerate(positions, 1)
    )
    result = BlueprintIR(
        label=chain_id,
        description=f"Deterministic {pole_name} chain.",
        entities=entities,
        ports=(
            BlueprintPort(
                id=f"{chain_id}:power-output",
                material_kind="power",
                direction="output",
                position=positions[-1],
                facing=0,
                capacity_per_minute=1,
            ),
        ),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return result


def _bounded_astar(
    start: tuple[int, int],
    goal: tuple[int, int],
    blocked: set[tuple[int, int]],
    *,
    maximum_tiles: int,
    node_limit: int,
) -> tuple[tuple[int, int], ...]:
    blocked = set(blocked)
    blocked.discard(start)
    blocked.discard(goal)
    queue: list[tuple[int, int, int, int]] = [
        (_manhattan(start, goal), 0, start[1], start[0])
    ]
    cost = {start: 0}
    previous: dict[tuple[int, int], tuple[int, int]] = {}
    expanded = 0
    while queue and expanded < node_limit:
        _priority, current_cost, y, x = heapq.heappop(queue)
        current = (x, y)
        if current_cost != cost.get(current):
            continue
        expanded += 1
        if current == goal:
            path = [current]
            while current in previous:
                current = previous[current]
                path.append(current)
            path.reverse()
            return tuple(path)
        for offset in ((0, -1), (1, 0), (0, 1), (-1, 0)):
            candidate = (
                current[0] + offset[0],
                current[1] + offset[1],
            )
            if candidate in blocked:
                continue
            next_cost = current_cost + 1
            if (
                next_cost > maximum_tiles
                or next_cost + _manhattan(candidate, goal)
                > maximum_tiles
                or next_cost >= cost.get(candidate, math.inf)
            ):
                continue
            cost[candidate] = next_cost
            previous[candidate] = current
            heapq.heappush(
                queue,
                (
                    next_cost + _manhattan(candidate, goal),
                    next_cost,
                    candidate[1],
                    candidate[0],
                ),
            )
    return ()


def _rotate_offset(position: Position, turns: int) -> Position:
    normalized = int(turns) % 4
    if normalized == 0:
        return position
    if normalized == 1:
        return Position(-position.y, position.x)
    if normalized == 2:
        return Position(-position.x, -position.y)
    return Position(position.y, -position.x)


def _tile(position: Position) -> tuple[int, int]:
    return int(round(position.x)), int(round(position.y))


def _manhattan(
    left: tuple[int, int],
    right: tuple[int, int],
) -> int:
    return abs(left[0] - right[0]) + abs(left[1] - right[1])


def _direction_offset(direction: int) -> tuple[int, int] | None:
    return {
        0: (0, -1),
        4: (1, 0),
        8: (0, 1),
        12: (-1, 0),
    }.get(int(direction) % 16)


def _direction_between(
    start: tuple[int, int],
    end: tuple[int, int],
) -> int:
    offset = (end[0] - start[0], end[1] - start[1])
    for direction, candidate in (
        (0, (0, -1)),
        (4, (1, 0)),
        (8, (0, 1)),
        (12, (-1, 0)),
    ):
        if offset == candidate:
            return direction
    raise GeometryTemplateError(
        f"route segment {start} -> {end} is not cardinal and adjacent"
    )


def replace_entity_id(
    source: BlueprintEntity,
    entity_id: str,
    position: Position,
    role: str,
) -> BlueprintEntity:
    return BlueprintEntity(
        id=entity_id,
        name=source.name,
        position=position,
        direction=source.direction,
        recipe=source.recipe,
        belt_to_ground_type=source.belt_to_ground_type,
        entity_type=source.entity_type,
        width=source.width,
        height=source.height,
        metadata={
            **source.metadata,
            "template_role": role,
            "parametric_bridge": True,
        },
    )
