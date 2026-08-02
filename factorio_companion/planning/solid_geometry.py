from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any

from factorio_companion.contracts.models.world import (
    GoalSpec,
    InputEndpoint,
)
from factorio_companion.contracts.models.planning import (
    InputAllocation,
    PlanAction,
)
from factorio_companion.geometry.routing import (
    position_distance,
    site_belt_exit_tiles,
    site_blocker_tiles,
)
from factorio_companion.models import Position

from .types import ProductionNode


def solid_candidate_anchors(
    goal: GoalSpec,
    anchor: Position,
    nodes: list[ProductionNode],
    endpoints: tuple[InputEndpoint, ...],
    allocations: tuple[InputAllocation, ...],
    column_spacing: int,
    power_anchor: Position,
) -> tuple[Position, ...]:
    bounds = goal.constraints.get("construction_bounds")
    depths, depth_x_offsets, machine_span = solid_depth_layout(
        nodes,
        column_spacing,
    )
    rows_by_depth = Counter(depths[node.recipe.name] for node in nodes)
    maximum_rows = max(rows_by_depth.values(), default=1)
    footprint_width = max(
        96,
        machine_span + 40,
    )
    footprint_height = max(96, (maximum_rows - 1) * 80 + 64)
    half_height = footprint_height / 2
    if not isinstance(bounds, dict):
        offsets = (
            (0, 0),
            (128, 0),
            (128, -64),
            (128, 64),
            (64, 0),
            (0, -64),
            (0, 64),
            (64, -64),
            (64, 64),
            (0, -128),
            (0, 128),
            (-64, 0),
            (-64, -64),
            (-64, 64),
            (128, -128),
            (128, 128),
            (192, 0),
            (0, -192),
            (0, 192),
        )
        candidates = [anchor.offset(x, y) for x, y in offsets]
    else:
        area = dict(bounds.get("area") or bounds)
        try:
            left = float(area["left_top_x"])
            top = float(area["left_top_y"])
            right = float(area["right_bottom_x"])
            bottom = float(area["right_bottom_y"])
        except (KeyError, TypeError, ValueError):
            return (anchor,)

        minimum_x = left + 16
        maximum_x = right - footprint_width
        minimum_y = top + half_height
        maximum_y = bottom - half_height
        minimum_x_step = math.ceil((minimum_x - anchor.x) / 64)
        maximum_x_step = math.floor((maximum_x - anchor.x) / 64)
        minimum_y_step = math.ceil((minimum_y - anchor.y) / 64)
        maximum_y_step = math.floor((maximum_y - anchor.y) / 64)
        candidates = [
            anchor.offset(x_step * 64, y_step * 64)
            for x_step in range(minimum_x_step, maximum_x_step + 1)
            for y_step in range(minimum_y_step, maximum_y_step + 1)
        ]
        if not candidates:
            return (anchor,)

    blocked = site_blocker_tiles(goal.constraints.get("site_blockers") or [])
    blocked.update(site_belt_exit_tiles(goal.constraints.get("site_blockers") or []))
    allocated_ids = {
        allocation.endpoint_id
        for allocation in allocations
        if allocation.allocated_rate_per_minute > 0
    }
    sources = [endpoint for endpoint in endpoints if endpoint.id in allocated_ids]
    produced_items = {
        product.name for node in nodes for product in node.recipe.products
    }
    nodes_by_depth: dict[int, list[ProductionNode]] = defaultdict(list)
    for node in nodes:
        nodes_by_depth[depths[node.recipe.name]].append(node)
    for depth_nodes in nodes_by_depth.values():
        depth_nodes.sort(key=lambda item: item.recipe.name)

    target_offsets_by_item: dict[str, set[tuple[int, int]]] = defaultdict(set)
    for depth, depth_nodes in nodes_by_depth.items():
        for row, node in enumerate(depth_nodes):
            row_y_offset = (
                round(((len(depth_nodes) - 1) / 2 - row) * 80)
                if len(depth_nodes) > 1
                else 0
            )
            target_offset = (depth_x_offsets[depth], row_y_offset)
            for ingredient in node.recipe.ingredients:
                if ingredient.name not in produced_items:
                    target_offsets_by_item[ingredient.name].add(target_offset)

    def score(candidate: Position) -> tuple[float, ...]:
        footprint_left = math.floor(candidate.x) - 12
        footprint_right = math.ceil(candidate.x + footprint_width)
        footprint_top = math.floor(candidate.y - half_height)
        footprint_bottom = math.ceil(candidate.y + half_height)
        blocker_count = sum(
            1
            for x, y in blocked
            if footprint_left <= x <= footprint_right
            and footprint_top <= y <= footprint_bottom
        )
        clearance_margin = 64
        clearance_blocker_count = sum(
            1
            for x, y in blocked
            if footprint_left - clearance_margin
            <= x
            <= footprint_right + clearance_margin
            and footprint_top - clearance_margin
            <= y
            <= footprint_bottom + clearance_margin
        )
        source_distance = sum(
            min(
                (
                    position_distance(candidate.offset(*target_offset), source.position)
                    for target_offset in target_offsets_by_item.get(
                        source.item,
                        {(0, 0)},
                    )
                ),
                default=position_distance(candidate, source.position),
            )
            for source in sources
        )
        layout_center = candidate.offset(machine_span / 2, 0)
        return (
            float(blocker_count),
            float(clearance_blocker_count),
            source_distance + position_distance(layout_center, power_anchor),
            position_distance(candidate, anchor),
            candidate.y,
            candidate.x,
        )

    return tuple(sorted(candidates, key=score))


