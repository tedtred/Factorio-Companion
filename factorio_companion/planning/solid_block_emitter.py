from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from factorio_companion.geometry.routing import position_tile
from factorio_companion.models import Direction, Position

from .solid_geometry import solid_depth_layout
from .solid_layout_state import SolidLayoutState
from .types import ProductionNode


def prepare_block_specs(
    nodes: list[ProductionNode],
    anchor: Position,
    column_spacing: int,
) -> tuple[
    dict[str, ProductionNode],
    dict[str, dict[str, Any]],
    int,
]:
    product_node = {
        product.name: node for node in nodes for product in node.recipe.products
    }
    depth_by_recipe, depth_x_offsets, _ = solid_depth_layout(
        nodes,
        column_spacing,
    )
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
                round(anchor.y) + round(((len(depth_rows) - 1) / 2 - row) * 80)
                if len(depth_rows) > 1
                else round(anchor.y)
            )
            center = Position(round(anchor.x) + depth_x_offsets[depth], row_y)
            block_specs[node.recipe.name] = {
                "id": block_id,
                "node": node,
                "depth": depth,
                "anchor": center,
                "centers": [
                    center.offset(
                        index * (12 if len(node.recipe.ingredients) >= 3 else 7),
                        0,
                    )
                    for index in range(node.machine_count)
                ],
                "ports": [],
                "output_chests": [],
            }
    return product_node, block_specs, maximum_depth


def emit_production_blocks(
    state: SolidLayoutState,
    block_specs: dict[str, dict[str, Any]],
) -> None:
    for recipe_name in sorted(
        block_specs,
        key=lambda name: (block_specs[name]["depth"], name),
    ):
        _emit_production_block(state, recipe_name, block_specs[recipe_name])


def _emit_production_block(
    state: SolidLayoutState,
    recipe_name: str,
    spec: dict[str, Any],
) -> None:
    block_node: ProductionNode = spec["node"]
    block_id = str(spec["id"])
    centers: list[Position] = spec["centers"]
    machine_actions = [
        state.add(
            block_node.machine.name,
            block_node.machine.item,
            center,
            0,
            f"machine:{recipe_name}",
            recipe=recipe_name,
            block_id=block_id,
        )
        for center in centers
    ]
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
        key=lambda ingredient: (-input_rates[ingredient.name], ingredient.name),
    )
    port_kinds = _port_kinds(len(ordered_ingredients))
    if len(ordered_ingredients) > 5 and len(centers) != 1:
        raise ValueError(
            f"{recipe_name} needs {len(centers)} radial cells; "
            "reduce the approved batch rate"
        )
    belt_left = round(centers[0].x) - 12
    belt_right = round(centers[-1].x) + 3
    for port_index, ingredient in enumerate(ordered_ingredients):
        _emit_input_port(
            state,
            spec,
            block_node,
            recipe_name,
            block_id,
            centers,
            machine_actions,
            ingredient,
            input_rates[ingredient.name],
            port_kinds[port_index],
            port_index,
            belt_left,
            belt_right,
            len(ordered_ingredients),
        )
    _emit_outputs(
        state,
        spec,
        recipe_name,
        block_id,
        centers,
        machine_actions,
        output_rate,
        len(ordered_ingredients),
    )


def _port_kinds(ingredient_count: int) -> tuple[str, ...]:
    if ingredient_count == 1:
        return ("north-near",)
    if ingredient_count == 2:
        return ("north-near", "north-far")
    if ingredient_count == 3:
        return ("north-near", "north-far", "south-near")
    if ingredient_count == 4:
        return ("north-near", "north-far", "south-near", "south-far")
    if ingredient_count == 5:
        return (
            "north-near",
            "north-far",
            "south-near",
            "south-far",
            "west-near",
        )
    return (
        "radial-north-left",
        "radial-north-center",
        "radial-north-right",
        "radial-south-left",
        "radial-south-center",
        "radial-south-right",
        "radial-west-top",
        "radial-west-center",
    )


def _emit_input_port(
    state: SolidLayoutState,
    spec: dict[str, Any],
    block_node: ProductionNode,
    recipe_name: str,
    block_id: str,
    centers: list[Position],
    machine_actions: list[str],
    ingredient: Any,
    input_rate: float,
    kind: str,
    port_index: int,
    belt_left: int,
    belt_right: int,
    ingredient_count: int,
) -> None:
    port_id = f"{block_id}-port-{port_index + 1}"
    if kind.startswith("radial-"):
        _emit_radial_input(
            state,
            spec,
            centers[0],
            machine_actions[0],
            ingredient.name,
            input_rate,
            kind,
            port_id,
            block_id,
        )
        return
    geometry = _linear_port_geometry(kind, centers[0], ingredient_count)
    if geometry is None:
        _emit_west_input(
            state,
            spec,
            centers,
            machine_actions,
            ingredient.name,
            input_rate,
            kind,
            port_id,
            block_id,
        )
        return
    belt_y, inserter_y, inserter_name, inserter_direction, belt_direction, offsets = (
        geometry
    )
    for x in range(belt_left, belt_right + 1):
        state.add(
            "transport-belt",
            "transport-belt",
            Position(x, belt_y),
            belt_direction,
            f"input:{ingredient.name}",
            block_id=block_id,
            port_id=port_id,
        )
    per_machine_rate = input_rate / block_node.machine_count
    capacity = 60.0 if inserter_name == "long-handed-inserter" else 120.0
    needed_inserters = max(1, math.ceil(per_machine_rate / capacity))
    if needed_inserters > len(offsets):
        raise ValueError(
            f"{recipe_name} {kind} port needs {needed_inserters} inserters "
            f"but the cell supports {len(offsets)}"
        )
    for machine_index, center in enumerate(centers):
        for offset in offsets[:needed_inserters]:
            belt_action = state.action_by_position[
                position_tile(Position(round(center.x) + offset, belt_y))
            ]
            state.add(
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
            "rate_per_minute": input_rate,
            "kind": kind,
            "position": Position(
                belt_right if belt_direction == Direction.WEST else belt_left,
                belt_y,
            ),
            "alternate_position": Position(
                belt_left if belt_direction == Direction.WEST else belt_right,
                belt_y,
            ),
            "route_positions": tuple(
                Position(x, belt_y) for x in range(belt_left, belt_right + 1)
            ),
        }
    )


