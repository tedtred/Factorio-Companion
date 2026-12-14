from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from factorio_companion.blueprint_ir import BlueprintEntity, BlueprintIR, BlueprintPort
from factorio_companion.compact_layout import CompactLayoutError
from factorio_companion.geometry_emitters import (
    occupied_tiles,
    underground_belts_available,
)
from factorio_companion.models import Position
from factorio_companion.planning.catalog import (
    PrototypeCatalog,
)

from .contracts import (
    direction_vector,
    fluid_port_service_tiles,
    incompatible_belt_exit_tiles,
    offset,
    position_tile,
    vector_direction,
)
from .site_routing import (
    entity_item,
    register_underground_occupancy,
    route_endpoint_merge,
)
from .types import SolidLogistics


def decorate_solid_block(
    ir: BlueprintIR,
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    *,
    output_rate: float,
    has_downstream: bool,
    logistics: SolidLogistics,
    minimum_output_buffers: int = 1,
) -> BlueprintIR:
    entities = list(ir.entities)
    ports = list(ir.ports)
    output_ports = _product_output_ports(ports, product)
    if not output_ports:
        raise CompactLayoutError(
            f"block {block_id} has no typed output port for {product}"
        )
    output = output_ports[0]
    if has_downstream:
        ports.remove(output)
    else:
        output_port_ids = {value.id for value in output_ports}
        ports = [value for value in ports if value.id not in output_port_ids]
    buffers = _output_buffers(entities)
    if buffers and not has_downstream:
        if _product_belts(entities, product, logistics):
            entities = _without_template_output_buffers(entities, buffers)
            buffers = []
        else:
            # A template that delivers straight into a chest has no output
            # belt to collect from, so its own chests are the final storage.
            if len(buffers) < max(1, int(minimum_output_buffers)):
                raise CompactLayoutError(
                    f"block {block_id} needs {minimum_output_buffers} output "
                    f"buffers but its template provides {len(buffers)}"
                )
            buffer_ids = {value.id for value in buffers}
            entities = [
                replace(
                    value,
                    metadata={**value.metadata, "buffer_item": product},
                )
                if value.id in buffer_ids
                else value
                for value in entities
            ]
            buffers = _output_buffers(entities)
    direct_source = has_downstream and not buffers
    if direct_source:
        ports.append(
            BlueprintPort(
                f"{block_id}:source:{product}",
                "item",
                "output",
                output.position,
                output.facing,
                900,
                product,
            )
        )
    buffer = buffers[0] if buffers else None
    if not direct_source and buffer is None:
        generated = _build_managed_output_buffers(
            entities,
            ports,
            output_ports,
            catalog,
            block_id,
            product,
            output_rate,
            minimum_output_buffers,
            logistics,
        )
        entities.extend(generated)
        buffer = _output_buffers(generated)[0]
    if has_downstream and not direct_source:
        assert buffer is not None
        source_entities, source = _downstream_source(
            ir,
            catalog,
            block_id,
            product,
            output,
            tuple(buffers),
            buffer,
            logistics,
        )
        entities.extend(source_entities)
        ports.append(source)
    ports.extend(_through_ports(entities, ports, block_id))
    result = BlueprintIR(
        label=ir.label,
        description=ir.description,
        entities=tuple(entities),
        tiles=ir.tiles,
        wires=ir.wires,
        ports=tuple(ports),
        capability_fingerprint=ir.capability_fingerprint,
    )
    result.validate(catalog).require()
    return result


def _product_output_ports(
    ports: Iterable[BlueprintPort], product: str
) -> list[BlueprintPort]:
    result = [
        value
        for value in ports
        if value.material_kind == "item"
        and value.direction == "output"
        and value.material_name == product
    ]
    result.sort(key=lambda value: value.id)
    return result


def _output_buffers(
    entities: Iterable[BlueprintEntity],
) -> list[BlueprintEntity]:
    return [
        value
        for value in entities
        if value.metadata.get("template_role") == "output-buffer"
    ]


def _without_template_output_buffers(
    entities: list[BlueprintEntity],
    buffers: list[BlueprintEntity],
) -> list[BlueprintEntity]:
    buffer_ids = {value.id for value in buffers}
    collector_ids = {
        dependency
        for value in buffers
        for dependency in value.metadata.get("depends_on", ())
        if any(
            entity.id == dependency
            and entity.metadata.get("template_role") == "managed-output-inserter"
            for entity in entities
        )
    }
    return [value for value in entities if value.id not in buffer_ids | collector_ids]


