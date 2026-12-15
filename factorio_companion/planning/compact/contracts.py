from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from factorio_companion.blueprint_ir import BlueprintEntity, BlueprintIR, BlueprintPort
from factorio_companion.compact_layout import CompactLayoutError, PackBlock, PackPort
from factorio_companion.domain.factory import GeometryTemplateInstance
from factorio_companion.domain.gameplay import (
    InputEndpoint,
)
from factorio_companion.domain.planning import (
    ProductionBlock,
)
from factorio_companion.geometry_emitters import (
    occupied_tiles,
)
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import (
    PrototypeCatalog,
)
from factorio_companion.planning.types import ProductionNode

from .types import PlacedBlock, PreparedBlock


def production_block(
    value: PlacedBlock,
    action_id_by_entity: dict[str, str],
) -> ProductionBlock:
    bounds = value.ir.bounds
    if bounds is None:
        raise CompactLayoutError(f"placed block {value.prepared.id} has no bounds")
    inputs = [
        port
        for port in value.ir.ports
        if port.direction == "input"
        and (
            (
                port.material_kind == "item"
                and port.material_name in value.prepared.input_order
            )
            or (
                port.material_kind == "fluid"
                and port.material_name in value.prepared.fluid_input_order
            )
        )
    ]
    input_by_material = {
        (port.material_kind, port.material_name): port for port in inputs
    }
    return ProductionBlock(
        value.prepared.id,
        value.prepared.node.recipe.name,
        value.prepared.node.machine.name,
        value.prepared.node.machine_count,
        value.prepared.depth,
        Position(
            (bounds.left + bounds.right) / 2,
            (bounds.top + bounds.bottom) / 2,
        ),
        dict(value.prepared.input_rates),
        {value.prepared.product: value.prepared.output_rate},
        tuple(
            {
                "id": input_by_material[material_kind, item].id,
                "item": item,
                "rate_per_minute": value.prepared.input_rates[item],
                "kind": (
                    f"template-input-{index}"
                    if material_kind == "item"
                    else f"template-fluid-input-{index}"
                ),
                "material_kind": material_kind,
            }
            for index, (material_kind, item) in enumerate(
                (
                    *(("item", item) for item in value.prepared.input_order),
                    *(("fluid", fluid) for fluid in value.prepared.fluid_input_order),
                ),
                1,
            )
        ),
        tuple(action_id_by_entity[entity.id] for entity in value.ir.entities),
        {
            "left_top_x": bounds.left,
            "left_top_y": bounds.top,
            "right_bottom_x": bounds.right,
            "right_bottom_y": bounds.bottom,
        },
    )


def recipe_depths(
    nodes: list[ProductionNode],
) -> dict[str, int]:
    source_by_item = {
        product.name: node for node in nodes for product in node.recipe.products
    }
    result: dict[str, int] = {}

    def depth(node: ProductionNode, visiting: frozenset[str]) -> int:
        if node.recipe.name in result:
            return result[node.recipe.name]
        if node.recipe.name in visiting:
            raise CompactLayoutError(
                f"cyclic compact recipe graph at {node.recipe.name}"
            )
        upstream = [
            source_by_item[value.name]
            for value in node.recipe.ingredients
            if value.name in source_by_item
        ]
        value = (
            0
            if not upstream
            else 1
            + max(
                depth(
                    source,
                    visiting | {node.recipe.name},
                )
                for source in upstream
            )
        )
        result[node.recipe.name] = value
        return value

    for node in nodes:
        depth(node, frozenset())
    return result


def pack_block(value: PreparedBlock) -> PackBlock:
    occupied = packing_tiles(value.local_ir)
    entity_tiles = occupied_tiles(value.local_ir.entities)
    route_tiles = material_port_service_tiles(value.local_ir.ports) - entity_tiles
    if not occupied:
        raise CompactLayoutError(f"block {value.id} has no packing footprint")
    left = min(tile[0] for tile in occupied)
    top = min(tile[1] for tile in occupied)
    right = max(tile[0] for tile in occupied)
    bottom = max(tile[1] for tile in occupied)
    return PackBlock(
        value.id,
        value.depth,
        right - left + 1,
        bottom - top + 1,
        rotations=(0, 1, 2, 3),
        material_count=len(value.local_ir.entities),
        pole_count=sum(
            entity.entity_type == "electric-pole" for entity in value.local_ir.entities
        ),
        occupied_tiles=tuple(sorted((x - left, y - top) for x, y in occupied)),
        ports=tuple(
            PackPort(
                port.id,
                position_tile(port.position)[0] - left,
                position_tile(port.position)[1] - top,
                int(port.facing),
                port.material_kind,
                port.material_name,
                port.direction,
            )
            for port in sorted(value.local_ir.ports, key=lambda item: item.id)
            if port.material_kind in {"item", "fluid"}
        ),
        route_tiles=tuple(sorted((x - left, y - top) for x, y in route_tiles)),
    )