def _linear_port_geometry(
    kind: str,
    center: Position,
    ingredient_count: int,
) -> tuple[int, int, str, int, int, tuple[int, ...]] | None:
    if kind == "north-near":
        return (
            round(center.y) - 3,
            round(center.y) - 2,
            "fast-inserter",
            Direction.NORTH,
            Direction.EAST,
            (-1, 0, 1) if ingredient_count == 1 else (-1, 0),
        )
    if kind == "north-far":
        return (
            round(center.y) - 4,
            round(center.y) - 2,
            "long-handed-inserter",
            Direction.NORTH,
            Direction.EAST,
            (1,),
        )
    if kind == "south-far":
        return (
            round(center.y) + 4,
            round(center.y) + 2,
            "long-handed-inserter",
            Direction.SOUTH,
            Direction.EAST,
            (1,),
        )
    if kind == "south-near":
        return (
            round(center.y) + 3,
            round(center.y) + 2,
            "fast-inserter",
            Direction.SOUTH,
            Direction.EAST,
            (-1, 0),
        )
    return None


def _emit_radial_input(
    state: SolidLayoutState,
    spec: dict[str, Any],
    center: Position,
    machine_action: str,
    item: str,
    input_rate: float,
    kind: str,
    port_id: str,
    block_id: str,
) -> None:
    radial_slots = {
        "radial-north-left": ((-1, -2), (-1, -3), Direction.NORTH, Direction.SOUTH),
        "radial-north-center": ((0, -2), (0, -3), Direction.NORTH, Direction.SOUTH),
        "radial-north-right": ((1, -2), (1, -3), Direction.NORTH, Direction.SOUTH),
        "radial-south-left": ((-1, 2), (-1, 3), Direction.SOUTH, Direction.NORTH),
        "radial-south-center": ((0, 2), (0, 3), Direction.SOUTH, Direction.NORTH),
        "radial-south-right": ((1, 2), (1, 3), Direction.SOUTH, Direction.NORTH),
        "radial-west-top": ((-2, -1), (-3, -1), Direction.WEST, Direction.EAST),
        "radial-west-center": ((-2, 0), (-3, 0), Direction.WEST, Direction.EAST),
    }
    inserter_offset, belt_offset, inserter_direction, belt_direction = radial_slots[
        kind
    ]
    belt_position = center.offset(*belt_offset)
    belt_action = state.add(
        "transport-belt",
        "transport-belt",
        belt_position,
        belt_direction,
        f"input:{item}",
        block_id=block_id,
        port_id=port_id,
    )
    state.add(
        "fast-inserter",
        "fast-inserter",
        center.offset(*inserter_offset),
        inserter_direction,
        f"feed:{item}",
        depends_on=(machine_action, belt_action),
        block_id=block_id,
        port_id=port_id,
    )
    spec["ports"].append(
        {
            "id": port_id,
            "item": item,
            "rate_per_minute": input_rate,
            "kind": kind,
            "position": belt_position,
            "alternate_position": belt_position,
            "route_positions": (belt_position,),
        }
    )


def _emit_west_input(
    state: SolidLayoutState,
    spec: dict[str, Any],
    centers: list[Position],
    machine_actions: list[str],
    item: str,
    input_rate: float,
    kind: str,
    port_id: str,
    block_id: str,
) -> None:
    belt_x = round(centers[0].x) - 3
    belt_top = round(centers[0].y) - 3
    belt_bottom = round(centers[0].y) + 3
    for y in range(belt_top, belt_bottom + 1):
        state.add(
            "transport-belt",
            "transport-belt",
            Position(belt_x, y),
            Direction.SOUTH,
            f"input:{item}",
            block_id=block_id,
            port_id=port_id,
        )
    for machine_index, center in enumerate(centers):
        belt_action = state.action_by_position[
            position_tile(Position(round(center.x) - 3, round(center.y)))
        ]
        state.add(
            "fast-inserter",
            "fast-inserter",
            center.offset(-2, 0),
            Direction.WEST,
            f"feed:{item}",
            depends_on=(machine_actions[machine_index], belt_action),
            block_id=block_id,
            port_id=port_id,
        )
    spec["ports"].append(
        {
            "id": port_id,
            "item": item,
            "rate_per_minute": input_rate,
            "kind": kind,
            "position": Position(belt_x, belt_top),
            "alternate_position": Position(belt_x, belt_bottom),
            "route_positions": tuple(
                Position(belt_x, y) for y in range(belt_top, belt_bottom + 1)
            ),
        }
    )


def _emit_outputs(
    state: SolidLayoutState,
    spec: dict[str, Any],
    recipe_name: str,
    block_id: str,
    centers: list[Position],
    machine_actions: list[str],
    output_rate: float,
    ingredient_count: int,
) -> None:
    for machine_index, center in enumerate(centers):
        south_output = ingredient_count <= 2
        needed_output_inserters = max(
            1,
            math.ceil((output_rate / len(centers)) / 120.0),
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
            output_inserter = state.add(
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
            chest_action = state.add(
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
                    "egress_offset": (0, 1) if south_output else (1, 0),
                }
            )