def _build_managed_output_buffers(
    entities: list[BlueprintEntity],
    ports: list[BlueprintPort],
    output_ports: list[BlueprintPort],
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    output_rate: float,
    minimum_output_buffers: int,
    logistics: SolidLogistics,
) -> tuple[BlueprintEntity, ...]:
    existing_belts = _product_belts(entities, product, logistics)
    if not existing_belts:
        raise CompactLayoutError(
            f"block {block_id} has no output belt for managed storage"
        )
    occupied = occupied_tiles(entities)
    occupied.update(fluid_port_service_tiles(ports))
    collector_count = max(
        max(1, int(minimum_output_buffers)),
        len(output_ports),
        math.ceil(max(0.0, output_rate) / logistics.inserter_capacity_per_minute),
    )
    lanes = _output_belt_lanes(existing_belts, output_ports, block_id)
    candidates = [
        (lane_port, lane[index])
        for index in range(max(len(lane) for _, lane in lanes))
        for lane_port, lane in lanes
        if index < len(lane)
    ]
    collectors = _select_output_collectors(candidates, occupied, collector_count)
    if len(collectors) < collector_count:
        raise CompactLayoutError(
            f"block {block_id} needs {collector_count} output collectors "
            f"but its template has room for only {len(collectors)}"
        )
    generated: list[BlueprintEntity] = []
    for index, (belt, direction, inserter_position, chest_position) in enumerate(
        collectors, 1
    ):
        inserter = BlueprintEntity(
            f"{block_id}:managed-output:{index:02d}:inserter",
            logistics.inserter_name,
            inserter_position,
            (direction + 8) % 16,
            entity_type="inserter",
            metadata={
                "item": entity_item(catalog, logistics.inserter_name),
                "block_id": block_id,
                "template_role": "managed-output-inserter",
                "depends_on": [belt.id],
            },
        )
        buffer = BlueprintEntity(
            f"{block_id}:managed-output:{index:02d}:chest",
            logistics.chest_name,
            chest_position,
            entity_type="container",
            metadata={
                "item": entity_item(catalog, logistics.chest_name),
                "block_id": block_id,
                "template_role": "output-buffer",
                "buffer_item": product,
                "external_service_margin": len(output_ports) > 1,
                "depends_on": [inserter.id],
            },
        )
        generated.extend((inserter, buffer))
    return tuple(generated)


def _product_belts(
    entities: Iterable[BlueprintEntity],
    product: str,
    logistics: SolidLogistics,
) -> list[BlueprintEntity]:
    return [
        value
        for value in entities
        if value.name == logistics.belt_name
        and (
            value.metadata.get("material_item") == product
            or value.metadata.get("material_name") == product
        )
    ]


def _output_belt_lanes(
    belts: list[BlueprintEntity],
    output_ports: list[BlueprintPort],
    block_id: str,
) -> list[tuple[BlueprintPort, tuple[BlueprintEntity, ...]]]:
    result = []
    for lane_port in output_ports:
        vector = direction_vector(lane_port.facing)
        terminal = offset(lane_port.position, vector, -1)
        lane = tuple(
            sorted(
                (
                    value
                    for value in belts
                    if value.direction == lane_port.facing
                    and (value.position.x - terminal.x) * vector[1]
                    - (value.position.y - terminal.y) * vector[0]
                    == 0
                ),
                key=lambda value: (
                    -(value.position.x * vector[0] + value.position.y * vector[1]),
                    value.id,
                ),
            )
        )
        if not lane:
            raise CompactLayoutError(
                f"block {block_id} output {lane_port.id} has no matching belt lane"
            )
        result.append((lane_port, lane))
    return result


def _select_output_collectors(
    candidates: list[tuple[BlueprintPort, BlueprintEntity]],
    occupied: set[tuple[int, int]],
    count: int,
) -> list[tuple[BlueprintEntity, int, Position, Position]]:
    collectors = []
    for lane_port, belt in candidates:
        for direction in ((lane_port.facing - 4) % 16, (lane_port.facing + 4) % 16):
            vector = direction_vector(direction)
            inserter = offset(belt.position, vector, 1)
            chest = offset(belt.position, vector, 2)
            candidate_tiles = {position_tile(inserter), position_tile(chest)}
            service_tiles = {
                position_tile(offset(chest, vector, distance))
                for distance in range(1, 7)
            }
            if not (candidate_tiles | service_tiles).isdisjoint(occupied):
                continue
            collectors.append((belt, direction, inserter, chest))
            occupied.update(candidate_tiles | service_tiles)
            break
        if len(collectors) >= count:
            break
    return collectors