def packing_tiles(ir: BlueprintIR) -> set[tuple[int, int]]:
    occupied = occupied_tiles(ir.entities)
    external_output_margin = any(
        entity.metadata.get("template_role") == "output-buffer"
        and entity.metadata.get("external_service_margin") is True
        for entity in ir.entities
    )
    if not external_output_margin:
        occupied.update(collect_output_service_tiles(ir))
    occupied.update(fluid_port_service_tiles(ir.ports))
    material_port_tiles = {
        position_tile(port.position)
        for port in ir.ports
        if port.material_kind in {"item", "fluid"}
    }
    for entity in ir.entities:
        if entity.name != "transport-belt":
            continue
        vector = direction_vector(entity.direction)
        forward = (
            position_tile(entity.position)[0] + vector[0],
            position_tile(entity.position)[1] + vector[1],
        )
        if (
            external_output_margin
            and entity.metadata.get("template_role") == "output-belt"
            and forward not in material_port_tiles
        ):
            continue
        occupied.add(forward)
    for port in ir.ports:
        if port.material_kind not in {"item", "fluid"}:
            continue
        occupied.add(position_tile(port.position))
    if not occupied:
        return set()
    return occupied


def prototype_footprint_tiles(
    catalog: PrototypeCatalog,
    entity_name: str,
    position: Position,
) -> set[tuple[int, int]]:
    prototype = catalog.entities.get(entity_name)
    if prototype is None:
        prototype = catalog.machines.get(entity_name)
    width = max(1, int(getattr(prototype, "width", 1)))
    height = max(1, int(getattr(prototype, "height", 1)))
    left = math.floor(position.x - width / 2)
    top = math.floor(position.y - height / 2)
    return {(left + x, top + y) for x in range(width) for y in range(height)}


def fluid_port_service_tiles(
    ports: Iterable[BlueprintPort],
) -> set[tuple[int, int]]:
    return material_port_service_tiles(
        port for port in ports if port.material_kind == "fluid"
    )


def material_port_service_tiles(
    ports: Iterable[BlueprintPort],
) -> set[tuple[int, int]]:
    result: set[tuple[int, int]] = set()
    for port in ports:
        if port.material_kind not in {"item", "fluid"}:
            continue
        vector = direction_vector(port.facing)
        clearance = 2 if port.material_kind == "fluid" else 1
        for distance in range(1, clearance + 1):
            result.add(
                position_tile(
                    offset(
                        port.position,
                        vector,
                        distance,
                    )
                )
            )
    return result


def collect_output_service_tiles(
    ir: BlueprintIR,
    *,
    corridor_length: int = 6,
) -> set[tuple[int, int]]:
    entity_by_id = {entity.id: entity for entity in ir.entities}
    result: set[tuple[int, int]] = set()
    for chest in ir.entities:
        if chest.metadata.get("template_role") != "output-buffer":
            continue
        dependencies = tuple(chest.metadata.get("depends_on", ()))
        inserter = next(
            (
                entity_by_id.get(dependency)
                for dependency in dependencies
                if entity_by_id.get(dependency) is not None
                and entity_by_id[dependency].entity_type == "inserter"
            ),
            None,
        )
        if inserter is None:
            continue
        vector = direction_vector((inserter.direction + 8) % 16)
        for distance in range(1, max(1, int(corridor_length)) + 1):
            result.add(
                position_tile(
                    offset(
                        chest.position,
                        vector,
                        distance,
                    )
                )
            )
    return result


