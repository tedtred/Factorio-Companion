from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from factorio_companion.blueprint_ir import BlueprintEntity, BlueprintIR, BlueprintPort
from factorio_companion.compact_layout import CompactLayoutError
from factorio_companion.domain.factory import GeometryTemplateInstance
from factorio_companion.domain.planning import (
    MaterialFlow,
)
from factorio_companion.geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
    fluid_connection_points,
)
from factorio_companion.geometry_emitters import (
    occupied_tiles,
)
from factorio_companion.geometry_templates import (
    GeometryTemplateRegistry,
)
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import (
    MachineSpec,
    PrototypeCatalog,
    RecipeIngredient,
)
from factorio_companion.planning.types import ProductionNode

from .contracts import (
    direction_vector,
    offset,
    position_tile,
    safe_id,
    vector_direction,
)
from .site_routing import entity_item
from .types import SolidLogistics


def reserve_fluid_input_ports(
    ir: BlueprintIR,
    machine: MachineSpec,
    block_id: str,
    ingredients: tuple[RecipeIngredient, ...],
) -> BlueprintIR:
    input_boxes = tuple(
        sorted(
            (
                fluidbox
                for fluidbox in machine.fluidboxes
                if fluidbox.production_type
                in {
                    "input",
                    "input-output",
                }
            ),
            key=lambda value: value.index,
        )
    )
    available_by_index = {value.index: value for value in input_boxes}
    assigned_indices: set[int] = set()
    fluidbox_bindings: list[tuple[int, str]] = []
    for ingredient in ingredients:
        fluidbox_index = int(ingredient.fluidbox_index)
        if not fluidbox_index:
            fluidbox_index = next(
                (
                    value.index
                    for value in input_boxes
                    if value.index not in assigned_indices
                ),
                0,
            )
        fluidbox = available_by_index.get(fluidbox_index)
        if fluidbox is None:
            raise CompactLayoutError(
                f"{machine.name} has no input fluidbox {fluidbox_index} "
                f"for {ingredient.name} in block {block_id}"
            )
        if fluidbox_index in assigned_indices:
            raise CompactLayoutError(
                f"block {block_id} assigns fluidbox {fluidbox_index} "
                "to more than one fluid"
            )
        if fluidbox.filter and fluidbox.filter != ingredient.name:
            raise CompactLayoutError(
                f"{machine.name} fluidbox {fluidbox_index} accepts "
                f"{fluidbox.filter}, not {ingredient.name}"
            )
        assigned_indices.add(fluidbox_index)
        fluidbox_bindings.append((fluidbox_index, ingredient.name))
    if not fluidbox_bindings:
        return ir

    entities = list(ir.entities)
    fixed_entities = [
        entity for entity in entities if entity.entity_type != "electric-pole"
    ]
    occupied = occupied_tiles(fixed_entities)
    reserved: set[tuple[int, int]] = set()
    ports = list(ir.ports)
    machines = sorted(
        (
            entity
            for entity in entities
            if entity.recipe and entity.name == machine.name
        ),
        key=lambda value: (
            value.position.y,
            value.position.x,
            value.id,
        ),
    )
    pole_tiles = occupied_tiles(
        [entity for entity in entities if entity.entity_type == "electric-pole"]
    )
    for machine_entity in machines:
        selected_direction: int | None = None
        selected_ports: list[tuple[int, Position, int]] = []
        selected_tiles: set[tuple[int, int]] = set()
        # An orientation that leaves the block's power poles standing is
        # tried first. A pole is only given up when no orientation spares it.
        for direction, avoided in (
            (direction, avoided)
            for avoided in (pole_tiles, frozenset())
            for direction in (
                Direction.NORTH,
                Direction.WEST,
                Direction.SOUTH,
                Direction.EAST,
            )
        ):
            candidate_ports: list[tuple[int, Position, int]] = []
            candidate_tiles: set[tuple[int, int]] = set()
            valid = True
            for fluidbox_index, _fluid_name in fluidbox_bindings:
                selected: (
                    tuple[
                        int,
                        Position,
                        int,
                        set[tuple[int, int]],
                    ]
                    | None
                ) = None
                for port_position, port_direction in fluid_connection_points(
                    machine,
                    machine_entity.position,
                    direction=int(direction),
                    fluidbox_index=fluidbox_index,
                ):
                    vector = direction_vector(port_direction)
                    service_tiles = {
                        position_tile(
                            offset(
                                port_position,
                                vector,
                                distance,
                            )
                        )
                        for distance in range(0, 3)
                    }
                    if service_tiles & (
                        occupied | reserved | candidate_tiles | avoided
                    ):
                        continue
                    selected = (
                        fluidbox_index,
                        port_position,
                        port_direction,
                        service_tiles,
                    )
                    break
                if selected is None:
                    valid = False
                    break
                candidate_ports.append(selected[:3])
                candidate_tiles.update(selected[3])
            if valid:
                selected_direction = int(direction)
                selected_ports = candidate_ports
                selected_tiles = candidate_tiles
                break
        if selected_direction is None:
            raise CompactLayoutError(
                f"block {block_id} has no collision-free fluid input "
                f"orientation for machine {machine_entity.id}"
            )
        reserved.update(selected_tiles)
        entity_index = entities.index(machine_entity)
        entities[entity_index] = replace(
            machine_entity,
            direction=selected_direction,
        )
        fluid_by_index = dict(fluidbox_bindings)
        for fluidbox_index, port_position, port_direction in selected_ports:
            ports.append(
                BlueprintPort(
                    (f"{machine_entity.id}:fluid-input-{fluidbox_index}"),
                    "fluid",
                    "input",
                    port_position,
                    port_direction,
                    12000,
                    fluid_by_index[fluidbox_index],
                )
            )

    entities = [
        entity
        for entity in entities
        if (
            entity.entity_type != "electric-pole"
            or occupied_tiles((entity,)).isdisjoint(reserved)
        )
    ]
    return replace(
        ir,
        entities=tuple(entities),
        ports=tuple(ports),
    )


