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
from factorio_companion.contracts.models.factory import (
    GeometryTemplateInstance,
)
from .geometry_templates import (
    GeometryTemplateError,
    GeometryTemplateRegistry,
    entity_dimensions as _entity_dimensions,
    placement_item as _placement_item,
)
from .models import Position
from .geometry.routing import (
    bounded_path_with_underground as _bounded_path_with_underground,
)
from .planning.catalog import PrototypeCatalog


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
    inserter_counts: dict[str, int] | None = None,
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
        if inserter_counts:
            ir = _augment_cell_inserters(
                ir,
                catalog,
                inserter_counts,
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


def emit_machine_grid(
    registry: GeometryTemplateRegistry,
    template_id: str,
    grid_id: str,
    position: Position,
    catalog: PrototypeCatalog,
    *,
    machine_count: int,
    machines_per_row: int = 4,
    machine_spacing: int = 6,
    row_spacing: int = 16,
    rotation: int = 0,
    block_id: str = "",
    recipe: str = "",
    machine_name: str = "",
    substitutions: dict[str, str] | None = None,
    port_bindings: dict[str, str] | None = None,
    inserter_counts: dict[str, int] | None = None,
    connect_output_rows: bool = True,
    capability_fingerprint: str = "",
) -> tuple[
    tuple[GeometryTemplateInstance, ...],
    BlueprintIR,
    tuple[dict[str, object], ...],
]:
    count = int(machine_count)
    row_capacity = max(1, int(machines_per_row))
    if count <= 0:
        raise GeometryTemplateError("machine grid requires a positive count")

    instances, row_values = _emit_machine_grid_rows(
        registry,
        template_id,
        grid_id,
        catalog,
        count=count,
        row_capacity=row_capacity,
        machine_spacing=machine_spacing,
        row_spacing=row_spacing,
        block_id=block_id,
        recipe=recipe,
        machine_name=machine_name,
        substitutions=substitutions,
        port_bindings=port_bindings,
        inserter_counts=inserter_counts,
        connect_output_rows=connect_output_rows,
        capability_fingerprint=capability_fingerprint,
    )
    route_values, route_contracts, power_entities = (
        _connect_machine_grid_rows(
            grid_id,
            row_values,
            catalog,
            block_id=block_id,
            connect_output_rows=connect_output_rows,
            capability_fingerprint=capability_fingerprint,
        )
    )
    local = _assemble_machine_grid_ir(
        grid_id,
        template_id,
        count,
        row_values,
        route_values,
        power_entities,
        connect_output_rows=connect_output_rows,
        capability_fingerprint=capability_fingerprint,
    )
    local.validate(catalog).require()
    return _transform_machine_grid(
        local,
        instances,
        position,
        rotation,
        catalog,
        route_contracts,
    )


def _emit_machine_grid_rows(
    registry: GeometryTemplateRegistry,
    template_id: str,
    grid_id: str,
    catalog: PrototypeCatalog,
    *,
    count: int,
    row_capacity: int,
    machine_spacing: int,
    row_spacing: int,
    block_id: str,
    recipe: str,
    machine_name: str,
    substitutions: dict[str, str] | None,
    port_bindings: dict[str, str] | None,
    inserter_counts: dict[str, int] | None,
    connect_output_rows: bool,
    capability_fingerprint: str,
) -> tuple[list[GeometryTemplateInstance], list[BlueprintIR]]:
    row_values: list[BlueprintIR] = []
    instances: list[GeometryTemplateInstance] = []
    remaining = count
    row_index = 0
    while remaining:
        row_count = min(row_capacity, remaining)
        if connect_output_rows:
            row_turns = 0 if row_index % 2 == 0 else 2
        else:
            # Final-product rows put their outputs on the outside edges. The
            # ingredient lanes still face inward and can share one feed.
            row_turns = 2 if row_index % 2 == 0 else 0
        row_port_bindings = dict(port_bindings or {})
        row_inserter_counts = dict(inserter_counts or {})
        if row_turns == 2:
            input_keys = sorted(
                key
                for key in row_port_bindings
                if key.startswith("input-")
            )
            input_values = [
                row_port_bindings[key] for key in input_keys
            ]
            for key, value in zip(
                input_keys,
                reversed(input_values),
            ):
                row_port_bindings[key] = value
            count_keys = [
                f"input-inserter-{key.rsplit('-', 1)[-1]}"
                for key in input_keys
            ]
            count_values = [
                row_inserter_counts.get(key, 1)
                for key in count_keys
            ]
            for key, value in zip(
                count_keys,
                reversed(count_values),
            ):
                row_inserter_counts[key] = value
        row_origin = Position(
            (
                0
                if row_turns == 0
                else (row_capacity - 1) * max(1, int(machine_spacing))
            )
            + (
                1
                if not connect_output_rows and row_index % 2 == 1
                else 0
            ),
            row_index * max(1, int(row_spacing)),
        )
        row_instances, row_ir = emit_machine_row(
            registry,
            template_id,
            f"{grid_id}:row:{row_index:02d}",
            row_origin,
            catalog,
            machine_count=row_count,
            machine_spacing=machine_spacing,
            rotation=row_turns,
            block_id=block_id,
            recipe=recipe,
            machine_name=machine_name,
            substitutions=substitutions,
            port_bindings=row_port_bindings,
            inserter_counts=row_inserter_counts,
            capability_fingerprint=capability_fingerprint,
        )
        instances.extend(row_instances)
        row_values.append(row_ir)
        remaining -= row_count
        row_index += 1

    return instances, row_values


def _connect_machine_grid_rows(
    grid_id: str,
    row_values: list[BlueprintIR],
    catalog: PrototypeCatalog,
    *,
    block_id: str,
    connect_output_rows: bool,
    capability_fingerprint: str,
) -> tuple[
    list[BlueprintIR],
    list[dict[str, object]],
    tuple[BlueprintEntity, ...],
]:

    route_values: list[BlueprintIR] = []
    route_contracts: list[dict[str, object]] = []
    power_entities = _bridge_row_power(
        grid_id,
        row_values,
        catalog,
        block_id=block_id,
    )
    blocked = _occupied_tiles(
        (
            entity
            for value in row_values
            for entity in value.entities
        )
    )
    blocked.update(_occupied_tiles(power_entities))
    for row_index in range(len(row_values) - 1):
        source_row = row_values[row_index]
        target_row = row_values[row_index + 1]
        source_lanes = _belt_lanes_by_role(source_row)
        target_lanes = _belt_lanes_by_role(target_row)
        target_role_by_material = {
            str(
                lane[0].metadata.get(
                    "material_item",
                    lane[0].metadata.get("material_name", ""),
                )
            ): role
            for role, lane in target_lanes.items()
        }
        target_role_for_source = {
            role: target_role_by_material.get(
                str(
                    lane[0].metadata.get(
                        "material_item",
                        lane[0].metadata.get("material_name", ""),
                    )
                ),
                role,
            )
            for role, lane in source_lanes.items()
        }
        roles = sorted(
            (
                role
                for role, target_role in target_role_for_source.items()
                if target_role in target_lanes
                and (connect_output_rows or role != "output-belt")
            ),
            key=_internal_lane_route_key,
        )
        endpoints_by_role = {}
        for role in roles:
            source_lane = source_lanes[role]
            target_lane = target_lanes[
                target_role_for_source[role]
            ]
            source_direction = int(source_lane[0].direction)
            target_direction = int(target_lane[0].direction)
            source_vector = _direction_offset(source_direction)
            target_vector = _direction_offset(target_direction)
            if source_vector is None or target_vector is None:
                raise GeometryTemplateError(
                    f"machine grid {grid_id} has a non-cardinal belt lane"
                )
            source_end = max(
                source_lane,
                key=lambda value: (
                    value.position.x * source_vector[0]
                    + value.position.y * source_vector[1],
                    value.id,
                ),
            )
            target_start = min(
                target_lane,
                key=lambda value: (
                    value.position.x * target_vector[0]
                    + value.position.y * target_vector[1],
                    value.id,
                ),
            )
            endpoints_by_role[role] = (
                Position(
                    source_end.position.x + source_vector[0],
                    source_end.position.y + source_vector[1],
                ),
                Position(
                    target_start.position.x - target_vector[0],
                    target_start.position.y - target_vector[1],
                ),
                source_direction,
                (target_direction + 8) % 16,
            )
        reserved_endpoints = {
            _tile(value)
            for pair in endpoints_by_role.values()
            for value in pair[:2]
        }
        for role in roles:
            source_lane = source_lanes[role]
            target_lane = target_lanes[
                target_role_for_source[role]
            ]
            (
                source_position,
                target_position,
                source_facing,
                target_facing,
            ) = endpoints_by_role[role]
            material_name = str(
                source_lane[0].metadata.get(
                    "material_item",
                    source_lane[0].metadata.get("material_name", ""),
                )
            )
            source_port = BlueprintPort(
                f"{grid_id}:row:{row_index:02d}:{role}:through",
                "item",
                "output",
                source_position,
                source_facing,
                900,
                material_name,
            )
            target_port = BlueprintPort(
                f"{grid_id}:row:{row_index + 1:02d}:{role}:merge",
                "item",
                "input",
                target_position,
                target_facing,
                900,
                material_name,
            )
            route_id = (
                f"{grid_id}:internal:{row_index:02d}:"
                f"{_safe_id(role)}"
            )
            route = emit_port_connection(
                route_id,
                source_port,
                target_port,
                entity_name=source_lane[0].name,
                entity_type=(
                    source_lane[0].entity_type or "transport-belt"
                ),
                item_name=str(
                    source_lane[0].metadata.get(
                        "item",
                        source_lane[0].name,
                    )
                ),
                blocked_tiles=(
                    blocked
                    | (
                        {
                            _tile(port.position)
                            for port in row_values[-1].ports
                            if port.material_kind == "item"
                            and port.direction == "output"
                        }
                        if role == "output-belt"
                        else set()
                    )
                    | (
                        reserved_endpoints
                        - {
                            _tile(source_position),
                            _tile(target_position),
                        }
                    )
                ),
                allow_underground=_underground_belts_available(
                    catalog
                ),
                enforce_port_facing=False,
                capability_fingerprint=capability_fingerprint,
            )
            route_values.append(route)
            blocked.update(
                _tile(value.position) for value in route.entities
            )
            route_contracts.append(
                {
                    "id": route_id,
                    "kind": "internal-row",
                    "role": role,
                    "source_row": row_index,
                    "target_row": row_index + 1,
                    "entity_ids": [
                        value.id for value in route.entities
                    ],
                    "tile_count": len(route.entities),
                }
            )

    return route_values, route_contracts, power_entities


def _assemble_machine_grid_ir(
    grid_id: str,
    template_id: str,
    count: int,
    row_values: list[BlueprintIR],
    route_values: list[BlueprintIR],
    power_entities: tuple[BlueprintEntity, ...],
    *,
    connect_output_rows: bool,
    capability_fingerprint: str,
) -> BlueprintIR:

    entities = tuple(
        sorted(
            (
                *tuple(
                    entity
                    for value in (*row_values, *route_values)
                    for entity in value.entities
                ),
                *power_entities,
            ),
            key=lambda value: value.id,
        )
    )
    ports: list[BlueprintPort] = []
    for index, row in enumerate(row_values):
        for port in row.ports:
            if port.material_kind == "power":
                ports.append(port)
            elif port.direction == "input" and index == 0:
                ports.append(port)
            elif port.direction == "output" and (
                not connect_output_rows
                or index == len(row_values) - 1
            ):
                ports.append(port)
            elif port.direction == "bidirectional" and index in {
                0,
                len(row_values) - 1,
            }:
                ports.append(port)
    local = BlueprintIR(
        label=grid_id,
        description=(
            f"Parametric {count}-machine compact grid from {template_id}."
        ),
        entities=entities,
        ports=tuple(sorted(ports, key=lambda value: value.id)),
        capability_fingerprint=capability_fingerprint,
    )
    return local


def _transform_machine_grid(
    local: BlueprintIR,
    instances: list[GeometryTemplateInstance],
    position: Position,
    rotation: int,
    catalog: PrototypeCatalog,
    route_contracts: list[dict[str, object]],
) -> tuple[
    tuple[GeometryTemplateInstance, ...],
    BlueprintIR,
    tuple[dict[str, object], ...],
]:
    turns = int(rotation) % 4
    result = local.transformed(
        translation=position,
        quarter_turns=turns,
    )
    result.validate(catalog).require()
    transformed_instances: list[GeometryTemplateInstance] = []
    for instance in instances:
        offset = _rotate_offset(instance.position, turns)
        transformed_bounds = _rotate_bounds(
            instance.bounds,
            turns,
            position,
        )
        transformed_instances.append(
            GeometryTemplateInstance(
                id=instance.id,
                template_id=instance.template_id,
                template_version=instance.template_version,
                template_fingerprint=instance.template_fingerprint,
                block_id=instance.block_id,
                position=Position(
                    position.x + offset.x,
                    position.y + offset.y,
                ),
                rotation=(instance.rotation + turns) % 4,
                port_bindings=instance.port_bindings,
                bounds=transformed_bounds,
            )
        )
    return (
        tuple(transformed_instances),
        result,
        tuple(route_contracts),
    )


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
    allow_underground: bool = False,
    underground_entity_name: str = "underground-belt",
    underground_max_span: int = 5,
    tunnel_occupancy: set[tuple[int, int, int]] | None = None,
    endpoint_occupancy: set[tuple[int, int, int]] | None = None,
    enforce_port_facing: bool = True,
    strict_source_facing: bool = True,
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
    source_phase = (
        source.position.x - math.floor(source.position.x),
        source.position.y - math.floor(source.position.y),
    )
    target_phase = (
        target.position.x - math.floor(target.position.x),
        target.position.y - math.floor(target.position.y),
    )
    if any(
        abs(left - right) > 1e-6
        for left, right in zip(source_phase, target_phase)
    ):
        raise GeometryTemplateError(
            f"route {route_id} connects incompatible tile phases"
        )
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
    blocked = set(blocked_tiles)
    if enforce_port_facing and source.material_kind == "item":
        source_offset = _direction_offset(source.facing)
        target_offset = _direction_offset(target.facing)
        if source_offset is None or target_offset is None:
            raise GeometryTemplateError(
                f"route {route_id} requires cardinal item port facings"
            )
        source_offsets = (
            {source_offset}
            if strict_source_facing
            else {
                offset
                for offset in ((0, -1), (1, 0), (0, 1), (-1, 0))
                if offset != (-source_offset[0], -source_offset[1])
            }
        )
        target_approach = (
            goal[0] + target_offset[0],
            goal[1] + target_offset[1],
        )
        blocked.update(
            (start[0] + offset[0], start[1] + offset[1])
            for offset in ((0, -1), (1, 0), (0, 1), (-1, 0))
            if offset not in source_offsets
        )
        blocked.update(
            (goal[0] + offset[0], goal[1] + offset[1])
            for offset in ((0, -1), (1, 0), (0, 1), (-1, 0))
            if (
                goal[0] + offset[0],
                goal[1] + offset[1],
            )
            != target_approach
        )
    path = _bounded_astar(
        start,
        goal,
        blocked,
        maximum_tiles=limit,
        node_limit=max(1, int(node_limit)),
    )
    underground_route = None
    if not path and allow_underground and source.material_kind == "item":
        route_endpoint_occupancy = set(endpoint_occupancy or ())
        if enforce_port_facing:
            route_endpoint_occupancy.update(
                {
                    (start[0], start[1], 0),
                    (start[0], start[1], 1),
                    (goal[0], goal[1], 0),
                    (goal[0], goal[1], 1),
                }
            )
        underground_route = _bounded_path_with_underground(
            source.position,
            target.position,
            blocked,
            limit,
            max_span=max(2, int(underground_max_span)),
            tunnel_occupancy=tunnel_occupancy,
            endpoint_occupancy=route_endpoint_occupancy,
        )
    if not path and underground_route is None:
        raise GeometryTemplateError(
            f"route {route_id} has no path within {limit} tiles and "
            f"{node_limit} expanded nodes"
        )
    material_name = source.material_name or target.material_name
    entities: list[BlueprintEntity] = []
    steps = (
        tuple(underground_route.steps)
        if underground_route is not None
        else ()
    )
    route_tiles = (
        tuple(_tile(step.position) for step in steps)
        if steps
        else path
    )
    for index, tile in enumerate(route_tiles):
        direction = 0
        if source.material_kind == "item":
            step_direction = (
                steps[index].direction if steps else None
            )
            if step_direction is not None:
                direction = int(step_direction)
            elif index + 1 < len(route_tiles):
                direction = _direction_between(
                    tile,
                    route_tiles[index + 1],
                )
            else:
                direction = (target.facing + 8) % 16
        step_entity = (
            steps[index].entity if steps else entity_name
        )
        belt_to_ground_type = (
            steps[index].belt_to_ground_type if steps else ""
        )
        entities.append(
            BlueprintEntity(
                id=f"{route_id}:segment:{index:04d}",
                name=(
                    underground_entity_name
                    if step_entity == "underground-belt"
                    else entity_name
                ),
                position=Position(
                    tile[0] + source_phase[0],
                    tile[1] + source_phase[1],
                ),
                direction=direction,
                entity_type=entity_type,
                belt_to_ground_type=belt_to_ground_type,
                metadata={
                    "item": (
                        underground_entity_name
                        if step_entity == "underground-belt"
                        else item_name or entity_name
                    ),
                    "flow_id": route_id,
                    "material_kind": source.material_kind,
                    "material_name": material_name,
                    "template_role": "inter-port-route",
                    "route_index": index,
                    "underground": bool(belt_to_ground_type),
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
    if enforce_port_facing and source.material_kind == "item" and entities:
        if entities[0].name == underground_entity_name:
            raise GeometryTemplateError(
                f"route {route_id} starts with an underground endpoint"
            )
        if strict_source_facing and (
            entities[0].direction % 16 != source.facing % 16
        ):
            raise GeometryTemplateError(
                f"route {route_id} leaves its source against the port facing"
            )
        if entities[0].direction % 16 == (source.facing + 8) % 16:
            raise GeometryTemplateError(
                f"route {route_id} doubles back into its source port"
            )
        target_direction = (target.facing + 8) % 16
        if entities[-1].name == underground_entity_name:
            raise GeometryTemplateError(
                f"route {route_id} ends with an underground endpoint"
            )
        if entities[-1].direction % 16 != target_direction:
            raise GeometryTemplateError(
                f"route {route_id} enters its target against the port facing"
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
    if start in blocked or goal in blocked:
        return ()
    initial_distance = _manhattan(start, goal)
    queue: list[tuple[int, int, int, int, int]] = [
        (initial_distance, initial_distance, 0, start[1], start[0])
    ]
    cost = {start: 0}
    previous: dict[tuple[int, int], tuple[int, int]] = {}
    expanded = 0
    while queue and expanded < node_limit:
        _priority, _remaining, current_cost, y, x = heapq.heappop(
            queue
        )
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
                    _manhattan(candidate, goal),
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
    return math.floor(position.x), math.floor(position.y)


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


def _belt_lanes_by_role(
    ir: BlueprintIR,
) -> dict[str, list[BlueprintEntity]]:
    result: dict[str, list[BlueprintEntity]] = {}
    for entity in ir.entities:
        role = str(entity.metadata.get("template_role", ""))
        if "-belt" not in role:
            continue
        result.setdefault(role, []).append(entity)
    for values in result.values():
        values.sort(
            key=lambda value: (
                value.position.y,
                value.position.x,
                value.id,
            )
        )
    return result


def _bridge_row_power(
    grid_id: str,
    rows: list[BlueprintIR],
    catalog: PrototypeCatalog,
    *,
    block_id: str,
) -> tuple[BlueprintEntity, ...]:
    anchors: list[BlueprintEntity] = []
    for row in rows:
        poles = [
            value
            for value in row.entities
            if value.metadata.get("template_role") == "power"
        ]
        if poles:
            anchors.append(
                min(
                    poles,
                    key=lambda value: (
                        value.position.x,
                        value.position.y,
                        value.id,
                    ),
                )
            )
    if len(anchors) < 2:
        return ()
    result: list[BlueprintEntity] = []
    occupied = _occupied_tiles(
        entity for row in rows for entity in row.entities
    )
    for pair_index, (source, target) in enumerate(
        zip(anchors, anchors[1:])
    ):
        prototype = catalog.entities.get(source.name)
        wire_distance = float(
            getattr(prototype, "max_wire_distance", 0) or 9
        )
        spacing = max(1.0, wire_distance - 0.5)
        distance = math.hypot(
            target.position.x - source.position.x,
            target.position.y - source.position.y,
        )
        segments = max(1, math.ceil(distance / spacing))
        for segment in range(1, segments):
            position = Position(
                round(
                    source.position.x
                    + (
                        target.position.x - source.position.x
                    )
                    * segment
                    / segments
                ),
                round(
                    source.position.y
                    + (
                        target.position.y - source.position.y
                    )
                    * segment
                    / segments
                ),
            )
            if _tile(position) in occupied:
                continue
            occupied.add(_tile(position))
            result.append(
                BlueprintEntity(
                    id=(
                        f"{grid_id}:row-power:{pair_index:02d}:"
                        f"{segment:02d}"
                    ),
                    name=source.name,
                    position=position,
                    entity_type=(
                        source.entity_type or "electric-pole"
                    ),
                    width=source.width,
                    height=source.height,
                    metadata={
                        **source.metadata,
                        "block_id": block_id,
                        "template_role": "power-chain",
                        "row_power_bridge": True,
                    },
                )
            )
    return tuple(result)


def _augment_cell_inserters(
    ir: BlueprintIR,
    catalog: PrototypeCatalog,
    desired_counts: dict[str, int],
) -> BlueprintIR:
    machines = [
        value
        for value in ir.entities
        if value.metadata.get("template_role") == "machine"
    ]
    if len(machines) != 1:
        raise GeometryTemplateError(
            f"cell {ir.label} must contain one machine before "
            "inserter expansion"
        )
    machine = machines[0]
    entities = list(ir.entities)
    occupied = {
        (float(value.position.x), float(value.position.y))
        for value in entities
    }
    for role, desired in sorted(desired_counts.items()):
        matching = [
            value
            for value in entities
            if value.metadata.get("template_role") == role
        ]
        target_count = max(1, int(desired))
        if len(matching) >= target_count:
            continue
        if len(matching) != 1:
            raise GeometryTemplateError(
                f"cell {ir.label} cannot expand missing or ambiguous "
                f"inserter role {role}"
            )
        source = matching[0]
        candidates = _edge_inserter_positions(machine, source)
        for position in candidates:
            if len(matching) >= target_count:
                break
            key = (float(position.x), float(position.y))
            if key in occupied:
                continue
            occupied.add(key)
            clone_index = len(matching) + 1
            clone = BlueprintEntity(
                id=f"{source.id}:parallel:{clone_index}",
                name=source.name,
                position=position,
                direction=source.direction,
                entity_type=source.entity_type,
                width=source.width,
                height=source.height,
                metadata={
                    **source.metadata,
                    "item": _placement_item(catalog, source.name),
                    "parallel_inserter": clone_index,
                },
            )
            entities.append(clone)
            matching.append(clone)
        if len(matching) < target_count:
            raise GeometryTemplateError(
                f"cell {ir.label} role {role} needs {target_count} "
                f"inserters but only {len(matching)} fit"
            )
    result = BlueprintIR(
        label=ir.label,
        description=ir.description,
        entities=tuple(entities),
        tiles=ir.tiles,
        wires=ir.wires,
        ports=ir.ports,
        capability_fingerprint=ir.capability_fingerprint,
    )
    result.validate(catalog).require()
    return result


def _edge_inserter_positions(
    machine: BlueprintEntity,
    source: BlueprintEntity,
) -> tuple[Position, ...]:
    if source.position.y < machine.position.y:
        values = (
            Position(machine.position.x - 1, source.position.y),
            Position(machine.position.x, source.position.y),
            Position(machine.position.x + 1, source.position.y),
        )
    elif source.position.y > machine.position.y:
        values = (
            Position(machine.position.x - 1, source.position.y),
            Position(machine.position.x, source.position.y),
            Position(machine.position.x + 1, source.position.y),
        )
    elif source.position.x < machine.position.x:
        values = (
            Position(source.position.x, machine.position.y - 1),
            Position(source.position.x, machine.position.y),
            Position(source.position.x, machine.position.y + 1),
        )
    else:
        values = (
            Position(source.position.x, machine.position.y - 1),
            Position(source.position.x, machine.position.y),
            Position(source.position.x, machine.position.y + 1),
        )
    return tuple(
        sorted(
            values,
            key=lambda value: (
                abs(value.x - source.position.x)
                + abs(value.y - source.position.y),
                value.y,
                value.x,
            ),
        )
    )


def _port_id_for_role(role: str) -> str:
    if role.startswith("input-belt-"):
        return "input-" + role.rsplit("-", 1)[-1]
    if role == "output-belt":
        return "output"
    return role


def _internal_lane_route_key(role: str) -> tuple[int, int, str]:
    if role.startswith("input-belt-"):
        try:
            number = int(role.rsplit("-", 1)[-1])
        except ValueError:
            number = 0
        return (0, -number, role)
    if role == "output-belt":
        return (1, 0, role)
    return (2, 0, role)


def _underground_belts_available(catalog: PrototypeCatalog) -> bool:
    if not catalog.strict_entities:
        return True
    entity = catalog.entities.get("underground-belt")
    return bool(
        entity is not None
        and entity.available
        and "underground-belt" in catalog.items
    )


def _safe_id(value: str) -> str:
    return "".join(
        character if character.isalnum() or character == "-" else "-"
        for character in value
    ).strip("-")


def _occupied_tiles(
    entities: Iterable[BlueprintEntity],
) -> set[tuple[int, int]]:
    result: set[tuple[int, int]] = set()
    for entity in entities:
        bounds = entity.bounds
        left = math.ceil(bounds.left)
        right = math.floor(bounds.right - 1e-9)
        top = math.ceil(bounds.top)
        bottom = math.floor(bounds.bottom - 1e-9)
        for x in range(left, right + 1):
            for y in range(top, bottom + 1):
                result.add((x, y))
    return result


def _rotate_bounds(
    bounds: dict[str, float],
    turns: int,
    translation: Position,
) -> dict[str, float]:
    corners = (
        Position(bounds["left"], bounds["top"]),
        Position(bounds["right"], bounds["top"]),
        Position(bounds["right"], bounds["bottom"]),
        Position(bounds["left"], bounds["bottom"]),
    )
    rotated = [_rotate_offset(value, turns) for value in corners]
    return {
        "left": min(value.x for value in rotated) + translation.x,
        "top": min(value.y for value in rotated) + translation.y,
        "right": max(value.x for value in rotated) + translation.x,
        "bottom": max(value.y for value in rotated) + translation.y,
    }


occupied_tiles = _occupied_tiles
underground_belts_available = _underground_belts_available