def _downstream_source(
    ir: BlueprintIR,
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    output: BlueprintPort,
    buffers: tuple[BlueprintEntity, ...],
    buffer: BlueprintEntity,
    logistics: SolidLogistics,
) -> tuple[tuple[BlueprintEntity, ...], BlueprintPort]:
    if len(buffers) > 1:
        return emit_buffer_source_network(
            ir, catalog, block_id, product, output, buffers, logistics
        )
    vector = direction_vector(output.facing)
    inserter = BlueprintEntity(
        f"{block_id}:source:inserter",
        logistics.inserter_name,
        offset(buffer.position, vector, 1),
        (output.facing + 8) % 16,
        entity_type="inserter",
        metadata={
            "item": entity_item(catalog, logistics.inserter_name),
            "filter_item": product,
            "block_id": block_id,
            "template_role": "source-egress-inserter",
            "depends_on": [buffer.id],
        },
    )
    belt = BlueprintEntity(
        f"{block_id}:source:belt",
        "transport-belt",
        offset(buffer.position, vector, 2),
        output.facing,
        entity_type="transport-belt",
        metadata={
            "item": "transport-belt",
            "material_item": product,
            "block_id": block_id,
            "template_role": "source-egress-belt",
            "depends_on": [inserter.id],
        },
    )
    port = BlueprintPort(
        f"{block_id}:source:{product}",
        "item",
        "output",
        offset(buffer.position, vector, 3),
        output.facing,
        900,
        product,
    )
    return (inserter, belt), port


def _through_ports(
    entities: list[BlueprintEntity],
    ports: list[BlueprintPort],
    block_id: str,
) -> tuple[BlueprintPort, ...]:
    items = sorted(
        {
            value.material_name
            for value in ports
            if value.material_kind == "item"
            and value.direction == "input"
            and value.material_name
        }
    )
    result = []
    for item in items:
        lane = [
            value
            for value in entities
            if value.metadata.get("material_item") == item
            and str(value.metadata.get("template_role", "")).startswith("input-belt-")
        ]
        if not lane:
            raise CompactLayoutError(f"block {block_id} has no input lane for {item}")
        direction = lane[0].direction
        vector = direction_vector(direction)
        final = max(
            lane,
            key=lambda value: (
                value.position.x * vector[0] + value.position.y * vector[1],
                value.id,
            ),
        )
        result.append(
            BlueprintPort(
                f"{block_id}:through:{item}",
                "item",
                "output",
                offset(final.position, vector, 1),
                direction,
                900,
                item,
            )
        )
    return tuple(result)


def emit_buffer_source_network(
    ir: BlueprintIR,
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    output_port: BlueprintPort,
    buffers: tuple[BlueprintEntity, ...],
    logistics: SolidLogistics,
) -> tuple[tuple[BlueprintEntity, ...], BlueprintPort]:
    try:
        return emit_row_buffer_source_network(
            ir,
            catalog,
            block_id,
            product,
            output_port,
            buffers,
            logistics,
        )
    except CompactLayoutError as row_error:
        try:
            return emit_routed_buffer_source_network(
                ir,
                catalog,
                block_id,
                product,
                output_port,
                buffers,
                logistics,
            )
        except CompactLayoutError as route_error:
            raise CompactLayoutError(
                f"block {block_id} cannot collect all output buffers: "
                f"{row_error}; {route_error}"
            ) from route_error


def emit_row_buffer_source_network(
    ir: BlueprintIR,
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    output_port: BlueprintPort,
    buffers: tuple[BlueprintEntity, ...],
    logistics: SolidLogistics,
) -> tuple[tuple[BlueprintEntity, ...], BlueprintPort]:
    """Collect every cell-local output chest onto one typed source port."""
    buffer_outward = _buffer_outward_vectors(ir, buffers, block_id, True)
    grouped, primary_key = _group_output_rows(buffers, buffer_outward, output_port)
    occupied = occupied_tiles(ir.entities)
    occupied.update(incompatible_belt_exit_tiles(ir.entities, product))
    row_networks = []
    terminal_extension = max(1, len(grouped))
    for row_index, (key, row_buffers) in enumerate(sorted(grouped.items()), 1):
        selected = _build_output_row(
            catalog,
            block_id,
            product,
            key,
            tuple(row_buffers),
            row_index,
            primary_key,
            terminal_extension,
            occupied,
            logistics,
        )
        if selected is None:
            raise CompactLayoutError(
                f"block {block_id} output row {row_index} has no clear "
                "collector corridor"
            )
        egresses, belts, port = selected
        row_networks.append((key, egresses, belts, port))
        occupied.update(occupied_tiles((*egresses, *belts)))
    generated, primary_port = _merge_output_rows(
        ir, catalog, block_id, product, row_networks, primary_key, occupied
    )
    combined = BlueprintIR(
        label=f"{block_id} output collector",
        entities=(*ir.entities, *generated),
        capability_fingerprint=ir.capability_fingerprint,
    )
    combined.validate(catalog).require()
    return tuple(generated), primary_port