def validate_fluid_material_flows(
    actions: Iterable[Any],
    flows: Iterable[MaterialFlow],
) -> None:
    action_by_id = {action.id: action for action in actions}
    flow_values = tuple(flows)
    fluid_by_action: dict[str, str] = {}
    for flow in flow_values:
        pipe_ids: list[str] = []
        for action_id in flow.action_ids:
            action = action_by_id.get(action_id)
            if action is None:
                raise ValueError(
                    f"fluid flow {flow.id} references missing action {action_id}"
                )
            if action.payload.get("entity") not in {
                "pipe",
                "pipe-to-ground",
            }:
                continue
            existing = fluid_by_action.get(action_id)
            if existing is not None and existing != flow.item:
                raise ValueError(
                    f"fluid action {action_id} mixes {existing} and {flow.item}"
                )
            fluid_by_action[action_id] = flow.item
            pipe_ids.append(action_id)
        if not pipe_ids:
            raise ValueError(f"fluid flow {flow.id} has no pipe actions")
        require_connected_pipe_action_graph(
            flow.id,
            tuple(dict.fromkeys(pipe_ids)),
            action_by_id,
        )

    fluid_by_tile: dict[tuple[int, int], str] = {}
    action_by_tile: dict[tuple[int, int], Any] = {}
    for action_id, fluid in sorted(fluid_by_action.items()):
        action = action_by_id[action_id]
        tile = position_tile(Position.from_dict(action.payload.get("position")))
        existing = fluid_by_tile.get(tile)
        if existing is not None and existing != fluid:
            raise ValueError(
                f"pipe tile {tile[0]},{tile[1]} mixes {existing} and {fluid}"
            )
        fluid_by_tile[tile] = fluid
        action_by_tile[tile] = action
    for tile, fluid in fluid_by_tile.items():
        for vector in ((1, 0), (0, 1)):
            neighbor = (tile[0] + vector[0], tile[1] + vector[1])
            other = fluid_by_tile.get(neighbor)
            if (
                other is not None
                and other != fluid
                and pipe_surface_connects(
                    action_by_tile[tile],
                    tile,
                    neighbor,
                )
                and pipe_surface_connects(
                    action_by_tile[neighbor],
                    neighbor,
                    tile,
                )
            ):
                raise ValueError(
                    f"{fluid} pipe {tile[0]},{tile[1]} touches "
                    f"incompatible {other} pipe {neighbor[0]},"
                    f"{neighbor[1]}"
                )


