from __future__ import annotations
# ruff: noqa: E501, I001
import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any
from factorio_companion.contracts.models.planning import InputAllocation, MaterialFlow, PlanAction, ProductionBlock
from factorio_companion.contracts.models.world import GoalSpec, InputEndpoint
from factorio_companion.geometry.routing import (
    BeltRouteStep, belt_direction_offset, bounded_path, bounded_path_via,
    bounded_path_with_underground, bounded_wire_path, direction_between,
    maximum_route_tiles, position_distance, position_tile, site_blocker_tiles,
    underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, Position
from .catalog import PrototypeCatalog
from .solid_geometry import solid_depth_layout
from .types import ProductionNode
from .validation import validate_dedicated_belt_connections


def compile_solid_layout(
    planner: Any,
    goal: GoalSpec,
    nodes: list[ProductionNode],
    anchor: Position,
    column_spacing: int,
    endpoints: tuple[InputEndpoint, ...],
    allocations: tuple[InputAllocation, ...],
    power_anchor: Position,
    catalog: PrototypeCatalog,
    route_variant: int = 0,
    existing_power_anchors: tuple[Position, ...] = (),
    site_blocked: set[tuple[int, int]] | None = None,
    existing_underground_tunnels: frozenset[
        tuple[int, int, int]
    ] = frozenset(),
) -> tuple[
    Position,
    tuple[PlanAction, ...],
    tuple[dict[str, Any], ...],
    Counter[str],
    tuple[ProductionBlock, ...],
    tuple[MaterialFlow, ...],
]:
    actions: list[PlanAction] = []
    previews: list[dict[str, Any]] = []
    required: Counter[str] = Counter()
    occupied: set[tuple[int, int]] = set()
    if site_blocked is None:
        site_blocked = site_blocker_tiles(
            goal.constraints.get("site_blockers") or []
        )
    underground_tunnels = set(existing_underground_tunnels)
    action_by_position: dict[tuple[int, int], str] = {}
    entity_by_position: dict[tuple[int, int], str] = {}
    action_ids_by_block: dict[str, list[str]] = defaultdict(list)
    belt_material_by_tile: dict[tuple[int, int], str] = {}
    belt_exit_materials: dict[
        tuple[int, int],
        set[str],
    ] = defaultdict(set)
    product_node = {
        product.name: node
        for node in nodes
        for product in node.recipe.products
    }
    (
        depth_by_recipe,
        depth_x_offsets,
        _,
    ) = solid_depth_layout(nodes, column_spacing)
    nodes_by_depth: dict[int, list[ProductionNode]] = defaultdict(list)
    for node in nodes:
        nodes_by_depth[depth_by_recipe[node.recipe.name]].append(node)
    for values in nodes_by_depth.values():
        values.sort(key=lambda item: item.recipe.name)
    block_specs: dict[str, dict[str, Any]] = {}
    maximum_depth = max(nodes_by_depth, default=0)
    for depth in sorted(nodes_by_depth):
        for row, node in enumerate(nodes_by_depth[depth]):
            block_id = f"block-{depth:02d}-{node.recipe.name}"
            depth_rows = nodes_by_depth[depth]
            row_y = (
                round(anchor.y)
                + round(((len(depth_rows) - 1) / 2 - row) * 80)
                if len(depth_rows) > 1
                else round(anchor.y)
            )
            center = Position(
                round(anchor.x)
                + depth_x_offsets[depth],
                row_y,
            )
            block_specs[node.recipe.name] = {
                "id": block_id,
                "node": node,
                "depth": depth,
                "anchor": center,
                "centers": [
                    center.offset(
                        index
                        * (
                            12
                            if len(node.recipe.ingredients) >= 3
                            else 7
                        ),
                        0,
                    )
                    for index in range(node.machine_count)
                ],
                "ports": [],
                "output_chests": [],
            }
    def add(
        entity: str,
        item: str,
        position: Position,
        direction: int,
        role: str,
        *,
        recipe: str = "",
        depends_on: Iterable[str] = (),
        block_id: str = "",
        flow_id: str = "",
        port_id: str = "",
        belt_to_ground_type: str = "",
        filter_item: str = "",
    ) -> str:
        position = Position(math.floor(position.x) + 0.5, math.floor(position.y) + 0.5)
        key = position_tile(position)
        material_item = (
            role.split(":", 1)[1]
            if entity in {"transport-belt", "underground-belt"}
            and role.startswith(("input:", "route:"))
            and ":" in role
            else ""
        )
        belt_exit_tile: tuple[int, int] | None = None
        if entity == "transport-belt" and material_item:
            offset = belt_direction_offset(direction)
            if offset is not None:
                belt_exit_tile = (
                    key[0] + offset[0],
                    key[1] + offset[1],
                )
                downstream_material = belt_material_by_tile.get(
                    belt_exit_tile,
                    "",
                )
                if (
                    downstream_material
                    and downstream_material != material_item
                ):
                    raise ValueError(
                        f"belt at {key[0]},{key[1]} carrying "
                        f"{material_item} points into "
                        f"{downstream_material}"
                    )
            incoming_materials = belt_exit_materials.get(key, set())
            if any(
                incoming != material_item
                for incoming in incoming_materials
            ):
                raise ValueError(
                    f"belt at {key[0]},{key[1]} carrying "
                    f"{material_item} receives an incompatible belt"
                )
        if key in site_blocked:
            raise ValueError(
                f"existing structure blocks {entity} at "
                f"{key[0]},{key[1]}"
            )
        if key in occupied:
            if entity_by_position[key] != entity:
                existing_action = next(
                    (
                        item
                        for item in actions
                        if item.id == action_by_position.get(key)
                    ),
                    None,
                )
                raise ValueError(
                    f"layout collision at {key[0]},{key[1]}: "
                    f"{entity_by_position[key]} "
                    f"({(existing_action.payload.get('flow_id') if existing_action else '') or 'local'}) "
                    f"conflicts with {entity} ({flow_id or role})"
                )
            existing_action = next(
                item for item in actions if item.id == action_by_position[key]
            )
            existing_material = str(
                existing_action.payload.get("material_item", "")
            )
            if (
                entity == "transport-belt"
                and material_item
                and existing_material
                and material_item != existing_material
            ):
                raise ValueError(
                    f"belt tile {key[0]},{key[1]} mixes "
                    f"{existing_material} with {material_item}"
                )
            return action_by_position[key]
        action_id = f"build-{len(actions)}-{entity}"
        payload: dict[str, Any] = {
            "entity": entity,
            "item": item,
            "position": position.to_dict(),
            "direction": direction,
            "owner_player": goal.player_index,
        }
        if recipe:
            payload["recipe"] = recipe
        if block_id:
            payload["block_id"] = block_id
        if flow_id:
            payload["flow_id"] = flow_id
        if port_id:
            payload["port_id"] = port_id
        if material_item:
            payload["material_item"] = material_item
        if belt_to_ground_type:
            payload["belt_to_ground_type"] = belt_to_ground_type
        if filter_item:
            payload["filter_item"] = filter_item
        actions.append(
            PlanAction(
                id=action_id,
                type="build",
                description=f"Build {entity}" + (f" for {recipe}." if recipe else "."),
                payload=payload,
                preconditions=("approved_revision", "reserved_area", "reserved_item"),
                depends_on=tuple(dict.fromkeys(depends_on)),
                idempotency_key=f"{goal.id}:{action_id}",
            )
        )
        previews.append(
            {
                "name": entity,
                "position": position.to_dict(),
                "direction": direction,
                "role": role,
                "block_id": block_id,
                "flow_id": flow_id,
                "port_id": port_id,
                **(
                    {
                        "belt_to_ground_type": (
                            belt_to_ground_type
                        )
                    }
                    if belt_to_ground_type
                    else {}
                ),
                **({"filter_item": filter_item} if filter_item else {}),
            }
        )
        required[item] += 1
        occupied.add(key)
        action_by_position[key] = action_id
        entity_by_position[key] = entity
        if entity == "transport-belt" and material_item:
            belt_material_by_tile[key] = material_item
            if belt_exit_tile is not None:
                belt_exit_materials[belt_exit_tile].add(material_item)
        if block_id:
            action_ids_by_block[block_id].append(action_id)
        return action_id
    for recipe_name in sorted(
        block_specs,
        key=lambda name: (
            block_specs[name]["depth"],
            name,
        ),
    ):
        spec = block_specs[recipe_name]
        block_node: ProductionNode = spec["node"]
        block_id = str(spec["id"])
        centers: list[Position] = spec["centers"]
        machine_actions: list[str] = []
        for center in centers:
            machine_actions.append(
                add(
                    block_node.machine.name,
                    block_node.machine.item,
                    center,
                    0,
                    f"machine:{recipe_name}",
                    recipe=recipe_name,
                    block_id=block_id,
                )
            )
        input_rates = {
            ingredient.name: block_node.crafts_per_minute * ingredient.amount
            for ingredient in block_node.recipe.ingredients
        }
        output_rate = sum(
            block_node.crafts_per_minute * product.amount
            for product in block_node.recipe.products
        )
        ordered_ingredients = sorted(
            block_node.recipe.ingredients,
            key=lambda ingredient: (
                -input_rates[ingredient.name],
                ingredient.name,
            ),
        )
        port_kinds = (
            ("north-near",)
            if len(ordered_ingredients) == 1
            else ("north-near", "north-far")
            if len(ordered_ingredients) == 2
            else ("north-near", "north-far", "south-near")
            if len(ordered_ingredients) == 3
            else (
                "north-near",
                "north-far",
                "south-near",
                "south-far",
            )
            if len(ordered_ingredients) == 4
            else (
                "north-near",
                "north-far",
                "south-near",
                "south-far",
                "west-near",
            )
            if len(ordered_ingredients) == 5
            else (
                "radial-north-left",
                "radial-north-center",
                "radial-north-right",
                "radial-south-left",
                "radial-south-center",
                "radial-south-right",
                "radial-west-top",
                "radial-west-center",
            )
        )
        if len(ordered_ingredients) > 5 and len(centers) != 1:
            raise ValueError(
                f"{recipe_name} needs {len(centers)} radial cells; "
                "reduce the approved batch rate"
            )
        first_x = round(centers[0].x)
        last_x = round(centers[-1].x)
        belt_left = first_x - 12
        belt_right = last_x + 3
        for port_index, ingredient in enumerate(ordered_ingredients):
            kind = port_kinds[port_index]
            port_id = f"{block_id}-port-{port_index + 1}"
            if kind.startswith("radial-"):
                radial_slots = {
                    "radial-north-left": (
                        (-1, -2),
                        (-1, -3),
                        Direction.NORTH,
                        Direction.SOUTH,
                    ),
                    "radial-north-center": (
                        (0, -2),
                        (0, -3),
                        Direction.NORTH,
                        Direction.SOUTH,
                    ),
                    "radial-north-right": (
                        (1, -2),
                        (1, -3),
                        Direction.NORTH,
                        Direction.SOUTH,
                    ),
                    "radial-south-left": (
                        (-1, 2),
                        (-1, 3),
                        Direction.SOUTH,
                        Direction.NORTH,
                    ),
                    "radial-south-center": (
                        (0, 2),
                        (0, 3),
                        Direction.SOUTH,
                        Direction.NORTH,
                    ),
                    "radial-south-right": (
                        (1, 2),
                        (1, 3),
                        Direction.SOUTH,
                        Direction.NORTH,
                    ),
                    "radial-west-top": (
                        (-2, -1),
                        (-3, -1),
                        Direction.WEST,
                        Direction.EAST,
                    ),
                    "radial-west-center": (
                        (-2, 0),
                        (-3, 0),
                        Direction.WEST,
                        Direction.EAST,
                    ),
                }
                (
                    inserter_offset,
                    belt_offset,
                    inserter_direction,
                    belt_direction,
                ) = radial_slots[kind]
                center = centers[0]
                belt_position = center.offset(*belt_offset)
                belt_action = add(
                    "transport-belt",
                    "transport-belt",
                    belt_position,
                    belt_direction,
                    f"input:{ingredient.name}",
                    block_id=block_id,
                    port_id=port_id,
                )
                add(
                    "fast-inserter",
                    "fast-inserter",
                    center.offset(*inserter_offset),
                    inserter_direction,
                    f"feed:{ingredient.name}",
                    depends_on=(machine_actions[0], belt_action),
                    block_id=block_id,
                    port_id=port_id,
                )
                spec["ports"].append(
                    {
                        "id": port_id,
                        "item": ingredient.name,
                        "rate_per_minute": input_rates[ingredient.name],
                        "kind": kind,
                        "position": belt_position,
                        "alternate_position": belt_position,
                        "route_positions": (belt_position,),
                    }
                )
                continue
            offsets: tuple[int, ...]
            if kind == "north-near":
                belt_y = round(centers[0].y) - 3
                inserter_y = round(centers[0].y) - 2
                inserter_name = "fast-inserter"
                inserter_direction = Direction.NORTH
                belt_direction = Direction.EAST
                offsets = (
                    (-1, 0, 1)
                    if len(ordered_ingredients) == 1
                    else (-1, 0)
                )
            elif kind == "north-far":
                belt_y = round(centers[0].y) - 4
                inserter_y = round(centers[0].y) - 2
                inserter_name = "long-handed-inserter"
                inserter_direction = Direction.NORTH
                belt_direction = Direction.EAST
                offsets = (1,)
            elif kind == "south-far":
                belt_y = round(centers[0].y) + 4
                inserter_y = round(centers[0].y) + 2
                inserter_name = "long-handed-inserter"
                inserter_direction = Direction.SOUTH
                belt_direction = Direction.EAST
                offsets = (1,)
            elif kind == "south-near":
                belt_y = round(centers[0].y) + 3
                inserter_y = round(centers[0].y) + 2
                inserter_name = "fast-inserter"
                inserter_direction = Direction.SOUTH
                belt_direction = Direction.EAST
                offsets = (-1, 0)
            else:
                belt_x = round(centers[0].x) - 3
                belt_top = round(centers[0].y) - 3
                belt_bottom = round(centers[0].y) + 3
                for y in range(belt_top, belt_bottom + 1):
                    add(
                        "transport-belt",
                        "transport-belt",
                        Position(belt_x, y),
                        Direction.SOUTH,
                        f"input:{ingredient.name}",
                        block_id=block_id,
                        port_id=port_id,
                    )
                for machine_index, center in enumerate(centers):
                    belt_action = action_by_position[
                        position_tile(Position(round(center.x) - 3, round(center.y)))
                    ]
                    add(
                        "fast-inserter",
                        "fast-inserter",
                        center.offset(-2, 0),
                        Direction.WEST,
                        f"feed:{ingredient.name}",
                        depends_on=(machine_actions[machine_index], belt_action),
                        block_id=block_id,
                        port_id=port_id,
                    )
                spec["ports"].append(
                    {
                        "id": port_id,
                        "item": ingredient.name,
                        "rate_per_minute": input_rates[ingredient.name],
                        "kind": kind,
                        "position": Position(belt_x, belt_top),
                        "alternate_position": Position(belt_x, belt_bottom),
                        "route_positions": tuple(
                            Position(belt_x, y)
                            for y in range(belt_top, belt_bottom + 1)
                        ),
                    }
                )
                continue
            for x in range(belt_left, belt_right + 1):
                add(
                    "transport-belt",
                    "transport-belt",
                    Position(x, belt_y),
                    belt_direction,
                    f"input:{ingredient.name}",
                    block_id=block_id,
                    port_id=port_id,
                )
            per_machine_rate = input_rates[ingredient.name] / block_node.machine_count
            capacity = 60.0 if inserter_name == "long-handed-inserter" else 120.0
            needed_inserters = max(1, math.ceil(per_machine_rate / capacity))
            if needed_inserters > len(offsets):
                raise ValueError(
                    f"{recipe_name} {kind} port needs {needed_inserters} inserters "
                    f"but the cell supports {len(offsets)}"
                )
            for machine_index, center in enumerate(centers):
                for offset in offsets[:needed_inserters]:
                    belt_action = action_by_position[
                        position_tile(Position(round(center.x) + offset, belt_y))
                    ]
                    add(
                        inserter_name,
                        inserter_name,
                        Position(round(center.x) + offset, inserter_y),
                        inserter_direction,
                        f"feed:{ingredient.name}",
                        depends_on=(machine_actions[machine_index], belt_action),
                        block_id=block_id,
                        port_id=port_id,
                    )
            spec["ports"].append(
                {
                    "id": port_id,
                    "item": ingredient.name,
                    "rate_per_minute": input_rates[ingredient.name],
                    "kind": kind,
                    "position": Position(
                        (
                            belt_right
                            if belt_direction == Direction.WEST
                            else belt_left
                        ),
                        belt_y,
                    ),
                    "alternate_position": Position(
                        (
                            belt_left
                            if belt_direction == Direction.WEST
                            else belt_right
                        ),
                        belt_y,
                    ),
                    "route_positions": tuple(
                        Position(x, belt_y)
                        for x in range(belt_left, belt_right + 1)
                    ),
                }
            )
        for machine_index, center in enumerate(centers):
            south_output = len(ordered_ingredients) <= 2
            output_rate_per_machine = output_rate / len(centers)
            needed_output_inserters = max(
                1,
                math.ceil(output_rate_per_machine / 120.0),
            )
            if needed_output_inserters > 3:
                raise ValueError(
                    f"{recipe_name} output needs "
                    f"{needed_output_inserters} inserters per machine"
                )
            output_offsets = {
                1: (0,),
                2: (-1, 1),
                3: (-1, 0, 1),
            }[needed_output_inserters]
            for output_offset in output_offsets:
                inserter_position = (
                    center.offset(output_offset, 2)
                    if south_output
                    else center.offset(2, output_offset)
                )
                output_inserter = add(
                    "fast-inserter",
                    "fast-inserter",
                    inserter_position,
                    Direction.NORTH if south_output else Direction.WEST,
                    f"output:{recipe_name}",
                    depends_on=(machine_actions[machine_index],),
                    block_id=block_id,
                )
                chest_position = (
                    center.offset(output_offset, 3)
                    if south_output
                    else center.offset(3, output_offset)
                )
                chest_action = add(
                    "steel-chest",
                    "steel-chest",
                    chest_position,
                    0,
                    f"buffer:{recipe_name}",
                    depends_on=(output_inserter,),
                    block_id=block_id,
                )
                spec["output_chests"].append(
                    {
                        "position": chest_position,
                        "action_id": chest_action,
                        "egress_offset": (
                            (0, 1) if south_output else (1, 0)
                        ),
                    }
                )
    validate_dedicated_belt_connections(actions)
    routing_blocked = {
        position_tile(Position.from_dict(preview.get("position")))
        for preview in previews
    }
    machine_footprint_tiles: set[tuple[int, int]] = set()
    for preview in previews:
        if str(preview.get("role", "")).startswith("machine:"):
            machine_position = Position.from_dict(preview.get("position"))
            center_x, center_y = position_tile(machine_position)
            footprint = {
                (center_x + dx, center_y + dy)
                for dx in (-1, 0, 1)
                for dy in (-1, 0, 1)
            }
            machine_footprint_tiles.update(footprint)
            routing_blocked.update(footprint)
    routing_blocked.update(site_blocked)
    endpoint_by_id = {endpoint.id: endpoint for endpoint in endpoints}
    source_reservations: dict[str, set[tuple[int, int]]] = {}
    mergeable_endpoint_reservations: dict[
        str,
        set[tuple[int, int]],
    ] = defaultdict(set)
    for endpoint in endpoints:
        if (
            endpoint.egress_inserter_position is not None
            and endpoint.egress_belt_position is not None
        ):
            egress_offset = belt_direction_offset(
                endpoint.egress_direction
                if endpoint.egress_direction is not None
                else endpoint.direction
            )
            source_reservations[endpoint.id] = (
                {
                    position_tile(
                        endpoint.position.offset(
                            egress_offset[0] * distance,
                            egress_offset[1] * distance,
                        )
                    )
                    for distance in range(1, 7)
                }
                if egress_offset is not None
                else {
                    position_tile(endpoint.egress_inserter_position),
                    position_tile(endpoint.egress_belt_position),
                }
            )
            if egress_offset is not None:
                mergeable_endpoint_reservations[endpoint.item].update(
                    position_tile(
                        endpoint.position.offset(
                            egress_offset[0] * distance,
                            egress_offset[1] * distance,
                        )
                    )
                    for distance in range(3, 7)
                )
        else:
            source_reservations[endpoint.id] = {
                position_tile(endpoint.position.offset(dx, dy))
                for axis_x, axis_y in (
                    (1, 0),
                    (0, 1),
                    (0, -1),
                    (-1, 0),
                )
                for distance in range(1, 5)
                for dx, dy in (
                    (axis_x * distance, axis_y * distance),
                )
            }
    for spec in block_specs.values():
        reserved: set[tuple[int, int]] = set()
        for chest in spec["output_chests"]:
            position = chest["position"]
            axis_x, axis_y = chest["egress_offset"]
            reserved.update(
                position_tile(
                    position.offset(
                        axis_x * distance,
                        axis_y * distance,
                    )
                )
                for distance in range(1, 7)
            )
        source_reservations[str(spec["id"])] = reserved
    routing_blocked.update(
        tile
        for source_id, reserved in source_reservations.items()
        if source_id.startswith("block-")
        for tile in reserved
    )
    routing_blocked.update(
        tile
        for endpoint in endpoints
        if (
            endpoint.egress_inserter_position is not None
            and endpoint.egress_belt_position is not None
        )
        for tile in source_reservations[endpoint.id]
    )
    target_reservations: dict[str, set[tuple[int, int]]] = {}
    for spec in block_specs.values():
        for port in spec["ports"]:
            port_position: Position = port["position"]
            target_reservations[str(port["id"])] = {
                position_tile(port_position.offset(-distance, 0))
                for distance in range(1, 5)
            }
    all_source_reserved = {
        tile
        for reserved in source_reservations.values()
        for tile in reserved
    }
    all_target_reserved = {
        tile
        for reserved in target_reservations.values()
        for tile in reserved
    }
    allocation_remaining = {
        allocation.endpoint_id: allocation.allocated_rate_per_minute
        for allocation in allocations
    }
    flow_specs: list[dict[str, Any]] = []
    terminal_demands: list[dict[str, Any]] = []
    for target_name in sorted(
        block_specs,
        key=lambda name: (block_specs[name]["depth"], name),
    ):
        target_spec = block_specs[target_name]
        target_node: ProductionNode = target_spec["node"]
        ports = {
            str(port["item"]): port for port in target_spec["ports"]
        }
        for ingredient in sorted(
            target_node.recipe.ingredients,
            key=lambda item: item.name,
        ):
            rate = target_node.crafts_per_minute * ingredient.amount
            source_node = product_node.get(ingredient.name)
            if source_node is not None:
                source_spec = block_specs[source_node.recipe.name]
                target_position = ports[ingredient.name]["position"]
                output_chests = tuple(
                    sorted(
                        source_spec["output_chests"],
                        key=lambda chest: (
                            position_distance(
                                chest["position"],
                                target_position,
                            ),
                            -chest["position"].x,
                            chest["position"].y,
                            str(chest["action_id"]),
                        ),
                    )
                )
                if not output_chests:
                    raise ValueError(
                        f"{source_node.recipe.name} has no routed output "
                        "ports"
                    )
                per_output_rate = rate / len(output_chests)
                for source_chest in output_chests:
                    flow_specs.append(
                        {
                            "item": ingredient.name,
                            "rate": per_output_rate,
                            "source_block": source_spec["id"],
                            "source_endpoint": "",
                            "target_block": target_spec["id"],
                            "port": ports[ingredient.name],
                            "source": source_spec,
                            "source_chest": source_chest,
                        }
                    )
                continue
            terminal_demands.append(
                {
                    "item": ingredient.name,
                    "rate": rate,
                    "target_block": target_spec["id"],
                    "port": ports[ingredient.name],
                }
            )
    terminal_demands.sort(
        key=lambda demand: (
            -float(demand["rate"]),
            str(demand["item"]),
            str(demand["target_block"]),
            str(demand["port"]["id"]),
        )
    )
    for demand in terminal_demands:
        remaining = float(demand["rate"])
        while remaining > 1e-6:
            matching_allocations = [
                allocation
                for allocation in allocations
                if allocation.item == demand["item"]
                and allocation_remaining.get(allocation.endpoint_id, 0.0) > 1e-6
            ]
            if not matching_allocations:
                break
            finishers = [
                allocation
                for allocation in matching_allocations
                if allocation_remaining[allocation.endpoint_id] + 1e-6 >= remaining
            ]
            if finishers:
                allocation = min(
                    finishers,
                    key=lambda value: (
                        endpoint_by_id[value.endpoint_id].position.y,
                        endpoint_by_id[value.endpoint_id].position.x,
                        value.endpoint_id,
                    ),
                )
            else:
                allocation = min(
                    matching_allocations,
                    key=lambda value: (
                        -allocation_remaining[value.endpoint_id],
                        endpoint_by_id[value.endpoint_id].position.y,
                        endpoint_by_id[value.endpoint_id].position.x,
                        value.endpoint_id,
                    ),
                )
            available = allocation_remaining[allocation.endpoint_id]
            amount = min(available, remaining)
            flow_specs.append(
                {
                    "item": demand["item"],
                    "rate": amount,
                    "source_block": "",
                    "source_endpoint": allocation.endpoint_id,
                    "target_block": demand["target_block"],
                    "port": demand["port"],
                    "source": endpoint_by_id[allocation.endpoint_id],
                }
            )
            allocation_remaining[allocation.endpoint_id] = available - amount
            remaining -= amount
        if remaining > 1e-6:
            raise ValueError(
                f"allocated {demand['item']} inputs are short by {remaining:g}/min"
            )
    block_by_id = {
        str(spec["id"]): spec
        for spec in block_specs.values()
    }
    consumers_by_source: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for flow in flow_specs:
        if not flow["source_block"]:
            continue
        consumers_by_source[str(flow["source_block"])].add(
            (
                str(flow["target_block"]),
                str(flow["port"]["id"]),
            )
        )
    if any(len(consumers) > 3 for consumers in consumers_by_source.values()):
        source = min(
            name
            for name, consumers in consumers_by_source.items()
            if len(consumers) > 3
        )
        raise ValueError(f"{source} exceeds the three-flow buffer fanout limit")
    depth_by_block = {
        str(spec["id"]): int(spec["depth"])
        for spec in block_specs.values()
    }
    def flow_route_key(flow: dict[str, Any]) -> tuple[Any, ...]:
        target_id = str(flow["target_block"])
        if flow["source_block"]:
            return (
                depth_by_block[target_id],
                target_id,
                0,
                str(flow["item"]),
                str(flow["port"]["id"]),
                position_distance(
                    block_by_id[str(flow["source_block"])]["anchor"],
                    block_by_id[target_id]["anchor"],
                ),
                str(flow["source_block"]),
            )
        source: InputEndpoint = flow["source"]
        if (
            source.egress_inserter_position is not None
            and source.egress_belt_position is not None
        ):
            return (
                depth_by_block[target_id],
                target_id,
                1,
                str(flow["item"]),
                str(flow["port"]["id"]),
                position_distance(source.position, flow["port"]["position"]),
                source.id,
            )
        return (
            depth_by_block[target_id],
            target_id,
            2,
            str(flow["item"]),
            str(flow["port"]["id"]),
            abs(source.position.y - block_by_id[target_id]["anchor"].y),
            source.id,
        )
    flow_specs.sort(key=flow_route_key)
    fixed_input_buses: dict[str, dict[str, Any]] = {}
    fixed_flows_by_item: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for flow in flow_specs:
        if not flow["source_endpoint"]:
            continue
        fixed_endpoint: InputEndpoint = flow["source"]
        if (
            fixed_endpoint.egress_direction == Direction.SOUTH
            and fixed_endpoint.egress_inserter_position is not None
            and fixed_endpoint.egress_belt_position is not None
        ):
            fixed_flows_by_item[str(flow["item"])].append(flow)
    for item, item_flows in sorted(fixed_flows_by_item.items()):
        item_endpoints = {
            str(flow["source_endpoint"]): flow["source"]
            for flow in item_flows
        }
        endpoint_rows = {
            position_tile(endpoint.position)[1]
            for endpoint in item_endpoints.values()
        }
        if len(item_endpoints) < 2 or len(endpoint_rows) != 1:
            continue
        target_keys = sorted(
            {
                (
                    str(flow["target_block"]),
                    str(flow["port"]["id"]),
                )
                for flow in item_flows
            }
        )
        endpoint_tiles = {
            endpoint_id: position_tile(endpoint.position)
            for endpoint_id, endpoint in item_endpoints.items()
        }
        minimum_x = min(tile[0] for tile in endpoint_tiles.values())
        maximum_x = max(tile[0] for tile in endpoint_tiles.values())
        bus_y = max(
            position_tile(endpoint.egress_belt_position)[1]
            for endpoint in item_endpoints.values()
        ) + 6
        own_source_reservations = {
            tile
            for endpoint_id in item_endpoints
            for tile in source_reservations[endpoint_id]
        }
        blocked_for_bus = (
            site_blocked
            | occupied
            | (routing_blocked - own_source_reservations)
        )
        target_position_by_key = {
            (
                str(flow["target_block"]),
                str(flow["port"]["id"]),
            ): flow["port"]["position"]
            for flow in item_flows
        }
        branch_x_by_target: dict[tuple[str, str], int] = {}
        branch_reservations_by_target: dict[
            tuple[str, str],
            set[tuple[int, int]],
        ] = {}
        next_branch_x = maximum_x + 4
        for key in target_keys:
            target_position = target_position_by_key[key]
            exit_y_step = 1 if target_position.y >= bus_y else -1
            for candidate_x in range(next_branch_x, maximum_x + 97):
                exit_tiles = {
                    (candidate_x, bus_y),
                    (candidate_x, bus_y + exit_y_step),
                    (candidate_x, bus_y + exit_y_step * 2),
                }
                if not (exit_tiles & blocked_for_bus):
                    branch_x_by_target[key] = candidate_x
                    branch_reservations_by_target[key] = exit_tiles
                    next_branch_x = candidate_x + 4
                    break
            else:
                branch_x_by_target = {}
                break
        if not branch_x_by_target:
            continue
        bus_end_x = max(branch_x_by_target.values())
        proposed_tiles = {
            (x, bus_y)
            for x in range(minimum_x, bus_end_x + 1)
        }
        for endpoint in item_endpoints.values():
            source_x, source_y = position_tile(endpoint.egress_belt_position)
            proposed_tiles.add(position_tile(endpoint.egress_inserter_position))
            proposed_tiles.update(
                (source_x, y)
                for y in range(source_y, bus_y)
            )
        if proposed_tiles & blocked_for_bus:
            continue
        lane_actions: dict[str, tuple[str, ...]] = {}
        lane_dependencies: dict[int, str] = {}
        for endpoint_id, endpoint in sorted(
            item_endpoints.items(),
            key=lambda value: (
                value[1].position.x,
                value[1].position.y,
                value[0],
            ),
        ):
            source_action = add(
                "fast-inserter",
                "fast-inserter",
                endpoint.egress_inserter_position,
                Direction.NORTH,
                f"source:{item}",
                block_id=f"input-bus-{item}",
            )
            action_ids = [source_action]
            previous_action = source_action
            source_x, source_y = position_tile(endpoint.egress_belt_position)
            for y in range(source_y, bus_y):
                belt_action = add(
                    "transport-belt",
                    "transport-belt",
                    Position(source_x + 0.5, y + 0.5),
                    Direction.SOUTH,
                    f"route:{item}",
                    depends_on=(previous_action,),
                    block_id=f"input-bus-{item}",
                )
                action_ids.append(belt_action)
                previous_action = belt_action
            lane_actions[endpoint_id] = tuple(action_ids)
            lane_dependencies[source_x] = previous_action
        bus_actions: dict[int, str] = {}
        previous_bus_action = ""
        for x in range(minimum_x, bus_end_x + 1):
            dependencies = tuple(
                value
                for value in (
                    previous_bus_action,
                    lane_dependencies.get(x, ""),
                )
                if value
            )
            bus_action = add(
                "transport-belt",
                "transport-belt",
                Position(x + 0.5, bus_y + 0.5),
                Direction.EAST,
                f"route:{item}",
                depends_on=dependencies,
                block_id=f"input-bus-{item}",
            )
            bus_actions[x] = bus_action
            previous_bus_action = bus_action
        branch_reservations = {
            tile
            for reserved in branch_reservations_by_target.values()
            for tile in reserved
        }
        routing_blocked.update(proposed_tiles | branch_reservations)
        all_source_reserved.update(branch_reservations)
        for target_key, reserved in branch_reservations_by_target.items():
            source_reservations[
                f"input-bus:{item}:{target_key[0]}:{target_key[1]}"
            ] = reserved
        fixed_input_buses[item] = {
            "bus_y": bus_y,
            "branch_x_by_target": branch_x_by_target,
            "bus_actions": bus_actions,
            "lane_actions": lane_actions,
            "branch_reservations_by_target": (
                branch_reservations_by_target
            ),
        }
    source_use_count: Counter[str] = Counter()
    used_source_chests: dict[str, set[str]] = defaultdict(set)
    target_use_count: Counter[str] = Counter()
    source_route_sources: dict[str, list[tuple[Position, str]]] = defaultdict(list)
    terminal_route_tails: dict[
        tuple[str, str, str],
        dict[tuple[int, int], tuple[Position, tuple[str, ...]]],
    ] = defaultdict(dict)
    completed_bus_routes: dict[
        tuple[str, str, str],
        tuple[str, ...],
    ] = {}
    material_flows: list[MaterialFlow] = []
    for index, flow in enumerate(flow_specs, start=1):
        flow_id = f"flow-{index:03d}-{flow['item']}"
        port_key = str(flow["port"]["id"])
        bus_context = (
            fixed_input_buses.get(str(flow["item"]))
            if flow["source_endpoint"]
            else None
        )
        bus_route_key = (
            (
                str(flow["item"]),
                str(flow["target_block"]),
                port_key,
            )
            if bus_context is not None
            else None
        )
        if (
            bus_route_key is not None
            and bus_route_key in completed_bus_routes
        ):
            material_flows.append(
                MaterialFlow(
                    flow_id,
                    str(flow["item"]),
                    float(flow["rate"]),
                    str(flow["source_endpoint"]),
                    "",
                    str(flow["target_block"]),
                    port_key,
                    completed_bus_routes[bus_route_key],
                )
            )
            continue
        target_use_count[port_key] += 1
        target_position = flow["port"]["position"]
        target = Position(
            target_position.x,
            target_position.y,
        )
        source_key = (
            f"input-bus:{flow['item']}:{flow['target_block']}:{port_key}"
            if bus_context is not None
            else str(flow["source_endpoint"] or flow["source_block"])
        )
        terminal_merge_key = (
            (
                str(flow["item"]),
                str(flow["target_block"]),
                port_key,
            )
            if bus_context is None
            else None
        )
        terminal_network = (
            terminal_route_tails[terminal_merge_key]
            if terminal_merge_key is not None
            else {}
        )
        use_index = source_use_count[source_key]
        source_use_count[source_key] += 1
        if bus_context is not None and bus_route_key is not None:
            branch_x = bus_context["branch_x_by_target"][
                (
                    str(flow["target_block"]),
                    port_key,
                )
            ]
            source_position = Position(
                branch_x + 0.5,
                bus_context["bus_y"] + 0.5,
            )
            source_dependency = bus_context["bus_actions"][branch_x]
            source_block_id = str(flow["target_block"])
        elif flow["source_endpoint"]:
            source_position = flow["source"].position
            source_dependency = ""
            source_block_id = str(flow["target_block"])
        else:
            source_chests = (
                [flow["source_chest"]]
                if flow.get("source_chest") is not None
                else flow["source"]["output_chests"]
            )
            available_chests = [
                value
                for value in source_chests
                if str(value["action_id"]) not in used_source_chests[source_key]
            ]
            source_chest = min(
                available_chests or source_chests,
                key=lambda value: (
                    position_distance(value["position"], target),
                    value["position"].x,
                    value["position"].y,
                    str(value["action_id"]),
                ),
            )
            dedicated_source = bool(available_chests)
            if dedicated_source:
                used_source_chests[source_key].add(str(source_chest["action_id"]))
            source_position = source_chest["position"]
            source_dependency = str(source_chest["action_id"])
            source_block_id = str(flow["source_block"])
        should_branch = bool(
            bus_context is None
            and
            flow["source_endpoint"]
            and flow["source"].egress_inserter_position is not None
            and flow["source"].egress_belt_position is not None
        )
        if not flow["source_endpoint"]:
            should_branch = not dedicated_source
        branched_source = bus_context is not None
        if use_index > 0 and should_branch and source_route_sources.get(source_key):
            branch_candidates = [
                value
                for value in source_route_sources[source_key]
                if any(
                    position_tile(value[0].offset(dx, dy)) not in occupied
                    and position_tile(value[0].offset(dx * 2, dy * 2)) not in occupied
                    and position_tile(value[0].offset(dx * 2, dy * 2))
                    not in routing_blocked
                    for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0))
                )
            ]
            source_position, source_dependency = min(
                branch_candidates or source_route_sources[source_key],
                key=lambda value: (
                    position_distance(value[0], target),
                    value[0].x,
                    value[0].y,
                    value[1],
                ),
            )
            branched_source = True
        choices: tuple[tuple[Position, Position, int], ...] = (
            (source_position.offset(1, 0), source_position.offset(2, 0), Direction.WEST),
            (source_position.offset(0, 1), source_position.offset(0, 2), Direction.NORTH),
            (source_position.offset(0, -1), source_position.offset(0, -2), Direction.SOUTH),
            (source_position.offset(-1, 0), source_position.offset(-2, 0), Direction.EAST),
        )
        if bus_context is not None:
            choices = (
                (choices[1], choices[0], choices[3], choices[2])
                if target.y >= source_position.y
                else (choices[2], choices[0], choices[3], choices[1])
            )
        if flow["source_endpoint"] and not branched_source:
            endpoint = flow["source"]
            if (
                endpoint.egress_inserter_position is not None
                and endpoint.egress_belt_position is not None
            ):
                outward_direction = (
                    endpoint.egress_direction
                    if endpoint.egress_direction is not None
                    else endpoint.direction
                )
                inserter_direction = {
                    Direction.NORTH: Direction.SOUTH,
                    Direction.EAST: Direction.WEST,
                    Direction.SOUTH: Direction.NORTH,
                    Direction.WEST: Direction.EAST,
                }.get(outward_direction, Direction.WEST)
                choices = (
                    (
                        endpoint.egress_inserter_position,
                        endpoint.egress_belt_position,
                        inserter_direction,
                    ),
                )
        if (
            flow["source_endpoint"]
            and len(choices) > 1
            and source_position.y - target.y > 12
        ):
            choices = (
                choices[3],
                choices[2],
                choices[0],
                choices[1],
            )
        route_actions: list[str] = []
        route_belt_sources: list[tuple[Position, str]] = []
        route_belt_chain: list[tuple[Position, str]] = []
        route_attempts: list[dict[str, Any]] = []
        if terminal_network:
            belt_targets = [
                value[0]
                for _, value in sorted(
                    terminal_network.items(),
                    key=lambda item: (
                        position_distance(source_position, item[1][0]),
                        item[0][1],
                        item[0][0],
                    ),
                )[:16]
            ]
        else:
            belt_targets = [target]
        target_candidates: list[tuple[Position, Position]] = []
        for belt_target in belt_targets:
            for dx, dy in ((-1, 0), (0, -1), (0, 1), (1, 0)):
                approach = belt_target.offset(dx, dy)
                if (
                    position_tile(approach) not in occupied
                    and position_tile(approach) not in routing_blocked
                ):
                    target_candidates.append((approach, belt_target))
            if not terminal_network:
                target_candidates.append((belt_target, belt_target))
        target_candidates = sorted(
            {
                (
                    position_tile(candidate_target),
                    position_tile(belt_target),
                ): (candidate_target, belt_target)
                for candidate_target, belt_target in target_candidates
            }.values(),
            key=lambda value: (
                position_distance(source_position, value[0]),
                position_distance(value[0], value[1]),
                value[0].y,
                value[0].x,
                value[1].y,
                value[1].x,
            ),
        )[:4]
        selected_route = None
        selected_route_score: tuple[Any, ...] | None = None
        own_reserved = source_reservations.get(source_key, set())
        own_target_reserved = target_reservations.get(port_key, set())
        incompatible_belt_exits = {
            tile
            for tile, materials in belt_exit_materials.items()
            if any(material != str(flow["item"]) for material in materials)
        }
        for candidate_target, belt_target in target_candidates:
            for inserter_position, start, direction in choices:
                if (
                    position_tile(candidate_target) == position_tile(inserter_position)
                    or position_tile(belt_target) == position_tile(inserter_position)
                    or position_tile(inserter_position) in occupied
                    or position_tile(start) in occupied
                    or position_tile(inserter_position) in site_blocked
                    or position_tile(start) in site_blocked
                    or position_tile(candidate_target) in site_blocked
                    or position_tile(start) in incompatible_belt_exits
                    or position_tile(candidate_target)
                    in incompatible_belt_exits
                    or (
                        position_tile(inserter_position) in routing_blocked
                        and position_tile(inserter_position) not in own_reserved
                    )
                    or (
                        position_tile(start) in routing_blocked
                        and position_tile(start) not in own_reserved
                    )
                ):
                    route_attempts.append(
                        {
                            "target": position_tile(candidate_target),
                            "inserter": position_tile(inserter_position),
                            "start": position_tile(start),
                            "blocked": True,
                        }
                    )
                    continue
                source_tile = position_tile(source_position)
                start_tile = position_tile(start)
                escape_dx = max(-1, min(1, start_tile[0] - source_tile[0]))
                escape_dy = max(-1, min(1, start_tile[1] - source_tile[1]))
                escape_length = (
                    6
                    if flow["source_endpoint"]
                    else max(5, column_spacing - 11)
                    if (escape_dx, escape_dy) == (1, 0)
                    else 2
                )
                allowed_escape = {
                    (
                        source_tile[0] + escape_dx * distance,
                        source_tile[1] + escape_dy * distance,
                    )
                    for distance in range(1, escape_length + 1)
                }
                usable_source_reservation = (
                    allowed_escape
                    if flow["source_endpoint"]
                    else own_reserved
                )
                compatible_source_reservation = (
                    mergeable_endpoint_reservations.get(
                        str(flow["item"]),
                        set(),
                    )
                    if flow["source_endpoint"]
                    else set()
                )
                path_blocked = (
                    (
                        routing_blocked
                        - (
                            allowed_escape
                            - occupied
                            - machine_footprint_tiles
                        )
                        - (
                            usable_source_reservation
                            - occupied
                            - machine_footprint_tiles
                        )
                        - (
                            compatible_source_reservation
                            - occupied
                            - machine_footprint_tiles
                        )
                        - (
                            own_target_reserved
                            - occupied
                            - machine_footprint_tiles
                        )
                        - {
                            position_tile(candidate_target),
                            position_tile(start),
                        }
                    )
                    | {position_tile(inserter_position)}
                    | site_blocked
                    | incompatible_belt_exits
                )
                if flow["source_endpoint"]:
                    horizontal_distance = abs(
                        candidate_target.x - start.x
                    )
                    vertical_distance = abs(
                        candidate_target.y - start.y
                    )
                    preferred_variants: tuple[int, ...] = (
                        (0, 6, 5, 4, 3)
                        if vertical_distance >= horizontal_distance
                        else (0, 4, 3, 6, 5)
                    )
                else:
                    preferred_variants = (
                        (1, 0)
                        if depth_by_block[str(flow["target_block"])]
                        == maximum_depth
                        else (0,)
                    )
                route_limit = maximum_route_tiles(
                    start,
                    candidate_target,
                )
                if route_variant:
                    mixed_seed = (
                        route_variant * 1_103_515_245
                        + index * 12_345
                        + route_variant * index * 97
                    ) & 0x7FFFFFFF
                    seeded_variant = (mixed_seed >> (index % 11)) % 7
                    preferred_variants = tuple(
                        dict.fromkeys(
                            (
                                seeded_variant,
                                *preferred_variants,
                            )
                        )
                    )
                candidate_path: list[Position] = []
                for candidate_variant in preferred_variants:
                    candidate_path = bounded_path_via(
                        start,
                        candidate_target,
                        path_blocked,
                        route_limit,
                        candidate_variant,
                        prefer_goal=True,
                    )
                    if candidate_path:
                        break
                if candidate_path and len(candidate_path) > route_limit:
                    candidate_path = []
                if not candidate_path:
                    direct_path = bounded_path(
                        start,
                        candidate_target,
                        set(),
                        route_limit,
                        prefer_goal=True,
                    )
                    if all(
                        (
                            entity_by_position.get(position_tile(position)) is None
                            or position_tile(position) == position_tile(candidate_target)
                        )
                        and position_tile(position) not in machine_footprint_tiles
                        and position_tile(position) not in site_blocked
                        and position_tile(position) != position_tile(inserter_position)
                        and position_tile(position) not in incompatible_belt_exits
                        and (
                            position_tile(position) not in all_source_reserved
                            or position_tile(position) in allowed_escape
                            or position_tile(position) in usable_source_reservation
                            or position_tile(position)
                            in compatible_source_reservation
                        )
                        and (
                            position_tile(position) not in all_target_reserved
                            or position_tile(position) in own_target_reserved
                        )
                        for position in direct_path
                    ):
                        candidate_path = direct_path
                underground_route = None
                underground_entity = catalog.entities.get(
                    "underground-belt"
                )
                if (
                    not candidate_path
                    and underground_entity is not None
                    and underground_entity.available
                    and "underground-belt" in catalog.items
                ):
                    underground_route = (
                        bounded_path_with_underground(
                            start,
                            candidate_target,
                            path_blocked,
                            route_limit,
                            tunnel_occupancy=underground_tunnels,
                        )
                    )
                if not candidate_path and underground_route is None:
                    route_attempts.append(
                        {
                            "target": position_tile(candidate_target),
                            "inserter": position_tile(inserter_position),
                            "start": position_tile(start),
                            "blocked": False,
                        }
                    )
                    continue
                candidate_route = (
                    belt_target,
                    inserter_position,
                    direction,
                    candidate_path,
                    underground_route,
                )
                route_step_count = (
                    len(underground_route.steps)
                    if underground_route is not None
                    else len(candidate_path)
                )
                downstream_action_count = len(
                    terminal_network.get(
                        position_tile(belt_target),
                        (belt_target, ()),
                    )[1]
                )
                candidate_score = (
                    route_step_count + downstream_action_count,
                    route_step_count,
                    position_tile(candidate_target)[1],
                    position_tile(candidate_target)[0],
                    position_tile(inserter_position)[1],
                    position_tile(inserter_position)[0],
                    int(direction),
                )
                if (
                    selected_route_score is None
                    or candidate_score < selected_route_score
                ):
                    selected_route = candidate_route
                    selected_route_score = candidate_score
                if not terminal_network:
                    break
            if selected_route is not None and not terminal_network:
                break
        if selected_route is None:
            neighbor_state = {
                str(tile): tile in routing_blocked
                for tile in (
                    (position_tile(target)[0] + 1, position_tile(target)[1]),
                    (position_tile(target)[0] - 1, position_tile(target)[1]),
                    (position_tile(target)[0], position_tile(target)[1] + 1),
                    (position_tile(target)[0], position_tile(target)[1] - 1),
                )
            }
            raise ValueError(
                f"could not route {flow['item']} from {source_key} "
                f"to {flow['target_block']} at {position_tile(target)}; "
                f"target neighbors={neighbor_state}; attempts={route_attempts}"
            )
        (
            target,
            inserter_position,
            direction,
            path,
            underground_route,
        ) = selected_route
        if underground_route is not None:
            underground_tunnels.update(
                underground_tunnel_occupancy(
                    underground_route.steps
                )
            )
        selected_downstream = (
            terminal_network.get(position_tile(target), (target, ()))[1]
            if terminal_network
            else ()
        )
        dependencies = (source_dependency,) if source_dependency else ()
        source_action = add(
            "fast-inserter",
            "fast-inserter",
            inserter_position,
            direction,
            f"source:{flow['item']}",
            depends_on=dependencies,
            block_id=source_block_id,
            flow_id=flow_id,
            filter_item=(
                str(flow["item"]) if flow["source_endpoint"] else ""
            ),
        )
        route_actions.append(source_action)
        previous_action = source_action
        route_steps: list[BeltRouteStep] = []
        if underground_route is not None:
            route_steps.extend(underground_route.steps)
        else:
            route_steps.extend(
                BeltRouteStep(position)
                for position in path
            )
        for path_index, route_step in enumerate(route_steps):
            position = route_step.position
            route_entity = route_step.entity
            belt_to_ground_type = route_step.belt_to_ground_type
            if route_step.direction is not None:
                belt_direction = route_step.direction
            elif path_index + 1 < len(route_steps):
                belt_direction = direction_between(
                    position_tile(position),
                    position_tile(route_steps[path_index + 1].position),
                )
            elif position_tile(position) != position_tile(target):
                belt_direction = direction_between(
                    position_tile(position),
                    position_tile(target),
                )
            elif path_index > 0:
                belt_direction = direction_between(
                    position_tile(route_steps[path_index - 1].position),
                    position_tile(position),
                )
            else:
                belt_direction = Direction.EAST
            belt_action = add(
                route_entity,
                route_entity,
                position,
                belt_direction,
                f"route:{flow['item']}",
                depends_on=(previous_action,),
                block_id=str(flow["target_block"]),
                flow_id=flow_id,
                port_id=str(flow["port"]["id"]),
                belt_to_ground_type=belt_to_ground_type,
            )
            route_actions.append(belt_action)
            route_belt_chain.append((position, belt_action))
            if route_entity == "transport-belt":
                route_belt_sources.append((position, belt_action))
            previous_action = belt_action
        new_route_belt_chain = list(route_belt_chain)
        target_action = action_by_position.get(position_tile(target))
        if selected_downstream:
            for action_id in selected_downstream:
                if action_id not in route_actions:
                    route_actions.append(action_id)
            route_belt_sources.append((target, selected_downstream[0]))
            route_belt_chain.append((target, selected_downstream[0]))
        elif target_action and target_action not in route_actions:
            route_actions.append(target_action)
            route_belt_sources.append((target, target_action))
            route_belt_chain.append((target, target_action))
        if terminal_merge_key is not None:
            downstream = selected_downstream or (
                (target_action,) if target_action else ()
            )
            if downstream:
                terminal_network.setdefault(
                    position_tile(target),
                    (target, tuple(downstream)),
                )
            new_action_ids = [
                action_id
                for _, action_id in new_route_belt_chain
            ]
            branch_action_ids = {
                action_id
                for _, action_id in route_belt_sources
            }
            for source_index, (position, action_id) in enumerate(
                new_route_belt_chain
            ):
                if action_id not in branch_action_ids:
                    continue
                terminal_network[position_tile(position)] = (
                    position,
                    tuple(new_action_ids[source_index:])
                    + tuple(downstream),
                )
        routing_blocked.add(position_tile(inserter_position))
        routing_blocked.update(
            position_tile(step.position)
            for step in route_steps
        )
        source_route_sources[source_key].extend(route_belt_sources)
        flow_action_ids = tuple(dict.fromkeys(route_actions))
        if bus_route_key is not None:
            completed_bus_routes[bus_route_key] = flow_action_ids
        material_flows.append(
            MaterialFlow(
                flow_id,
                str(flow["item"]),
                float(flow["rate"]),
                str(flow["source_endpoint"]),
                str(flow["source_block"]),
                str(flow["target_block"]),
                str(flow["port"]["id"]),
                flow_action_ids,
            )
        )
    pole_spec = catalog.entities.get("medium-electric-pole")
    supply_distance = (
        pole_spec.supply_area_distance
        if pole_spec is not None
        and pole_spec.supply_area_distance > 0
        else 3.5
    )
    wire_distance = max(
        4.0,
        (
            pole_spec.max_wire_distance
            if pole_spec is not None
            and pole_spec.max_wire_distance > 0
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
        for action in actions
        if action.type == "build"
        and str(action.payload.get("entity", "")) in consumer_names
        and action.payload.get("position") is not None
    ]
    network_positions = list(
        dict.fromkeys(existing_power_anchors or (power_anchor,))
    )
    planned_pole_action_by_tile: dict[tuple[int, int], str] = {}
    def has_supply(position: Position) -> bool:
        return any(
            abs(position.x - pole.x) <= supply_distance
            and abs(position.y - pole.y) <= supply_distance
            for pole in network_positions
        )
    remaining_consumers = list(power_consumers)
    while True:
        uncovered = [
            consumer
            for consumer in remaining_consumers
            if not has_supply(consumer[0])
        ]
        if not uncovered:
            break
        target, block_id, action_id = min(
            uncovered,
            key=lambda consumer: (
                min(
                    position_distance(consumer[0], pole)
                    for pole in network_positions
                ),
                consumer[1],
                consumer[0].y,
                consumer[0].x,
                consumer[2],
            ),
        )
        radius = math.floor(supply_distance)
        candidates = [
            Position(
                math.floor(target.x) + offset_x + 0.5,
                math.floor(target.y) + offset_y + 0.5,
            )
            for offset_y in range(-radius, radius + 1)
            for offset_x in range(-radius, radius + 1)
            if (
                abs(offset_x) <= supply_distance
                and abs(offset_y) <= supply_distance
            )
            and (
                math.floor(target.x) + offset_x,
                math.floor(target.y) + offset_y,
            )
            not in routing_blocked
        ]
        candidates.sort(
            key=lambda candidate: (
                min(
                    position_distance(candidate, pole)
                    for pole in network_positions
                ),
                position_distance(candidate, target),
                candidate.y,
                candidate.x,
            )
        )
        selected_path: list[Position] = []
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
                    break
            if selected_path:
                break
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
            pole_action = add(
                "medium-electric-pole",
                "medium-electric-pole",
                point,
                0,
                "power",
                depends_on=(
                    (previous_action,) if previous_action else ()
                ),
                block_id=block_id,
            )
            placed = Position(
                math.floor(point.x) + 0.5,
                math.floor(point.y) + 0.5,
            )
            network_positions.append(placed)
            routing_blocked.add(position_tile(placed))
            planned_pole_action_by_tile[position_tile(placed)] = pole_action
            previous_action = pole_action
        if not has_supply(target):
            raise ValueError(
                f"electric pole chain does not cover {action_id} "
                f"at {target.x},{target.y}"
            )
    blocks: list[ProductionBlock] = []
    for recipe_name in sorted(
        block_specs,
        key=lambda name: (block_specs[name]["depth"], name),
    ):
        spec = block_specs[recipe_name]
        production_node: ProductionNode = spec["node"]
        block_id = str(spec["id"])
        positions = [
            Position.from_dict(action.payload.get("position"))
            for action in actions
            if action.payload.get("block_id") == block_id
        ]
        input_rates = {
            ingredient.name: production_node.crafts_per_minute * ingredient.amount
            for ingredient in production_node.recipe.ingredients
        }
        output_rates = {
            product.name: production_node.crafts_per_minute * product.amount
            for product in production_node.recipe.products
        }
        blocks.append(
            ProductionBlock(
                block_id,
                recipe_name,
                production_node.machine.name,
                production_node.machine_count,
                int(spec["depth"]),
                spec["anchor"],
                input_rates,
                output_rates,
                tuple(
                    {
                        "id": port["id"],
                        "item": port["item"],
                        "rate_per_minute": port["rate_per_minute"],
                        "kind": port["kind"],
                    }
                    for port in spec["ports"]
                ),
                tuple(dict.fromkeys(action_ids_by_block[block_id])),
                {
                    "left_top_x": min(item.x for item in positions) - 1,
                    "left_top_y": min(item.y for item in positions) - 1,
                    "right_bottom_x": max(item.x for item in positions) + 1,
                    "right_bottom_y": max(item.y for item in positions) + 1,
                },
            )
        )
    validate_dedicated_belt_connections(actions)
    return (
        anchor,
        tuple(actions),
        tuple(previews),
        required,
        tuple(blocks),
        tuple(material_flows),
    )