def record_belt_exits(
    result: dict[tuple[int, int], set[str]],
    entities: Iterable[BlueprintEntity],
    *,
    default_material: str = "",
) -> None:
    for entity in entities:
        if entity.name not in {"transport-belt", "underground-belt"}:
            continue
        if entity.name == "underground-belt" and entity.belt_to_ground_type == "input":
            continue
        vector = direction_vector(entity.direction)
        tile = position_tile(entity.position)
        material = str(
            entity.metadata.get(
                "material_item",
                entity.metadata.get(
                    "material_name",
                    default_material,
                ),
            )
            or default_material
        )
        result[(tile[0] + vector[0], tile[1] + vector[1])].add(material)


def incompatible_belt_exit_tiles(
    entities: Iterable[BlueprintEntity],
    material: str,
) -> set[tuple[int, int]]:
    result: set[tuple[int, int]] = set()
    for entity in entities:
        if entity.name not in {"transport-belt", "underground-belt"}:
            continue
        if entity.name == "underground-belt" and entity.belt_to_ground_type == "input":
            continue
        carried = str(
            entity.metadata.get(
                "material_item",
                entity.metadata.get("material_name", ""),
            )
        )
        if not carried or carried == material:
            continue
        tile = position_tile(entity.position)
        vector = direction_vector(entity.direction)
        result.add((tile[0] + vector[0], tile[1] + vector[1]))
    return result


def input_port(ir: BlueprintIR, item: str) -> BlueprintPort:
    return material_input_port(ir, "item", item)


def material_input_port(
    ir: BlueprintIR,
    material_kind: str,
    material_name: str,
) -> BlueprintPort:
    candidates = [
        value
        for value in ir.ports
        if value.material_kind == material_kind
        and value.direction == "input"
        and value.material_name == material_name
    ]
    if not candidates:
        raise CompactLayoutError(
            f"{ir.label} has no {material_kind} input port for {material_name}"
        )
    return min(candidates, key=lambda value: value.id)


def material_port_route_tiles(
    port: BlueprintPort,
) -> set[tuple[int, int]]:
    position = position_tile(port.position)
    vector = direction_vector(port.facing)
    return {
        position,
        (position[0] + vector[0], position[1] + vector[1]),
    }


def through_port(ir: BlueprintIR, item: str) -> BlueprintPort:
    candidates = [
        value
        for value in ir.ports
        if value.material_kind == "item"
        and value.direction == "output"
        and value.material_name == item
        and ":through:" in value.id
    ]
    if not candidates:
        raise CompactLayoutError(f"{ir.label} has no through port for {item}")
    return min(candidates, key=lambda value: value.id)


def find_source_port(ir: BlueprintIR, item: str) -> BlueprintPort:
    candidates = [
        value
        for value in ir.ports
        if value.material_kind == "item"
        and value.direction == "output"
        and value.material_name == item
        and ":source:" in value.id
    ]
    if not candidates:
        raise CompactLayoutError(f"{ir.label} has no source port for {item}")
    return min(candidates, key=lambda value: value.id)


def input_lane_ids(
    ir: BlueprintIR,
    item: str,
    input_port: BlueprintPort,
) -> tuple[str, ...]:
    through = through_port(ir, item)
    belt_by_tile = {
        position_tile(value.position): value
        for value in ir.entities
        if value.name in {"transport-belt", "underground-belt"}
        and (
            value.metadata.get("material_item") == item
            or value.metadata.get("material_name") == item
        )
    }
    inward = direction_vector((input_port.facing + 8) % 16)
    tile = (
        position_tile(input_port.position)[0] + inward[0],
        position_tile(input_port.position)[1] + inward[1],
    )
    target = position_tile(through.position)
    result: list[str] = []
    visited: set[tuple[int, int]] = set()
    while tile != target:
        if tile in visited:
            raise CompactLayoutError(
                f"{ir.label} input lane for {item} contains a cycle"
            )
        visited.add(tile)
        entity = belt_by_tile.get(tile)
        if entity is None:
            raise CompactLayoutError(
                f"{ir.label} input lane for {item} is missing {tile}"
            )
        result.append(entity.id)
        vector = direction_vector(entity.direction)
        if entity.name == "underground-belt" and entity.belt_to_ground_type == "input":
            exit_entity = next(
                (
                    belt_by_tile.get(
                        (
                            tile[0] + vector[0] * distance,
                            tile[1] + vector[1] * distance,
                        )
                    )
                    for distance in range(2, 13)
                    if (
                        belt_by_tile.get(
                            (
                                tile[0] + vector[0] * distance,
                                tile[1] + vector[1] * distance,
                            )
                        )
                        is not None
                        and belt_by_tile[
                            (
                                tile[0] + vector[0] * distance,
                                tile[1] + vector[1] * distance,
                            )
                        ].name
                        == "underground-belt"
                        and belt_by_tile[
                            (
                                tile[0] + vector[0] * distance,
                                tile[1] + vector[1] * distance,
                            )
                        ].belt_to_ground_type
                        == "output"
                        and belt_by_tile[
                            (
                                tile[0] + vector[0] * distance,
                                tile[1] + vector[1] * distance,
                            )
                        ].direction
                        == entity.direction
                    )
                ),
                None,
            )
            if exit_entity is None:
                raise CompactLayoutError(
                    f"{ir.label} input lane for {item} has an unpaired underground belt"
                )
            tile = position_tile(exit_entity.position)
        else:
            tile = (
                tile[0] + vector[0],
                tile[1] + vector[1],
            )
    if not result:
        raise CompactLayoutError(f"{ir.label} input lane for {item} is empty")
    return tuple(result)