def solid_depth_layout(
    nodes: list[ProductionNode],
    column_spacing: int,
) -> tuple[dict[str, int], dict[int, int], int]:
    product_node = {
        product.name: node for node in nodes for product in node.recipe.products
    }
    depths: dict[str, int] = {}

    def depth(
        node: ProductionNode,
        path: frozenset[str] = frozenset(),
    ) -> int:
        cached = depths.get(node.recipe.name)
        if cached is not None:
            return cached
        if node.recipe.name in path:
            raise ValueError(f"cyclic recipe dependency at {node.recipe.name}")
        upstream = [
            product_node[ingredient.name]
            for ingredient in node.recipe.ingredients
            if ingredient.name in product_node
        ]
        value = (
            0
            if not upstream
            else 1 + max(depth(item, path | {node.recipe.name}) for item in upstream)
        )
        depths[node.recipe.name] = value
        return value

    for node in nodes:
        depth(node)
    spans_by_depth = {
        graph_depth: max(
            (node.machine_count - 1) * 7
            for node in nodes
            if depths[node.recipe.name] == graph_depth
        )
        for graph_depth in sorted(set(depths.values()))
    }
    offsets: dict[int, int] = {}
    cursor = 0
    for graph_depth in sorted(spans_by_depth):
        offsets[graph_depth] = cursor
        cursor += spans_by_depth[graph_depth] + column_spacing + 1
    machine_span = max(
        (
            offsets[graph_depth] + spans_by_depth[graph_depth]
            for graph_depth in spans_by_depth
        ),
        default=0,
    )
    return depths, offsets, machine_span


def validate_actions_in_bounds(
    actions: Iterable[PlanAction],
    bounds: Any,
) -> None:
    if not isinstance(bounds, dict):
        return
    area = dict(bounds.get("area") or bounds)
    try:
        left = float(area["left_top_x"])
        top = float(area["left_top_y"])
        right = float(area["right_bottom_x"])
        bottom = float(area["right_bottom_y"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("construction bounds are invalid") from None
    for action in actions:
        raw_position = action.payload.get("position")
        if not raw_position:
            continue
        position = Position.from_dict(raw_position)
        if (
            position.x < left
            or position.x > right
            or position.y < top
            or position.y > bottom
        ):
            raise ValueError(
                f"action {action.id} lies outside approved construction bounds"
            )


def construction_boundary_tiles(
    bounds: Any,
) -> set[tuple[int, int]]:
    if not isinstance(bounds, dict):
        return set()
    area = dict(bounds.get("area") or bounds)
    try:
        left = math.floor(float(area["left_top_x"])) - 1
        top = math.floor(float(area["left_top_y"])) - 1
        right = math.ceil(float(area["right_bottom_x"]))
        bottom = math.ceil(float(area["right_bottom_y"]))
    except (KeyError, TypeError, ValueError):
        return set()
    if right <= left or bottom <= top:
        return set()
    boundary = {(x, y) for x in range(left, right + 1) for y in (top, bottom)}
    boundary.update((x, y) for x in (left, right) for y in range(top + 1, bottom))
    return boundary