def _buffer_outward_vectors(
    ir: BlueprintIR,
    buffers: tuple[BlueprintEntity, ...],
    block_id: str,
    adjacent_message: bool,
) -> dict[str, tuple[int, int]]:
    output_inserters = tuple(
        entity
        for entity in ir.entities
        if entity.metadata.get("template_role") == "output-inserter"
    )
    if not output_inserters:
        raise CompactLayoutError(
            f"block {block_id} has output buffers but no output inserters"
        )
    result = {}
    for buffer in buffers:
        inserter = min(
            output_inserters,
            key=lambda value: (
                math.hypot(
                    value.position.x - buffer.position.x,
                    value.position.y - buffer.position.y,
                ),
                value.id,
            ),
        )
        outward = (
            int(round(buffer.position.x - inserter.position.x)),
            int(round(buffer.position.y - inserter.position.y)),
        )
        if outward not in {(0, -1), (1, 0), (0, 1), (-1, 0)}:
            detail = (
                "is not adjacent to its machine-output inserter"
                if adjacent_message
                else "has no cardinal machine-output inserter"
            )
            raise CompactLayoutError(
                f"block {block_id} output buffer {buffer.id} {detail}"
            )
        result[buffer.id] = outward
    return result


def _group_output_rows(
    buffers: tuple[BlueprintEntity, ...],
    outward_by_buffer: dict[str, tuple[int, int]],
    output_port: BlueprintPort,
) -> tuple[dict[tuple[int, float], list[BlueprintEntity]], tuple[int, float]]:
    grouped: dict[tuple[int, float], list[BlueprintEntity]] = defaultdict(list)
    for buffer in buffers:
        outward = outward_by_buffer[buffer.id]
        cross = buffer.position.x * -outward[1] + buffer.position.y * outward[0]
        grouped[(vector_direction(outward), round(cross, 6))].append(buffer)
    primary = min(
        buffers,
        key=lambda value: (
            math.hypot(
                value.position.x - output_port.position.x,
                value.position.y - output_port.position.y,
            ),
            value.id,
        ),
    )
    outward = outward_by_buffer[primary.id]
    cross = primary.position.x * -outward[1] + primary.position.y * outward[0]
    return grouped, (vector_direction(outward), round(cross, 6))


def _build_output_row(
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    key: tuple[int, float],
    row_buffers: tuple[BlueprintEntity, ...],
    row_index: int,
    primary_key: tuple[int, float],
    terminal_extension: int,
    occupied: set[tuple[int, int]],
    logistics: SolidLogistics,
) -> (
    tuple[tuple[BlueprintEntity, ...], tuple[BlueprintEntity, ...], BlueprintPort]
    | None
):
    outward = direction_vector(key[0])
    ordered = tuple(
        sorted(
            row_buffers,
            key=lambda value: (
                value.position.x * outward[0] + value.position.y * outward[1],
                value.id,
            ),
        )
    )
    projections = tuple(
        value.position.x * outward[0] + value.position.y * outward[1]
        for value in ordered
    )
    span_value = max(projections) - min(projections)
    span = int(round(span_value))
    if abs(span - span_value) > 1e-6:
        raise CompactLayoutError(
            f"block {block_id} output buffers do not share a tile grid"
        )
    preferred_side = (outward[1], -outward[0])
    for side in (preferred_side, (-preferred_side[0], -preferred_side[1])):
        route_id = f"{block_id}:source:row:{row_index:02d}"
        first_lane = offset(ordered[0].position, side, 2)
        lane_positions = tuple(
            offset(first_lane, outward, index)
            for index in range(span + terminal_extension + 1)
        )
        source_position = offset(lane_positions[-1], outward, 1)
        inserter_positions = tuple(
            offset(buffer.position, side, 1) for buffer in ordered
        )
        candidate_tiles = {
            position_tile(position)
            for position in (*inserter_positions, *lane_positions)
        }
        if (
            candidate_tiles & occupied
            or position_tile(source_position) in occupied
            or position_tile(source_position) in candidate_tiles
        ):
            continue
        is_primary = key == primary_key
        egresses = _row_egresses(
            catalog,
            block_id,
            product,
            row_index,
            ordered,
            inserter_positions,
            side,
            is_primary,
            logistics,
        )
        dependency_by_tile = {
            position_tile(offset(buffer.position, side, 2)): egress.id
            for buffer, egress in zip(ordered, egresses, strict=False)
        }
        belts: list[BlueprintEntity] = []
        for route_index, position in enumerate(lane_positions):
            dependencies = [belts[-1].id] if route_index else []
            dependency = dependency_by_tile.get(position_tile(position))
            if dependency:
                dependencies.append(dependency)
            belts.append(
                BlueprintEntity(
                    f"{block_id}:source:row:{row_index:02d}:belt:{route_index:04d}",
                    "transport-belt",
                    position,
                    key[0],
                    entity_type="transport-belt",
                    metadata={
                        "item": "transport-belt",
                        "material_item": product,
                        "block_id": block_id,
                        "flow_id": route_id,
                        "template_role": "source-egress-belt",
                        "source_network_route": True,
                        "source_network_primary": is_primary,
                        "source_route_index": route_index,
                        "depends_on": dependencies,
                    },
                )
            )
        port_id = (
            f"{block_id}:source:{product}"
            if is_primary
            else f"{route_id}:merge-source"
        )
        return (
            tuple(egresses),
            tuple(belts),
            BlueprintPort(
                port_id, "item", "output", source_position, key[0], 900, product
            ),
        )
    return None