def source_prefix_ids(
    ir: BlueprintIR,
    item: str,
    source_port: BlueprintPort,
) -> tuple[str, ...]:
    network_belts = sorted(
        (
            value
            for value in ir.entities
            if value.metadata.get("template_role") == "source-egress-belt"
            and value.metadata.get("source_network_primary") is True
            and value.metadata.get("material_item") == item
        ),
        key=lambda value: (
            int(value.metadata.get("source_route_index", 0)),
            value.id,
        ),
    )
    if network_belts:
        network_inserters = sorted(
            (
                value
                for value in ir.entities
                if value.metadata.get("template_role") == "source-egress-inserter"
                and value.metadata.get("source_network_primary") is True
                and value.metadata.get("filter_item") == item
            ),
            key=lambda value: value.id,
        )
        return (
            *(value.id for value in network_inserters),
            *(value.id for value in network_belts),
        )
    outward = direction_vector(source_port.facing)
    expected = (
        position_tile(source_port.position)[0] - outward[0],
        position_tile(source_port.position)[1] - outward[1],
    )
    candidates = [
        value
        for value in ir.entities
        if position_tile(value.position) == expected
        and value.name in {"transport-belt", "underground-belt"}
        and (
            value.metadata.get("material_item") == item
            or value.metadata.get("material_name") == item
        )
    ]
    if not candidates:
        raise CompactLayoutError(
            f"{ir.label} source port for {item} has no egress belt"
        )
    belt = min(candidates, key=lambda value: value.id)
    inserters = [
        value
        for value in ir.entities
        if value.metadata.get("template_role") == "source-egress-inserter"
        and value.metadata.get("filter_item") == item
    ]
    if not inserters:
        return (belt.id,)
    return (
        min(inserters, key=lambda value: value.id).id,
        belt.id,
    )


def transform_instance(
    instance: GeometryTemplateInstance,
    rotation: int,
    translation: Position,
) -> GeometryTemplateInstance:
    position = rotate_position(instance.position, rotation)
    corners = (
        Position(instance.bounds["left"], instance.bounds["top"]),
        Position(instance.bounds["right"], instance.bounds["top"]),
        Position(instance.bounds["right"], instance.bounds["bottom"]),
        Position(instance.bounds["left"], instance.bounds["bottom"]),
    )
    rotated = [rotate_position(value, rotation) for value in corners]
    return GeometryTemplateInstance(
        instance.id,
        instance.template_id,
        instance.template_version,
        instance.template_fingerprint,
        instance.block_id,
        Position(
            position.x + translation.x,
            position.y + translation.y,
        ),
        (instance.rotation + rotation) % 4,
        instance.port_bindings,
        {
            "left": min(value.x for value in rotated) + translation.x,
            "top": min(value.y for value in rotated) + translation.y,
            "right": max(value.x for value in rotated) + translation.x,
            "bottom": max(value.y for value in rotated) + translation.y,
        },
    )


def route_contract(
    route_id: str,
    route: BlueprintIR,
) -> dict[str, Any]:
    return {
        "id": route_id,
        "kind": "item",
        "entity_ids": [value.id for value in route.entities],
        "tile_count": len(route.entities),
    }