def pipe_surface_connects(
    action: Any,
    own_tile: tuple[int, int],
    other_tile: tuple[int, int],
) -> bool:
    if action.payload.get("entity") != "pipe-to-ground":
        return True
    vector = direction_vector(int(action.payload.get("direction", Direction.NORTH)))
    return (
        own_tile[0] + vector[0],
        own_tile[1] + vector[1],
    ) == other_tile


def pipe_actions_connect(
    left: Any,
    left_tile: tuple[int, int],
    right: Any,
    right_tile: tuple[int, int],
) -> bool:
    """Whether two planned pipe pieces join, above ground or underground."""
    delta_x = right_tile[0] - left_tile[0]
    delta_y = right_tile[1] - left_tile[1]
    distance = abs(delta_x) + abs(delta_y)
    connected = False
    if distance == 1:
        connected = all(
            action.payload.get("entity") != "pipe-to-ground"
            or (
                direction_vector(
                    int(
                        action.payload.get(
                            "direction",
                            Direction.NORTH,
                        )
                    )
                )
                == (
                    other_tile[0] - own_tile[0],
                    other_tile[1] - own_tile[1],
                )
            )
            for action, own_tile, other_tile in (
                (left, left_tile, right_tile),
                (right, right_tile, left_tile),
            )
        )
    elif (
        2 <= distance <= 10
        and (delta_x == 0 or delta_y == 0)
        and left.payload.get("entity") == "pipe-to-ground"
        and right.payload.get("entity") == "pipe-to-ground"
    ):
        connected = int(left.payload.get("direction", -1)) == vector_direction(
            (-sign(delta_x), -sign(delta_y))
        ) and int(right.payload.get("direction", -1)) == vector_direction(
            (sign(delta_x), sign(delta_y))
        )
    return connected


def pipe_route_chains(
    action_ids: tuple[str, ...],
    action_by_id: dict[str, Any],
) -> tuple[tuple[str, ...], ...]:
    """Split one fluid route into runs where each piece joins the next.

    A route that feeds several machines is a trunk with branches. The mod
    walks a route contract piece by piece, so each branch becomes its own
    run, starting from the trunk piece it leaves from.
    """
    tile_by_id = {
        action_id: position_tile(
            Position.from_dict(action_by_id[action_id].payload.get("position"))
        )
        for action_id in action_ids
    }

    def joined(left_id: str, right_id: str) -> bool:
        return pipe_actions_connect(
            action_by_id[left_id],
            tile_by_id[left_id],
            action_by_id[right_id],
            tile_by_id[right_id],
        )

    chains: list[list[str]] = []
    placed: list[str] = []
    for action_id in action_ids:
        if chains and joined(chains[-1][-1], action_id):
            chains[-1].append(action_id)
        else:
            root = next(
                (value for value in reversed(placed) if joined(value, action_id)),
                None,
            )
            chains.append([action_id] if root is None else [root, action_id])
        placed.append(action_id)
    return tuple(tuple(chain) for chain in chains)


def require_connected_pipe_action_graph(
    flow_id: str,
    action_ids: tuple[str, ...],
    action_by_id: dict[str, Any],
) -> None:
    tile_by_id = {
        action_id: position_tile(
            Position.from_dict(action_by_id[action_id].payload.get("position"))
        )
        for action_id in action_ids
    }
    neighbors: dict[str, set[str]] = {action_id: set() for action_id in action_ids}
    for index, left_id in enumerate(action_ids):
        left = action_by_id[left_id]
        left_tile = tile_by_id[left_id]
        for right_id in action_ids[index + 1 :]:
            right = action_by_id[right_id]
            right_tile = tile_by_id[right_id]
            connected = pipe_actions_connect(left, left_tile, right, right_tile)
            if connected:
                neighbors[left_id].add(right_id)
                neighbors[right_id].add(left_id)
    visited: set[str] = set()
    pending = [action_ids[0]]
    while pending:
        action_id = pending.pop()
        if action_id in visited:
            continue
        visited.add(action_id)
        pending.extend(sorted(neighbors[action_id] - visited))
    if len(visited) != len(action_ids):
        missing = sorted(set(action_ids) - visited)
        raise ValueError(
            f"fluid flow {flow_id} has disconnected pipe actions: "
            + ", ".join(missing[:4])
        )