def _row_egresses(
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    row_index: int,
    buffers: tuple[BlueprintEntity, ...],
    positions: tuple[Position, ...],
    side: tuple[int, int],
    is_primary: bool,
    logistics: SolidLogistics,
) -> tuple[BlueprintEntity, ...]:
    return tuple(
        BlueprintEntity(
            f"{block_id}:source:row:{row_index:02d}:inserter:{index:03d}",
            logistics.inserter_name,
            position,
            vector_direction((-side[0], -side[1])),
            entity_type="inserter",
            metadata={
                "item": entity_item(catalog, logistics.inserter_name),
                "filter_item": product,
                "block_id": block_id,
                "template_role": "source-egress-inserter",
                "source_network_primary": is_primary,
                "depends_on": [buffer.id],
            },
        )
        for index, (buffer, position) in enumerate(
            zip(buffers, positions, strict=False),
            1,
        )
    )


def _merge_output_rows(
    ir: BlueprintIR,
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    row_networks: list[
        tuple[
            tuple[int, float],
            tuple[BlueprintEntity, ...],
            tuple[BlueprintEntity, ...],
            BlueprintPort,
        ]
    ],
    primary_key: tuple[int, float],
    occupied: set[tuple[int, int]],
) -> tuple[list[BlueprintEntity], BlueprintPort]:
    primary = next(value for value in row_networks if value[0] == primary_key)
    primary_port = primary[3]
    generated = [
        entity
        for _key, egresses, belts, _port in row_networks
        for entity in (*egresses, *belts)
    ]
    tunnel_occupancy: set[tuple[int, int, int]] = set()
    endpoint_occupancy: set[tuple[int, int, int]] = set()
    register_underground_occupancy(ir.entities, tunnel_occupancy, endpoint_occupancy)
    reserved_ports = {
        position_tile(port.position) for _key, _egresses, _belts, port in row_networks
    }
    primary_route = BlueprintIR(
        label=f"{block_id} primary output collector",
        entities=primary[2],
        capability_fingerprint=ir.capability_fingerprint,
    )
    secondary_rows = tuple(value for value in row_networks if value[0] != primary_key)
    for index, (_key, _egresses, belts, source) in enumerate(secondary_rows, 1):
        branch, _ = route_endpoint_merge(
            f"{block_id}:source:row-merge:{index:02d}",
            source,
            primary_route,
            (occupied | reserved_ports) - {position_tile(source.position)},
            underground_belts_available(catalog),
            tunnel_occupancy,
            endpoint_occupancy,
            ir.capability_fingerprint,
            False,
        )
        annotated = _annotate_source_branch(
            branch.entities, belts[-1].id, product, block_id
        )
        generated.extend(annotated)
        register_underground_occupancy(annotated, tunnel_occupancy, endpoint_occupancy)
        occupied.update(occupied_tiles(annotated))
        reserved_ports.discard(position_tile(source.position))
    return generated, primary_port


def _annotate_source_branch(
    entities: Iterable[BlueprintEntity],
    previous_id: str,
    product: str,
    block_id: str,
) -> tuple[BlueprintEntity, ...]:
    result = []
    for entity in sorted(
        entities,
        key=lambda value: (int(value.metadata.get("route_index", 0)), value.id),
    ):
        annotated = replace(
            entity,
            metadata={
                **entity.metadata,
                "material_item": product,
                "block_id": block_id,
                "source_network_route": True,
                "source_network_primary": False,
                "depends_on": [previous_id],
            },
        )
        result.append(annotated)
        previous_id = annotated.id
    return tuple(result)