def union_bounds(values: Iterable[Any]) -> dict[str, float]:
    bounds = [value for value in values if value is not None]
    if not bounds:
        return {}
    return {
        "left": min(value.left for value in bounds),
        "top": min(value.top for value in bounds),
        "right": max(value.right for value in bounds),
        "bottom": max(value.bottom for value in bounds),
    }


def direction_vector(direction: int) -> tuple[int, int]:
    try:
        return {
            int(Direction.NORTH): (0, -1),
            int(Direction.EAST): (1, 0),
            int(Direction.SOUTH): (0, 1),
            int(Direction.WEST): (-1, 0),
        }[int(direction) % 16]
    except KeyError as exc:
        raise CompactLayoutError(f"direction {direction} is not cardinal") from exc


def vector_direction(vector: tuple[int, int]) -> int:
    try:
        return {
            (0, -1): int(Direction.NORTH),
            (1, 0): int(Direction.EAST),
            (0, 1): int(Direction.SOUTH),
            (-1, 0): int(Direction.WEST),
        }[vector]
    except KeyError as exc:
        raise CompactLayoutError(f"vector {vector} is not cardinal") from exc


def offset(
    position: Position,
    vector: tuple[int, int],
    distance: int,
) -> Position:
    return Position(
        position.x + vector[0] * distance,
        position.y + vector[1] * distance,
    )


def rotate_position(position: Position, turns: int) -> Position:
    normalized = int(turns) % 4
    if normalized == 0:
        return position
    if normalized == 1:
        return Position(-position.y, position.x)
    if normalized == 2:
        return Position(-position.x, -position.y)
    return Position(position.y, -position.x)


def position_tile(position: Position) -> tuple[int, int]:
    return math.floor(position.x), math.floor(position.y)


def reserved_endpoint_egress_tiles(
    endpoint: InputEndpoint,
) -> set[tuple[int, int]]:
    positions = {
        position_tile(position)
        for position in (
            endpoint.egress_inserter_position,
            endpoint.egress_belt_position,
        )
        if position is not None
    }
    if endpoint.egress_direction is None:
        return positions
    vector = direction_vector(endpoint.egress_direction)
    positions.update(
        position_tile(offset(endpoint.position, vector, distance))
        for distance in range(1, 7)
    )
    return positions


OUTPUT_EGRESS_TILES = 6


def enclosed_output_buffer(
    actions: Iterable[Any],
    buffer_action_ids: set[str],
    catalog: PrototypeCatalog,
    site_blocked: Iterable[tuple[int, int]],
) -> Position | None:
    """The first output buffer with no straight run of free tiles beside it.

    A later line takes a finished product out of its buffer with an inserter
    and a belt, and the mod wants six clear tiles in one direction for that.
    Each buffer needs a run of its own. Returns ``None`` when all have one.
    """

    occupied = set(site_blocked)
    buffers: list[Position] = []
    for action in actions:
        if action.type != "build" or not action.payload.get("position"):
            continue
        position = Position.from_dict(action.payload["position"])
        entity = catalog.entities.get(str(action.payload.get("entity", "")))
        width = entity.width if entity is not None else 1
        height = entity.height if entity is not None else 1
        if int(action.payload.get("direction", Direction.NORTH)) in {
            Direction.EAST,
            Direction.WEST,
        }:
            width, height = height, width
        center_x, center_y = position_tile(position)
        left = center_x - width // 2
        top = center_y - height // 2
        occupied.update(
            (x, y) for x in range(left, left + width) for y in range(top, top + height)
        )
        if action.id in buffer_action_ids:
            buffers.append(position)
    for position in sorted(buffers, key=lambda value: (value.y, value.x)):
        for delta_x, delta_y in ((1, 0), (0, 1), (-1, 0), (0, -1)):
            run = {
                position_tile(position.offset(delta_x * distance, delta_y * distance))
                for distance in range(1, OUTPUT_EGRESS_TILES + 1)
            }
            if not run & occupied:
                occupied.update(run)
                break
        else:
            return position
    return None


def safe_id(value: str) -> str:
    return "".join(
        character if character.isalnum() or character == "-" else "-"
        for character in value
    ).strip("-")