def sign(value: int) -> int:
    return (value > 0) - (value < 0)


def emit_fluid_only_machine_grid(
    registry: GeometryTemplateRegistry,
    node: ProductionNode,
    block_id: str,
    product: str,
    catalog: PrototypeCatalog,
    logistics: SolidLogistics,
    capability_fingerprint: str,
) -> tuple[
    tuple[GeometryTemplateInstance, ...],
    BlueprintIR,
    tuple[dict[str, object], ...],
]:
    fluid_ingredients = tuple(
        ingredient
        for ingredient in node.recipe.ingredients
        if ingredient.type == "fluid"
    )
    template_id = {
        1: "fluid-1-input-v1",
        2: "fluid-2-input-v1",
    }.get(len(fluid_ingredients))
    if template_id is None:
        raise CompactLayoutError(
            f"{node.recipe.name} needs {len(fluid_ingredients)} fluid "
            "inputs; fluid-only cells support one or two"
        )
    port_bindings = {
        f"fluid-input-{index}": ingredient.name
        for index, ingredient in enumerate(fluid_ingredients, 1)
    }
    instances: list[GeometryTemplateInstance] = []
    entities: list[BlueprintEntity] = []
    power_ports: list[BlueprintPort] = []
    machine_positions: list[Position] = []
    for index in range(node.machine_count):
        instance, cell = registry.instantiate(
            template_id,
            f"{block_id}:cell:{index:03d}",
            Position(0, index * 7),
            catalog,
            block_id=block_id,
            recipe=node.recipe.name,
            machine_name=node.machine.name,
            port_bindings=port_bindings,
            capability_fingerprint=capability_fingerprint,
        )
        instances.append(instance)
        entities.extend(
            entity
            for entity in cell.entities
            if not str(entity.metadata.get("template_role", "")).startswith("fluid-")
        )
        power_ports.extend(port for port in cell.ports if port.material_kind == "power")
        machine_positions.extend(
            entity.position
            for entity in cell.entities
            if entity.metadata.get("template_role") == "machine"
        )
    if len(machine_positions) != node.machine_count:
        raise CompactLayoutError(
            f"fluid template {template_id} did not emit every machine"
        )

    first_y = round(min(position.y for position in machine_positions))
    last_y = round(max(position.y for position in machine_positions))
    belt_x = round(machine_positions[0].x) + 3
    for index, position in enumerate(
        sorted(machine_positions, key=lambda value: (value.y, value.x)),
        1,
    ):
        entities.append(
            BlueprintEntity(
                f"{block_id}:fluid-only-output:{index:03d}:inserter",
                logistics.inserter_name,
                Position(round(position.x) + 2, round(position.y)),
                int(Direction.EAST),
                entity_type="inserter",
                metadata={
                    "item": entity_item(catalog, logistics.inserter_name),
                    "block_id": block_id,
                    "template_role": "output-inserter",
                    "material_item": product,
                },
            )
        )
    for y in range(first_y, last_y + 1):
        entities.append(
            BlueprintEntity(
                f"{block_id}:fluid-only-output:belt:{y - first_y:03d}",
                logistics.belt_name,
                Position(belt_x, y),
                int(Direction.SOUTH),
                entity_type="transport-belt",
                metadata={
                    "item": entity_item(catalog, logistics.belt_name),
                    "block_id": block_id,
                    "template_role": "output-belt",
                    "material_item": product,
                },
            )
        )
    output_position = Position(belt_x, last_y + 1)
    result = BlueprintIR(
        label=block_id,
        description=(
            f"Template-backed fluid-only production block for {node.recipe.name}."
        ),
        entities=tuple(sorted(entities, key=lambda value: value.id)),
        ports=tuple(
            sorted(
                (
                    *power_ports,
                    BlueprintPort(
                        f"{block_id}:output",
                        "item",
                        "output",
                        output_position,
                        int(Direction.SOUTH),
                        900,
                        product,
                    ),
                ),
                key=lambda value: value.id,
            )
        ),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return tuple(instances), result, ()


def emit_internal_fluid_manifolds(
    ir: BlueprintIR,
    block_id: str,
    ingredients: tuple[RecipeIngredient, ...],
    input_rates: dict[str, float],
    catalog: PrototypeCatalog,
    capability_fingerprint: str,
) -> tuple[BlueprintIR, tuple[dict[str, object], ...]]:
    ports_by_fluid = {
        ingredient.name: tuple(
            sorted(
                (
                    port
                    for port in ir.ports
                    if port.material_kind == "fluid"
                    and port.direction == "input"
                    and port.material_name == ingredient.name
                ),
                key=lambda value: value.id,
            )
        )
        for ingredient in ingredients
    }
    for fluid, ports in ports_by_fluid.items():
        if not ports:
            raise CompactLayoutError(
                f"block {block_id} exposes no machine fluidbox for {fluid}"
            )
    bounds = ir.bounds
    if bounds is None:
        raise CompactLayoutError(
            f"block {block_id} has no geometry for fluid manifolds"
        )
    occupied = occupied_tiles(ir.entities)
    belt_tiles = {
        position_tile(entity.position)
        for entity in ir.entities
        if entity.name in {"transport-belt", "underground-belt"}
    }
    ordered_fluids = tuple(ingredient.name for ingredient in ingredients)
    side_candidates = (
        int(Direction.WEST),
        int(Direction.NORTH),
        int(Direction.EAST),
        int(Direction.SOUTH),
    )
    errors: list[str] = []
    for side in side_candidates:
        header_positions = fluid_header_positions(
            bounds,
            len(ordered_fluids),
            side,
        )
        requests: list[FluidRouteRequest] = []
        external_ports: list[BlueprintPort] = []
        for _fluid_index, (fluid, header) in enumerate(
            zip(ordered_fluids, header_positions, strict=False),
            1,
        ):
            outward = direction_vector(side)
            external_position = offset(header, outward, 1)
            external_ports.append(
                BlueprintPort(
                    f"{block_id}:fluid-input:{safe_id(fluid)}",
                    "fluid",
                    "input",
                    external_position,
                    side,
                    12000,
                    fluid,
                )
            )
            for machine_index, target in enumerate(
                ports_by_fluid[fluid],
                1,
            ):
                requests.append(
                    FluidRouteRequest(
                        (f"{block_id}:manifold:{safe_id(fluid)}:{machine_index:03d}"),
                        fluid,
                        header,
                        target.position,
                        block_id=block_id,
                        target_clearance=(
                            fluid_port_clearance(
                                target.position,
                                target.facing,
                            )[0],
                        ),
                    )
                )
        terminals = (
            {position_tile(request.source) for request in requests}
            | {position_tile(request.target) for request in requests}
            | {
                position_tile(position)
                for request in requests
                for position in request.target_clearance
            }
        )
        external_port_tiles = {position_tile(port.position) for port in external_ports}
        try:
            actions, action_ids_by_route = compile_fluid_pipe_routes(
                requests,
                blocked_tiles=(occupied | external_port_tiles) - terminals,
                underground_crossing_tiles=belt_tiles,
                action_id_prefix=f"{safe_id(block_id)}-manifold",
                idempotency_prefix=f"{block_id}:manifold",
                fluid_priority=ordered_fluids,
                compact_straight_runs=True,
            )
            route_ir, entity_ids_by_route = pipe_actions_to_ir(
                f"{block_id} internal fluid manifolds",
                actions,
                action_ids_by_route,
                catalog,
                capability_fingerprint,
                role="internal-fluid-manifold",
            )
            result = BlueprintIR(
                label=ir.label,
                description=ir.description,
                entities=tuple((*ir.entities, *route_ir.entities)),
                tiles=ir.tiles,
                wires=ir.wires,
                ports=tuple(
                    (
                        *(port for port in ir.ports if port.material_kind != "fluid"),
                        *external_ports,
                    )
                ),
                capability_fingerprint=capability_fingerprint,
            )
            result.validate(catalog).require()
            result_occupied = occupied_tiles(result.entities)
            blocked_item_ports = [
                port.id
                for port in result.ports
                if port.material_kind == "item"
                and port.direction in {"input", "output"}
                and position_tile(
                    offset(
                        port.position,
                        direction_vector(port.facing),
                        1,
                    )
                )
                in result_occupied
            ]
            if blocked_item_ports:
                raise CompactLayoutError(
                    "fluid manifold blocks item port egress: "
                    + ", ".join(blocked_item_ports)
                )
            route_contracts = tuple(
                {
                    "id": request.id,
                    "kind": "fluid",
                    "material_name": request.fluid,
                    "block_id": block_id,
                    "rate_per_minute": float(
                        input_rates[request.fluid]
                        / max(1, len(ports_by_fluid[request.fluid]))
                    ),
                    "entity_ids": list(entity_ids_by_route.get(request.id, ())),
                    "tile_count": len(entity_ids_by_route.get(request.id, ())),
                }
                for request in requests
            )
            return result, route_contracts
        except (ValueError, CompactLayoutError) as exc:
            errors.append(f"{side}: {exc}")
    raise CompactLayoutError(
        f"block {block_id} has no isolated internal fluid manifold: "
        + "; ".join(errors)
    )


def fluid_header_positions(
    bounds: Any,
    count: int,
    side: int,
) -> tuple[Position, ...]:
    if side in {int(Direction.WEST), int(Direction.EAST)}:
        x = (
            math.floor(bounds.left) - 2
            if side == int(Direction.WEST)
            else math.ceil(bounds.right) + 1
        )
        start = math.floor(bounds.top) + 1
        return tuple(Position(x, start + index * 3) for index in range(count))
    y = (
        math.floor(bounds.top) - 2
        if side == int(Direction.NORTH)
        else math.ceil(bounds.bottom) + 1
    )
    start = math.floor(bounds.left) + 1
    return tuple(Position(start + index * 3, y) for index in range(count))


def fluid_port_clearance(
    port: Position,
    direction: int,
) -> tuple[Position, ...]:
    vector = direction_vector(direction)
    return (
        offset(port, vector, 1),
        offset(port, vector, 2),
    )


def pipe_actions_to_ir(
    label: str,
    actions: Iterable[Any],
    action_ids_by_route: dict[str, tuple[str, ...]],
    catalog: PrototypeCatalog,
    capability_fingerprint: str,
    *,
    role: str,
    position_phase: Position | None = None,
) -> tuple[BlueprintIR, dict[str, tuple[str, ...]]]:
    action_values = tuple(actions)
    phase = position_phase or Position(0, 0)
    entity_id_by_action = {
        action.id: f"{safe_id(label)}:pipe:{index:04d}"
        for index, action in enumerate(action_values, 1)
    }
    entities: list[BlueprintEntity] = []
    for route_index, action in enumerate(action_values, 1):
        name = str(action.payload.get("entity", "pipe"))
        prototype = catalog.entities.get(name)
        width = max(1, int(getattr(prototype, "width", 1)))
        height = max(1, int(getattr(prototype, "height", 1)))
        action_position = Position.from_dict(action.payload.get("position"))
        action_tile = position_tile(action_position)
        entity_position = Position(
            action_tile[0] + phase.x,
            action_tile[1] + phase.y,
        )
        entities.append(
            BlueprintEntity(
                entity_id_by_action[action.id],
                name,
                entity_position,
                int(action.payload.get("direction", Direction.NORTH)),
                entity_type=str(getattr(prototype, "type", "pipe") or "pipe"),
                width=width,
                height=height,
                metadata={
                    "item": str(action.payload.get("item", name)),
                    "block_id": str(action.payload.get("block_id", "")),
                    "flow_id": str(action.payload.get("flow_id", "")),
                    "material_name": str(action.payload.get("fluid", "")),
                    "material_kind": "fluid",
                    "role": role,
                    "route_index": route_index,
                    "depends_on": [
                        entity_id_by_action[dependency]
                        for dependency in action.depends_on
                        if dependency in entity_id_by_action
                    ],
                },
            )
        )
    ids_by_route = {
        route_id: tuple(
            entity_id_by_action[action_id]
            for action_id in action_ids
            if action_id in entity_id_by_action
        )
        for route_id, action_ids in action_ids_by_route.items()
    }
    result = BlueprintIR(
        label=label,
        entities=tuple(entities),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return result, ids_by_route