def emit_routed_buffer_source_network(
    ir: BlueprintIR,
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    output_port: BlueprintPort,
    buffers: tuple[BlueprintEntity, ...],
    logistics: SolidLogistics,
) -> tuple[tuple[BlueprintEntity, ...], BlueprintPort]:
    outward_by_buffer = _buffer_outward_vectors(ir, buffers, block_id, False)
    primary_buffer = min(
        buffers,
        key=lambda value: (
            math.hypot(
                value.position.x - output_port.position.x,
                value.position.y - output_port.position.y,
            ),
            value.id,
        ),
    )
    occupied = occupied_tiles(ir.entities)
    occupied.update(incompatible_belt_exit_tiles(ir.entities, product))
    primary_geometry = _build_primary_output_trunk(
        catalog,
        block_id,
        product,
        output_port,
        primary_buffer,
        outward_by_buffer[primary_buffer.id],
        len(buffers),
        occupied,
        logistics,
    )
    if primary_geometry is None:
        raise CompactLayoutError(
            f"block {block_id} primary output buffer has no clear egress"
        )

    primary_egress, primary_belts, primary_port = primary_geometry
    generated: list[BlueprintEntity] = [
        primary_egress,
        *primary_belts,
    ]
    occupied.update(occupied_tiles(generated))
    primary_route = BlueprintIR(
        label=f"{block_id} output trunk",
        entities=primary_belts,
        capability_fingerprint=ir.capability_fingerprint,
    )
    tunnel_occupancy: set[tuple[int, int, int]] = set()
    endpoint_occupancy: set[tuple[int, int, int]] = set()
    register_underground_occupancy(
        ir.entities,
        tunnel_occupancy,
        endpoint_occupancy,
    )
    errors: list[str] = []
    secondary_buffers = tuple(
        sorted(
            (value for value in buffers if value.id != primary_buffer.id),
            key=lambda value: value.id,
        )
    )
    primary_side_tiles = _primary_side_tiles(primary_belts)
    for buffer_index, buffer in enumerate(secondary_buffers, 1):
        selected = _connect_secondary_output_buffer(
            ir,
            catalog,
            block_id,
            product,
            buffer_index,
            buffer,
            outward_by_buffer[buffer.id],
            primary_route,
            primary_port,
            primary_side_tiles,
            occupied,
            tunnel_occupancy,
            endpoint_occupancy,
            errors,
            logistics,
        )
        if selected is None:
            raise CompactLayoutError(
                f"block {block_id} output buffer {buffer.id} cannot reach "
                "the shared source trunk: " + "; ".join(errors[-3:])
            )
        egress, stub, branch_entities = selected
        generated.extend((egress, stub, *branch_entities))
        register_underground_occupancy(
            branch_entities,
            tunnel_occupancy,
            endpoint_occupancy,
        )
        occupied.update(occupied_tiles((egress, stub, *branch_entities)))

    combined = BlueprintIR(
        label=f"{block_id} routed output collector",
        entities=(*ir.entities, *generated),
        capability_fingerprint=ir.capability_fingerprint,
    )
    combined.validate(catalog).require()
    return tuple(generated), primary_port


def _build_primary_output_trunk(
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    output_port: BlueprintPort,
    primary_buffer: BlueprintEntity,
    primary_outward: tuple[int, int],
    buffer_count: int,
    occupied: set[tuple[int, int]],
    logistics: SolidLogistics,
) -> tuple[BlueprintEntity, tuple[BlueprintEntity, ...], BlueprintPort] | None:
    output_outward = direction_vector(output_port.facing)
    directions = tuple(
        dict.fromkeys(
            (
                output_outward,
                primary_outward,
                (primary_outward[1], -primary_outward[0]),
                (-primary_outward[1], primary_outward[0]),
                (-primary_outward[0], -primary_outward[1]),
            )
        )
    )
    trunk_length = max(2, math.ceil((buffer_count - 1) / 2) + 1)
    for outward in directions:
        inserter_position = offset(primary_buffer.position, outward, 1)
        belt_positions = tuple(
            offset(primary_buffer.position, outward, distance)
            for distance in range(2, 2 + trunk_length)
        )
        source_position = offset(primary_buffer.position, outward, 2 + trunk_length)
        candidate_tiles = {
            position_tile(position) for position in (inserter_position, *belt_positions)
        }
        if (
            candidate_tiles & occupied
            or position_tile(source_position) in occupied
            or position_tile(source_position) in candidate_tiles
        ):
            continue
        direction = vector_direction(outward)
        egress = BlueprintEntity(
            f"{block_id}:source:inserter",
            logistics.inserter_name,
            inserter_position,
            (direction + 8) % 16,
            entity_type="inserter",
            metadata={
                "item": entity_item(catalog, logistics.inserter_name),
                "filter_item": product,
                "block_id": block_id,
                "template_role": "source-egress-inserter",
                "source_network_primary": True,
                "depends_on": [primary_buffer.id],
            },
        )
        trunk = []
        for index, position in enumerate(belt_positions):
            trunk.append(
                BlueprintEntity(
                    f"{block_id}:source:belt"
                    if index == 0
                    else f"{block_id}:source:trunk:{index:03d}",
                    "transport-belt",
                    position,
                    direction,
                    entity_type="transport-belt",
                    metadata={
                        "item": "transport-belt",
                        "material_item": product,
                        "block_id": block_id,
                        "flow_id": f"{block_id}:source:trunk",
                        "template_role": "source-egress-belt",
                        "source_network_route": True,
                        "source_network_primary": True,
                        "source_route_index": index,
                        "depends_on": [egress.id if index == 0 else trunk[-1].id],
                    },
                )
            )
        port = BlueprintPort(
            f"{block_id}:source:{product}",
            "item",
            "output",
            source_position,
            direction,
            900,
            product,
        )
        return egress, tuple(trunk), port
    return None


def _primary_side_tiles(
    belts: tuple[BlueprintEntity, ...],
) -> tuple[tuple[int, int], ...]:
    return tuple(
        (
            position_tile(belt.position)[0] + side[0],
            position_tile(belt.position)[1] + side[1],
        )
        for belt in belts
        for vector in (direction_vector(belt.direction),)
        for side in ((-vector[1], vector[0]), (vector[1], -vector[0]))
    )


