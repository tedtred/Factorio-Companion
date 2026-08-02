from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

from factorio_companion.capabilities.site_support import (
    FAST_INSERTER_CHEST_RATE,
    SMELTING_INPUT_APPROACH_RUNWAY,
    SMELTING_OUTPUT_EGRESS_RUNWAY,
    position_tile,
    select_pole_name,
    site_blocked_tiles,
    site_transport_discharge_tiles,
    site_water_tiles,
)
from factorio_companion.capabilities.smelting_policy import (
    furnace_rate,
    output_rates,
    select_furnace_name,
    select_smelting_chest,
    smelting_endpoints,
    smelting_input,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.contracts.models.topology import PlanSketch
from factorio_companion.contracts.models.world import InputEndpoint
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import MachineSpec, PrototypeCatalog


@dataclass(frozen=True)
class SmeltingLayoutDraft:
    furnace_name: str
    chest_name: str
    pole_name: str
    furnace_spec: MachineSpec
    context: dict[str, Any]
    endpoints: tuple[InputEndpoint, ...]
    outputs: dict[str, float]
    batch_production: bool
    row_inputs: dict[str, str]
    furnace_rates: dict[str, float]
    even_furnace: bool
    counts: dict[str, int]
    bounds: dict[str, float]
    has_configured_layout_bounds: bool
    configured_center: object
    relevant_endpoints: tuple[InputEndpoint, ...]
    available_relevant_endpoints: tuple[InputEndpoint, ...]
    ordered_outputs: tuple[str, ...]
    compact_direct_outputs: bool
    lane_spacing: int
    row_spacing: int
    row_offsets: dict[str, int]
    collector_inserter_name: str
    output_machine_groups: dict[str, tuple[int, ...]]
    output_lane_offsets: dict[str, tuple[tuple[float, ...], ...]]
    output_collector_offsets: dict[str, tuple[float, ...]]
    output_contract_rates: dict[str, tuple[float, ...]]
    common_input_offset: float
    right_extent: float
    layout_edge_margin: int
    preferred_anchor_x: float
    center_y: float
    allow_natural_clearing: bool
    blocked_world: frozenset[tuple[int, int]]
    layout_height: int
    preferred_row_y: float


@dataclass(frozen=True)
class SmeltingLayout:
    draft: SmeltingLayoutDraft
    anchor_x: float
    row_y: float


def _planning_bounds(
    mission: MissionState,
) -> tuple[dict[str, float], bool]:
    zone = mission.envelope.expansion_zones[0]
    mission_bounds = dict(zone.get("area") or zone)
    configured = mission.spec.constraints.get("planning_bounds")
    bounds = {
        key: float(mission_bounds[key])
        for key in (
            "left_top_x",
            "left_top_y",
            "right_bottom_x",
            "right_bottom_y",
        )
    }
    has_configured = False
    if isinstance(configured, dict):
        normalized = {
            "left_top_x": configured.get("left_top_x", configured.get("left")),
            "left_top_y": configured.get("left_top_y", configured.get("top")),
            "right_bottom_x": configured.get("right_bottom_x", configured.get("right")),
            "right_bottom_y": configured.get(
                "right_bottom_y", configured.get("bottom")
            ),
        }
        if all(value is not None for value in normalized.values()):
            has_configured = True
            bounds = {
                "left_top_x": max(
                    float(mission_bounds["left_top_x"]),
                    float(normalized["left_top_x"]),
                ),
                "left_top_y": max(
                    float(mission_bounds["left_top_y"]),
                    float(normalized["left_top_y"]),
                ),
                "right_bottom_x": min(
                    float(mission_bounds["right_bottom_x"]),
                    float(normalized["right_bottom_x"]),
                ),
                "right_bottom_y": min(
                    float(mission_bounds["right_bottom_y"]),
                    float(normalized["right_bottom_y"]),
                ),
            }
    if (
        bounds["left_top_x"] >= bounds["right_bottom_x"]
        or bounds["left_top_y"] >= bounds["right_bottom_y"]
    ):
        raise MissionStrategyRequired(
            "the compact smelting planning bounds do not overlap the approved "
            "mission zone"
        )
    return bounds, has_configured


def _placement_sources(
    item: str,
    relevant: tuple[InputEndpoint, ...],
    available: tuple[InputEndpoint, ...],
) -> list[InputEndpoint]:
    usable = [endpoint for endpoint in available if endpoint.item == item]
    return usable or [endpoint for endpoint in relevant if endpoint.item == item]


def _ordered_rows(
    sketch: PlanSketch,
    outputs: dict[str, float],
    row_inputs: dict[str, str],
    relevant: tuple[InputEndpoint, ...],
    available: tuple[InputEndpoint, ...],
) -> tuple[tuple[str, ...], dict[str, int]]:
    source_x: dict[str, float] = {}
    source_y: dict[str, float] = {}
    source_port_y: dict[str, float] = {}
    for item in row_inputs.values():
        sources = _placement_sources(item, relevant, available)
        source_x[item] = sum(value.position.x for value in sources) / len(sources)
        source_y[item] = sum(value.position.y for value in sources) / len(sources)
        source_port_y[item] = sum(
            (
                value.egress_belt_position.y
                if value.egress_belt_position is not None
                else value.position.y
            )
            for value in sources
        ) / len(sources)
    source_aligned = bool(sketch.strategy_preferences.get("source_aligned_rows", False))
    ordered = tuple(
        sorted(
            outputs,
            key=lambda item: (
                source_port_y[row_inputs[item]]
                if source_aligned
                else source_x[row_inputs[item]],
                source_x[row_inputs[item]]
                if source_aligned
                else source_y[row_inputs[item]],
                item,
            ),
        )
    )
    row_spacing = 16
    offsets: dict[str, int] = {}
    first_port_y = source_port_y[row_inputs[ordered[0]]]
    previous_offset = -row_spacing
    for row_index, output_item in enumerate(ordered):
        desired_offset = (
            round(source_port_y[row_inputs[output_item]] - first_port_y)
            if source_aligned
            else row_index * row_spacing
        )
        offset = max(previous_offset + row_spacing, desired_offset)
        offsets[output_item] = offset
        previous_offset = offset
    return ordered, offsets


def _output_geometry(
    ordered_outputs: tuple[str, ...],
    outputs: dict[str, float],
    counts: dict[str, int],
    rates: dict[str, float],
    compact_direct: bool,
    collector_capacity: float,
    lane_spacing: int,
) -> tuple[
    dict[str, tuple[int, ...]],
    dict[str, tuple[tuple[float, ...], ...]],
    dict[str, tuple[float, ...]],
    dict[str, tuple[float, ...]],
]:
    machine_groups: dict[str, tuple[int, ...]] = {}
    lane_offsets: dict[str, tuple[tuple[float, ...], ...]] = {}
    collector_offsets: dict[str, tuple[float, ...]] = {}
    contract_rates: dict[str, tuple[float, ...]] = {}
    for item in ordered_outputs:
        collector_count = (
            counts[item]
            if compact_direct
            else min(
                counts[item], max(2, math.ceil(outputs[item] / collector_capacity))
            )
        )
        if compact_direct:
            lane_groups = tuple(
                (float(index * lane_spacing),) for index in range(counts[item])
            )
            item_collectors = tuple(group[0] for group in lane_groups)
            remaining = outputs[item]
            item_rates = [0.0] * collector_count
            for index in range(collector_count - 1, -1, -1):
                item_rates[index] = min(rates[item], remaining)
                remaining -= item_rates[index]
            if remaining > 1e-6:
                raise MissionStrategyRequired(
                    f"{item} compact output cells are short by {remaining:g}/min"
                )
            machine_groups[item] = (1,) * counts[item]
            lane_offsets[item] = lane_groups
            collector_offsets[item] = item_collectors
            contract_rates[item] = tuple(item_rates)
            continue
        base_group_size, larger_groups = divmod(counts[item], collector_count)
        group_sizes = tuple(
            base_group_size + (1 if index < larger_groups else 0)
            for index in range(collector_count)
        )
        if any(size <= 0 for size in group_sizes):
            raise MissionStrategyRequired(
                f"{item} needs more furnaces before its output can be partitioned "
                "into independent buffers"
            )
        cursor = 0.0
        item_lanes: list[tuple[float, ...]] = []
        item_collectors_list: list[float] = []
        for size in group_sizes:
            lanes = tuple(cursor + index * lane_spacing for index in range(size))
            collector_offset = lanes[-1] + 3
            item_lanes.append(lanes)
            item_collectors_list.append(collector_offset)
            cursor = collector_offset + 3
        remaining = outputs[item]
        item_rates = [0.0] * collector_count
        for index in range(collector_count - 1, -1, -1):
            group_capacity = group_sizes[index] * rates[item]
            item_rates[index] = min(group_capacity, remaining)
            remaining -= item_rates[index]
        if remaining > 1e-6:
            raise MissionStrategyRequired(
                f"{item} output groups are short by {remaining:g}/min"
            )
        machine_groups[item] = group_sizes
        lane_offsets[item] = tuple(item_lanes)
        collector_offsets[item] = tuple(item_collectors_list)
        contract_rates[item] = tuple(item_rates)
    return machine_groups, lane_offsets, collector_offsets, contract_rates


def _draft_layout(
    mission: MissionState,
    stage: MissionStage,
    snapshot: WorldSnapshot,
    catalog: PrototypeCatalog,
    sketch: PlanSketch,
    capabilities: CapabilitySnapshot,
) -> SmeltingLayoutDraft:
    furnace_name = select_furnace_name(capabilities)
    chest_name = select_smelting_chest(
        capabilities, str(sketch.strategy_preferences.get("output_chest", ""))
    )
    pole_name = select_pole_name(capabilities)
    if (
        not furnace_name
        or not chest_name
        or not pole_name
        or "long-handed-inserter" not in capabilities.entities
    ):
        raise MissionStrategyRequired(
            "smelting requires a currently placeable furnace, chest, pole, and "
            "long-handed inserter"
        )
    furnace_spec = catalog.machines[furnace_name]
    context = snapshot.site_context or {}
    endpoints = smelting_endpoints(snapshot, mission)
    outputs = output_rates(stage)
    row_inputs = {item: smelting_input(catalog, item) for item in outputs}
    if len(set(row_inputs.values())) != len(row_inputs):
        raise MissionStrategyRequired(
            "the current smelting compiler requires one dedicated input item per "
            "output row"
        )
    rates = {item: furnace_rate(catalog, furnace_name, item) for item in outputs}
    counts = {item: math.ceil(rate / rates[item]) for item, rate in outputs.items()}
    bounds, has_configured = _planning_bounds(mission)
    required_input_items = {*row_inputs.values(), "coal"}
    relevant = tuple(
        endpoint for endpoint in endpoints if endpoint.item in required_input_items
    )
    available = tuple(
        endpoint for endpoint in relevant if endpoint.available_rate > 1e-6
    )
    ordered, row_offsets = _ordered_rows(
        sketch, outputs, row_inputs, relevant, available
    )
    compact_direct = bool(
        sketch.strategy_preferences.get("compact_direct_outputs", False)
    )
    collector_inserter = (
        "fast-inserter" if "fast-inserter" in capabilities.entities else "inserter"
    )
    collector_capacity = (
        FAST_INSERTER_CHEST_RATE if collector_inserter == "fast-inserter" else 45.0
    )
    geometry = _output_geometry(
        ordered,
        outputs,
        counts,
        rates,
        compact_direct,
        collector_capacity,
        3,
    )
    _, lane_offsets, collector_offsets, contract_rates = geometry
    common_input_offset = max(collector_offsets[item][-1] for item in ordered) + (
        2 if compact_direct else 4
    )
    right_extent = common_input_offset + 2
    layout_edge_margin = 4 if has_configured else 8
    source_min_x = min(endpoint.position.x for endpoint in (available or relevant))
    preferred_anchor_x = min(
        bounds["right_bottom_x"] - right_extent - layout_edge_margin,
        max(bounds["left_top_x"] + layout_edge_margin, source_min_x - 24),
    )
    if preferred_anchor_x < bounds["left_top_x"] + layout_edge_margin:
        raise MissionStrategyRequired(
            "the approved zone is not wide enough for starter smelting"
        )
    layout_center_y = (bounds["left_top_y"] + bounds["right_bottom_y"]) / 2
    configured_center = mission.spec.constraints.get("planning_center")
    center_y = (
        float(configured_center["y"])
        if isinstance(configured_center, dict)
        and configured_center.get("y") is not None
        else layout_center_y
    )
    center_y = min(
        bounds["right_bottom_y"] - 8,
        max(bounds["left_top_y"] + 8, center_y),
    )
    allow_clearing = bool(
        sketch.strategy_preferences.get("allow_natural_obstacle_clearing", False)
    )
    blocking_context = context
    if allow_clearing:
        blocking_context = {
            **context,
            "blockers": [
                value
                for value in context.get("blockers", [])
                if str(value.get("type", "")) not in {"tree", "simple-entity"}
            ],
        }
    blocked_world = frozenset(
        site_blocked_tiles(blocking_context)
        | site_transport_discharge_tiles(context)
        | site_water_tiles(context)
    )
    layout_height = row_offsets[ordered[-1]]
    return SmeltingLayoutDraft(
        furnace_name=furnace_name,
        chest_name=chest_name,
        pole_name=pole_name,
        furnace_spec=furnace_spec,
        context=context,
        endpoints=endpoints,
        outputs=outputs,
        batch_production=bool(stage.verification.get("batch_production", False)),
        row_inputs=row_inputs,
        furnace_rates=rates,
        even_furnace=(furnace_spec.width % 2 == 0 or furnace_spec.height % 2 == 0),
        counts=counts,
        bounds=bounds,
        has_configured_layout_bounds=has_configured,
        configured_center=configured_center,
        relevant_endpoints=relevant,
        available_relevant_endpoints=available,
        ordered_outputs=ordered,
        compact_direct_outputs=compact_direct,
        lane_spacing=3,
        row_spacing=16,
        row_offsets=row_offsets,
        collector_inserter_name=collector_inserter,
        output_machine_groups=geometry[0],
        output_lane_offsets=lane_offsets,
        output_collector_offsets=collector_offsets,
        output_contract_rates=contract_rates,
        common_input_offset=common_input_offset,
        right_extent=right_extent,
        layout_edge_margin=layout_edge_margin,
        preferred_anchor_x=preferred_anchor_x,
        center_y=center_y,
        allow_natural_clearing=allow_clearing,
        blocked_world=blocked_world,
        layout_height=layout_height,
        preferred_row_y=math.floor(center_y - layout_height / 2) + 0.5,
    )


def fixed_layout_tiles(
    draft: SmeltingLayoutDraft,
    candidate_x: float,
    candidate_y: float,
) -> set[tuple[int, int]]:
    fixed: set[tuple[int, int]] = set()
    candidate_x = math.floor(candidate_x) + 0.5
    common_input_x = candidate_x + draft.common_input_offset
    output_inserter_offset = 1 if draft.even_furnace else 2
    output_belt_offset = output_inserter_offset + 1
    for output_item in draft.ordered_outputs:
        row_center_y = candidate_y + draft.row_offsets[output_item]
        input_y = row_center_y - 3
        coal_y = input_y - 1
        output_y = row_center_y + output_belt_offset
        lane_groups = draft.output_lane_offsets[output_item]
        collector_offsets = draft.output_collector_offsets[output_item]
        for lane_offset in (offset for group in lane_groups for offset in group):
            lane = Position(candidate_x + lane_offset, row_center_y)
            center = lane.offset(-0.5, -0.5) if draft.even_furnace else lane
            center_x, center_tile_y = position_tile(center)
            machine_left = center_x - draft.furnace_spec.width // 2
            machine_top = center_tile_y - draft.furnace_spec.height // 2
            fixed.update(
                (x, y)
                for x in range(machine_left, machine_left + draft.furnace_spec.width)
                for y in range(machine_top, machine_top + draft.furnace_spec.height)
            )
            fixed.add(position_tile(lane.offset(0, -2)))
            fixed.add(position_tile(lane.offset(-1, -2)))
            fixed.add(position_tile(lane.offset(0, output_inserter_offset)))
        for tile_x in range(math.floor(candidate_x), math.floor(common_input_x) + 1):
            fixed.add((tile_x, math.floor(input_y)))
        for tile_x in range(
            math.floor(candidate_x) - 1, math.floor(common_input_x) + 1
        ):
            fixed.add((tile_x, math.floor(coal_y)))
        fixed.update(
            (math.floor(common_input_x) + lateral, math.floor(input_y) + distance)
            for lateral in (-1, 0, 1)
            for distance in range(1, SMELTING_INPUT_APPROACH_RUNWAY + 1)
        )
        for lanes, collector_offset in zip(lane_groups, collector_offsets, strict=True):
            if not draft.compact_direct_outputs:
                for tile_x in range(
                    math.floor(candidate_x + lanes[0]),
                    math.floor(candidate_x + collector_offset) + 1,
                ):
                    fixed.add((tile_x, math.floor(output_y)))
        for collector_offset in collector_offsets:
            collector_x = candidate_x + collector_offset
            if draft.compact_direct_outputs:
                chest = Position(collector_x, row_center_y + output_belt_offset)
            else:
                collector = Position(collector_x, output_y)
                chest = collector.offset(0, 2)
                fixed.add(position_tile(collector.offset(0, 1)))
            fixed.add(position_tile(chest))
            fixed.update(
                position_tile(chest.offset(0, distance))
                for distance in range(1, SMELTING_OUTPUT_EGRESS_RUNWAY + 1)
            )
    coal_ys = [
        math.floor(candidate_y + draft.row_offsets[item] - 4)
        for item in draft.ordered_outputs
    ]
    coal_trunk_x = common_input_x + 2
    fixed.update(
        (math.floor(coal_trunk_x), coal_y)
        for coal_y in range(min(coal_ys), max(coal_ys) + 1)
    )
    fixed.update((math.floor(common_input_x + 1), coal_y) for coal_y in coal_ys)
    return fixed


def _candidate_transport_score(
    draft: SmeltingLayoutDraft,
    candidate_x: float,
    candidate_y: float,
) -> float:
    output_by_input = {
        input_item: output_item for output_item, input_item in draft.row_inputs.items()
    }
    targets = {
        input_item: Position(
            candidate_x + draft.common_input_offset,
            candidate_y + draft.row_offsets[output_item] - 3,
        )
        for input_item, output_item in output_by_input.items()
    }
    targets["coal"] = Position(
        candidate_x + draft.common_input_offset + 2, candidate_y - 4
    )
    score = 0.0
    vectors = {
        Direction.NORTH: (0, -1),
        Direction.EAST: (1, 0),
        Direction.SOUTH: (0, 1),
        Direction.WEST: (-1, 0),
    }
    for endpoint in draft.relevant_endpoints:
        target = targets.get(endpoint.item)
        if target is None:
            continue
        source = endpoint.egress_belt_position or endpoint.position
        score += abs(source.x - target.x) + abs(source.y - target.y)
        direction = (
            endpoint.egress_direction
            if endpoint.egress_direction is not None
            else endpoint.direction
        )
        vector = vectors.get(direction)
        if vector is not None:
            progress = (target.x - source.x) * vector[0] + (
                target.y - source.y
            ) * vector[1]
            if progress < 0:
                score += abs(progress) * 2
    return score


def _select_anchor(
    draft: SmeltingLayoutDraft,
    rejected_layout_anchors: tuple[tuple[float, float], ...],
    layout_search_stats: dict[str, Any],
) -> tuple[float, float]:
    minimum_row_y = math.floor(draft.bounds["left_top_y"] + 4) + 0.5
    maximum_row_y = (
        math.floor(draft.bounds["right_bottom_y"] - draft.layout_height - 8) + 0.5
    )
    nearby_offsets = (0, -1, 1, -2, 2, -3, 3, -4, 4, -6, 6, -8, 8, -12, 12, -16, 16)
    candidate_rows = {draft.preferred_row_y + offset for offset in nearby_offsets}
    candidate_rows.update(
        minimum_row_y + offset
        for offset in range(
            0,
            max(0, math.floor(maximum_row_y - minimum_row_y)) + 1,
            8,
        )
    )
    minimum_anchor_x = draft.bounds["left_top_x"] + draft.layout_edge_margin
    maximum_anchor_x = (
        draft.bounds["right_bottom_x"] - draft.right_extent - draft.layout_edge_margin
    )
    candidate_anchor_xs = {
        math.floor(draft.preferred_anchor_x + offset) + 0.5
        for offset in (0, -8, 8, -16, 16, -24, 24, -32, 32, -48, 48, -64, 64)
    }
    candidate_anchor_xs.update(
        math.floor(minimum_anchor_x + offset) + 0.5
        for offset in range(
            0,
            max(0, math.floor(maximum_anchor_x - minimum_anchor_x)) + 1,
            16,
        )
    )
    rejected = set(rejected_layout_anchors)
    candidates = sorted(
        
            (
                _candidate_transport_score(draft, candidate_x, candidate_y),
                abs(candidate_x - draft.preferred_anchor_x),
                abs(candidate_y - draft.preferred_row_y),
                candidate_x,
                candidate_y,
            )
            for candidate_x in candidate_anchor_xs
            if minimum_anchor_x <= candidate_x <= maximum_anchor_x
            for candidate_y in candidate_rows
            if candidate_y - 4 >= draft.bounds["left_top_y"]
            and candidate_y + draft.layout_height + 8 <= draft.bounds["right_bottom_y"]
            and (candidate_x, candidate_y) not in rejected
            and fixed_layout_tiles(draft, candidate_x, candidate_y).isdisjoint(
                draft.blocked_world
            )
        
    )
    if candidates:
        return candidates[0][3], candidates[0][4]
    suffix = (
        f"; layout-search={json.dumps(layout_search_stats, sort_keys=True)}"
        if rejected_layout_anchors
        else ""
    )
    raise MissionStrategyRequired(
        f"no collision-free compact smelting row is available{suffix}"
    )


def prepare_smelting_layout(
    mission: MissionState,
    stage: MissionStage,
    snapshot: WorldSnapshot,
    catalog: PrototypeCatalog,
    sketch: PlanSketch,
    capabilities: CapabilitySnapshot,
    rejected_layout_anchors: tuple[tuple[float, float], ...],
    layout_search_stats: dict[str, Any],
) -> SmeltingLayout:
    draft = _draft_layout(mission, stage, snapshot, catalog, sketch, capabilities)
    anchor_x, row_y = _select_anchor(
        draft, rejected_layout_anchors, layout_search_stats
    )
    return SmeltingLayout(draft, anchor_x, row_y)