def _connect_secondary_output_buffer(
    ir: BlueprintIR,
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    buffer_index: int,
    buffer: BlueprintEntity,
    local_outward: tuple[int, int],
    primary_route: BlueprintIR,
    primary_port: BlueprintPort,
    primary_side_tiles: tuple[tuple[int, int], ...],
    occupied: set[tuple[int, int]],
    tunnel_occupancy: set[tuple[int, int, int]],
    endpoint_occupancy: set[tuple[int, int, int]],
    errors: list[str],
    logistics: SolidLogistics,
) -> tuple[BlueprintEntity, BlueprintEntity, tuple[BlueprintEntity, ...]] | None:
    drops = tuple(
        dict.fromkeys(
            (
                (local_outward[1], -local_outward[0]),
                (-local_outward[1], local_outward[0]),
                local_outward,
                (-local_outward[0], -local_outward[1]),
            )
        )
    )
    for drop in drops:
        inserter_position = offset(buffer.position, drop, 1)
        belt_position = offset(buffer.position, drop, 2)
        if {position_tile(inserter_position), position_tile(belt_position)} & occupied:
            continue
        forwards = sorted(
            ((0, -1), (1, 0), (0, 1), (-1, 0)),
            key=lambda value: (
                min(
                    abs(position_tile(offset(belt_position, value, 1))[0] - target[0])
                    + abs(position_tile(offset(belt_position, value, 1))[1] - target[1])
                    for target in primary_side_tiles
                ),
                vector_direction(value),
            ),
        )
        for forward in forwards:
            source_position = offset(belt_position, forward, 1)
            source_tile = position_tile(source_position)
            if (
                source_tile in occupied
                or source_tile == position_tile(inserter_position)
                or source_tile == position_tile(primary_port.position)
            ):
                continue
            egress, stub, source = _secondary_output_stub(
                catalog,
                block_id,
                product,
                buffer_index,
                buffer,
                inserter_position,
                belt_position,
                source_position,
                drop,
                forward,
                logistics,
            )
            try:
                branch, _ = route_endpoint_merge(
                    f"{block_id}:source:collector:{buffer_index:03d}:route",
                    source,
                    primary_route,
                    (
                        occupied
                        | {
                            position_tile(inserter_position),
                            position_tile(belt_position),
                            position_tile(primary_port.position),
                        }
                    )
                    - {source_tile},
                    underground_belts_available(catalog),
                    tunnel_occupancy,
                    endpoint_occupancy,
                    ir.capability_fingerprint,
                    False,
                )
            except CompactLayoutError as exc:
                errors.append(str(exc))
                continue
            annotated = _annotate_source_branch(
                branch.entities, stub.id, product, block_id
            )
            return egress, stub, annotated
    return None


def _secondary_output_stub(
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    index: int,
    buffer: BlueprintEntity,
    inserter_position: Position,
    belt_position: Position,
    source_position: Position,
    drop: tuple[int, int],
    forward: tuple[int, int],
    logistics: SolidLogistics,
) -> tuple[BlueprintEntity, BlueprintEntity, BlueprintPort]:
    prefix = f"{block_id}:source:collector:{index:03d}"
    egress = BlueprintEntity(
        f"{prefix}:inserter",
        logistics.inserter_name,
        inserter_position,
        vector_direction((-drop[0], -drop[1])),
        entity_type="inserter",
        metadata={
            "item": entity_item(catalog, logistics.inserter_name),
            "filter_item": product,
            "block_id": block_id,
            "template_role": "source-egress-inserter",
            "source_network_primary": False,
            "depends_on": [buffer.id],
        },
    )
    stub = BlueprintEntity(
        f"{prefix}:belt",
        "transport-belt",
        belt_position,
        vector_direction(forward),
        entity_type="transport-belt",
        metadata={
            "item": "transport-belt",
            "material_item": product,
            "block_id": block_id,
            "flow_id": f"{prefix}:stub",
            "template_role": "source-egress-belt",
            "source_network_route": True,
            "source_network_primary": False,
            "source_route_index": 0,
            "depends_on": [egress.id],
        },
    )
    source = BlueprintPort(
        f"{prefix}:merge-source",
        "item",
        "output",
        source_position,
        stub.direction,
        900,
        product,
    )
    return egress, stub, source


def source_collector_route_contracts(
    ir: BlueprintIR,
) -> tuple[dict[str, Any], ...]:
    routes: dict[str, list[BlueprintEntity]] = defaultdict(list)
    for entity in ir.entities:
        route_id = str(entity.metadata.get("flow_id", ""))
        if route_id and entity.metadata.get("source_network_route") is True:
            routes[route_id].append(entity)
    return tuple(
        {
            "id": route_id,
            "kind": "internal-output",
            "material_name": str(
                values[0].metadata.get(
                    "material_item",
                    values[0].metadata.get("material_name", ""),
                )
            ),
            "entity_ids": [
                value.id
                for value in sorted(
                    values,
                    key=lambda entity: (
                        int(entity.metadata.get("route_index", 0)),
                        entity.id,
                    ),
                )
            ],
            "tile_count": len(values),
        }
        for route_id, values in sorted(routes.items())
    )


def bind_full_port_ids(ir: BlueprintIR) -> BlueprintIR:
    input_port_object_by_material = {
        port.material_name: port
        for port in ir.ports
        if port.material_kind == "item"
        and port.direction == "input"
        and port.material_name
    }
    input_port_by_material = {
        material: port.id for material, port in input_port_object_by_material.items()
    }
    output_port_by_material = {
        port.material_name: port.id
        for port in ir.ports
        if port.material_kind == "item"
        and port.direction == "output"
        and port.material_name
    }
    full_port_by_short_id = {
        port.id.rsplit(":", 1)[-1]: port.id
        for port in ir.ports
        if port.material_kind == "item"
    }
    input_attachment_by_material = {
        material: min(
            (
                entity
                for entity in ir.entities
                if str(
                    entity.metadata.get(
                        "material_item",
                        entity.metadata.get("material_name", ""),
                    )
                )
                == material
                and str(entity.metadata.get("template_role", "")).startswith(
                    "input-belt-"
                )
            ),
            key=lambda value: (
                math.hypot(
                    value.position.x - port.position.x,
                    value.position.y - port.position.y,
                ),
                value.id,
            ),
        ).id
        for material, port in input_port_object_by_material.items()
    }
    annotated: list[BlueprintEntity] = []
    for entity in ir.entities:
        material = str(
            entity.metadata.get(
                "material_item",
                entity.metadata.get("material_name", ""),
            )
        )
        role = str(entity.metadata.get("template_role", ""))
        port_id = ""
        if role.startswith("input-belt-"):
            if input_attachment_by_material.get(material) == entity.id:
                port_id = input_port_by_material.get(material, "")
        elif role.startswith("input-inserter-"):
            port_id = full_port_by_short_id.get(
                str(entity.metadata.get("port_id", "")),
                "",
            )
        elif role in {
            "source-egress-belt",
            "managed-output-belt",
            "output-belt",
        }:
            port_id = output_port_by_material.get(material, "")
        elif role == "output-inserter":
            port_id = full_port_by_short_id.get(
                str(entity.metadata.get("port_id", "output")),
                next(iter(output_port_by_material.values()), ""),
            )
        if port_id:
            annotated.append(
                replace(
                    entity,
                    metadata={
                        **entity.metadata,
                        "port_id": port_id,
                    },
                )
            )
        else:
            annotated.append(entity)
    entities: list[BlueprintEntity] = []
    machines = [value for value in annotated if value.recipe]
    belts = [
        value
        for value in annotated
        if value.name in {"transport-belt", "underground-belt"}
    ]
    for entity in annotated:
        role = str(entity.metadata.get("template_role", ""))
        if not (role.startswith("input-inserter-") or role == "output-inserter"):
            entities.append(entity)
            continue
        port_id = str(entity.metadata.get("port_id", ""))
        machine = min(
            machines,
            key=lambda value: (
                math.hypot(
                    value.position.x - entity.position.x,
                    value.position.y - entity.position.y,
                ),
                value.id,
            ),
            default=None,
        )
        vector = direction_vector(entity.direction)
        if role.startswith("input-inserter-"):
            reach = 2 if entity.name == "long-handed-inserter" else 1
            belt_position = offset(
                entity.position,
                (-vector[0], -vector[1]),
                reach,
            )
            belt_role = role.replace("input-inserter-", "input-belt-")
        else:
            belt_position = offset(entity.position, vector, 1)
            belt_role = "output-belt"
        belt = min(
            (
                value
                for value in belts
                if position_tile(value.position) == position_tile(belt_position)
                and value.metadata.get("template_role") == belt_role
            ),
            key=lambda value: (
                math.hypot(
                    value.position.x - entity.position.x,
                    value.position.y - entity.position.y,
                ),
                value.id,
            ),
            default=None,
        )
        if belt is None:
            belt = min(
                (value for value in belts if value.metadata.get("port_id") == port_id),
                key=lambda value: (
                    math.hypot(
                        value.position.x - entity.position.x,
                        value.position.y - entity.position.y,
                    ),
                    value.id,
                ),
                default=None,
            )
        dependencies = tuple(
            dict.fromkeys(
                (
                    *tuple(entity.metadata.get("depends_on", ())),
                    *((belt.id,) if belt is not None else ()),
                    *((machine.id,) if machine is not None else ()),
                )
            )
        )
        entities.append(
            replace(
                entity,
                metadata={
                    **entity.metadata,
                    "depends_on": dependencies,
                },
            )
        )
    return replace(ir, entities=tuple(entities))
