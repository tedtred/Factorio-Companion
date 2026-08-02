from __future__ import annotations

import json
import math
from collections import Counter
from typing import Any

from factorio_companion.capabilities.site_support import (
    FAST_INSERTER_CHEST_RATE,
    SMELTING_INPUT_APPROACH_RUNWAY,
    SMELTING_OUTPUT_EGRESS_RUNWAY,
    SMELTING_STEADY_STATE_BUFFER_TICKS,
    select_chest_name,
    select_pole_name,
)
from factorio_companion.capabilities.site_support import (
    area_for_previews as _area_for_previews,
)
from factorio_companion.capabilities.site_support import (
    belt_route_suffix_ticks as _belt_route_suffix_ticks,
)
from factorio_companion.capabilities.site_support import (
    bounded_outside_corridor_path as _bounded_outside_corridor_path,
)
from factorio_companion.capabilities.site_support import (
    distance_squared as _distance_squared,
)
from factorio_companion.capabilities.site_support import (
    position_tile as _position_tile,
)
from factorio_companion.capabilities.site_support import (
    preview_area as _preview_area,
)
from factorio_companion.capabilities.site_support import (
    site_blocked_tiles as _site_blocked_tiles,
)
from factorio_companion.capabilities.site_support import (
    site_transport_discharge_tiles as _site_transport_discharge_tiles,
)
from factorio_companion.capabilities.site_support import (
    site_water_tiles as _site_water_tiles,
)
from factorio_companion.capabilities.site_support import (
    wire_chain_points as _wire_chain_points,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.enums import (
    RiskLevel,
)
from factorio_companion.contracts.models.world import (
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
)
from factorio_companion.contracts.models.technology import (
    CapabilitySnapshot,
)
from factorio_companion.contracts.models.mission import (
    MissionStage,
    MissionState,
)
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.contracts.models.planning import (
    PlanAction,
    PlanRevision,
    VerificationSpec,
    VerificationTarget,
)
from factorio_companion.geometry.routing import (
    BeltRouteStep,
)
from factorio_companion.geometry.routing import (
    bounded_path as _bounded_path,
)
from factorio_companion.geometry.routing import (
    bounded_path_with_underground as _bounded_path_with_underground,
)
from factorio_companion.geometry.routing import (
    direction_between as _direction_between,
)
from factorio_companion.geometry.routing import (
    maximum_route_tiles as _maximum_route_tiles,
)
from factorio_companion.geometry.routing import (
    underground_tunnel_occupancy as _underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.planning.packages import (
    make_work_packages as _make_work_packages,
)


class SmeltingCapabilityPlanner:
    id = "nauvis-smelting-v4"

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
    ):
        self.mission = mission
        self.stage = stage
        self.snapshot = snapshot
        self.catalog = catalog
        self._compiled: dict[str, PlanRevision] = {}

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        reasons: list[str] = []
        if domain != "smelting":
            reasons.append(f"domain {domain or 'unspecified'} is not smelting")
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current smelting compiler supports Nauvis only")
        furnace = self._furnace_name(capabilities)
        preferred_chest = str(sketch.strategy_preferences.get("output_chest", ""))
        chest = select_chest_name(
            capabilities,
            preferred_chest,
        )
        pole = select_pole_name(capabilities)
        for entity in (
            "transport-belt",
            "inserter",
            "long-handed-inserter",
        ):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if not furnace:
            reasons.append("no currently placeable furnace is available")
        if not chest:
            reasons.append("no currently placeable output chest is available")
        if not pole:
            reasons.append("no currently placeable electric pole is available")
        endpoints = self._endpoints()
        try:
            requirements = self._input_requirements(furnace)
        except MissionStrategyRequired as exc:
            reasons.append(str(exc))
            requirements = {}
        for item, required_rate in sorted(requirements.items()):
            available_rate = sum(
                endpoint.rate_per_minute
                for endpoint in endpoints
                if endpoint.item == item
            )
            if available_rate + 1e-6 < required_rate:
                reasons.append(
                    f"{item} inputs provide {available_rate:g}/min; "
                    f"smelting requires {required_rate:g}/min"
                )
        if not (self.snapshot.site_context or {}).get("power_poles"):
            reasons.append("smelting stage has no existing power anchor")
        return not reasons, tuple(reasons)

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._plan(sketch, capabilities)
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=850.0 - len(plan.actions) / 1000.0,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def verify(
        self,
        plan: PlanRevision,
        observation: dict[str, Any],
    ) -> dict[str, Any]:
        measured = observation.get("measured_rates") or {}
        targets = plan.verification.targets if plan.verification else ()
        deficient = {
            target.item: float(measured.get(target.item, 0))
            for target in targets
            if float(measured.get(target.item, 0)) < target.minimum_rate_per_minute
        }
        return {"ok": not deficient, "deficient": deficient}

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
        *,
        rejected_layout_anchors: tuple[tuple[float, float], ...] = (),
        layout_search_stats: dict[str, Any] | None = None,
    ) -> PlanRevision:
        if layout_search_stats is None:
            layout_search_stats = {
                "route_failures": 0,
                "routable_candidates": 0,
                "over_budget_candidates": 0,
                "power_route_failures": 0,
                "best_belt_count": None,
                "best_anchor": None,
            }
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        furnace_name = self._furnace_name(capabilities)
        chest_name = select_chest_name(
            capabilities,
            str(sketch.strategy_preferences.get("output_chest", "")),
        )
        pole_name = select_pole_name(capabilities)
        if (
            not furnace_name
            or not chest_name
            or not pole_name
            or "long-handed-inserter" not in capabilities.entities
        ):
            raise MissionStrategyRequired(
                "smelting requires a currently placeable furnace, chest, "
                "pole, and long-handed inserter"
            )
        context = self.snapshot.site_context or {}
        endpoints = self._endpoints()
        outputs = self._output_rates()
        batch_production = bool(self.stage.verification.get("batch_production", False))
        row_inputs = {
            output_item: self._smelting_input(output_item) for output_item in outputs
        }
        if len(set(row_inputs.values())) != len(row_inputs):
            raise MissionStrategyRequired(
                "the current smelting compiler requires one dedicated input "
                "item per output row"
            )
        furnace_rates = {
            item: self._furnace_rate(furnace_name, item) for item in outputs
        }
        furnace_spec = self.catalog.machines.get(furnace_name)
        even_furnace = bool(
            furnace_spec
            and (furnace_spec.width % 2 == 0 or furnace_spec.height % 2 == 0)
        )
        counts = {
            item: math.ceil(rate / furnace_rates[item])
            for item, rate in outputs.items()
        }
        zone = self.mission.envelope.expansion_zones[0]
        mission_bounds = dict(zone.get("area") or zone)
        configured_bounds = self.mission.spec.constraints.get(
            "planning_bounds",
        )
        bounds = dict(mission_bounds)
        has_configured_layout_bounds = False
        if isinstance(configured_bounds, dict):
            normalized_bounds = {
                "left_top_x": configured_bounds.get(
                    "left_top_x",
                    configured_bounds.get("left"),
                ),
                "left_top_y": configured_bounds.get(
                    "left_top_y",
                    configured_bounds.get("top"),
                ),
                "right_bottom_x": configured_bounds.get(
                    "right_bottom_x",
                    configured_bounds.get("right"),
                ),
                "right_bottom_y": configured_bounds.get(
                    "right_bottom_y",
                    configured_bounds.get("bottom"),
                ),
            }
            if all(value is not None for value in normalized_bounds.values()):
                has_configured_layout_bounds = True
                bounds = {
                    "left_top_x": max(
                        float(mission_bounds["left_top_x"]),
                        float(normalized_bounds["left_top_x"]),
                    ),
                    "left_top_y": max(
                        float(mission_bounds["left_top_y"]),
                        float(normalized_bounds["left_top_y"]),
                    ),
                    "right_bottom_x": min(
                        float(mission_bounds["right_bottom_x"]),
                        float(normalized_bounds["right_bottom_x"]),
                    ),
                    "right_bottom_y": min(
                        float(mission_bounds["right_bottom_y"]),
                        float(normalized_bounds["right_bottom_y"]),
                    ),
                }
        if float(bounds["left_top_x"]) >= float(bounds["right_bottom_x"]) or float(
            bounds["left_top_y"]
        ) >= float(bounds["right_bottom_y"]):
            raise MissionStrategyRequired(
                "the compact smelting planning bounds do not overlap the "
                "approved mission zone"
            )
        required_input_items = {*row_inputs.values(), "coal"}
        relevant_endpoints = [
            endpoint for endpoint in endpoints if endpoint.item in required_input_items
        ]
        available_relevant_endpoints = [
            endpoint
            for endpoint in relevant_endpoints
            if endpoint.available_rate > 1e-6
        ]

        def placement_sources(item: str) -> list[InputEndpoint]:
            available = [
                endpoint
                for endpoint in available_relevant_endpoints
                if endpoint.item == item
            ]
            return available or [
                endpoint for endpoint in relevant_endpoints if endpoint.item == item
            ]

        source_x_by_item = {
            item: sum(endpoint.position.x for endpoint in placement_sources(item))
            / len(placement_sources(item))
            for item in row_inputs.values()
        }
        source_y_by_item = {
            item: sum(endpoint.position.y for endpoint in placement_sources(item))
            / len(placement_sources(item))
            for item in row_inputs.values()
        }
        source_port_y_by_item = {
            item: sum(
                (
                    endpoint.egress_belt_position.y
                    if endpoint.egress_belt_position is not None
                    else endpoint.position.y
                )
                for endpoint in placement_sources(item)
            )
            / len(placement_sources(item))
            for item in row_inputs.values()
        }
        source_aligned_rows = bool(
            sketch.strategy_preferences.get("source_aligned_rows", False)
        )
        ordered_outputs = tuple(
            sorted(
                outputs,
                key=lambda item: (
                    (
                        source_port_y_by_item[row_inputs[item]]
                        if source_aligned_rows
                        else source_x_by_item[row_inputs[item]]
                    ),
                    (
                        source_x_by_item[row_inputs[item]]
                        if source_aligned_rows
                        else source_y_by_item[row_inputs[item]]
                    ),
                    item,
                ),
            )
        )
        compact_direct_outputs = bool(
            sketch.strategy_preferences.get(
                "compact_direct_outputs",
                False,
            )
        )
        lane_spacing = 3
        # Keep enough vertical service space for independent ore and fuel routes.
        row_spacing = 16
        row_offsets: dict[str, int] = {}
        first_source_port_y = source_port_y_by_item[row_inputs[ordered_outputs[0]]]
        previous_offset = -row_spacing
        for row_index, output_item in enumerate(ordered_outputs):
            desired_offset = (
                round(
                    source_port_y_by_item[row_inputs[output_item]] - first_source_port_y
                )
                if source_aligned_rows
                else row_index * row_spacing
            )
            row_offset = max(previous_offset + row_spacing, desired_offset)
            row_offsets[output_item] = row_offset
            previous_offset = row_offset
        collector_inserter_name = (
            "fast-inserter" if "fast-inserter" in capabilities.entities else "inserter"
        )
        collector_capacity = (
            FAST_INSERTER_CHEST_RATE
            if collector_inserter_name == "fast-inserter"
            else 45.0
        )
        output_chest_counts = {
            item: (
                counts[item]
                if compact_direct_outputs
                else min(
                    counts[item],
                    max(2, math.ceil(rate / collector_capacity)),
                )
            )
            for item, rate in outputs.items()
        }
        output_machine_groups: dict[str, tuple[int, ...]] = {}
        output_lane_offsets: dict[str, tuple[tuple[float, ...], ...]] = {}
        output_collector_offsets: dict[str, tuple[float, ...]] = {}
        output_contract_rates: dict[str, tuple[float, ...]] = {}
        for item in ordered_outputs:
            collector_count = output_chest_counts[item]
            if compact_direct_outputs:
                lane_groups = tuple(
                    (float(index * lane_spacing),) for index in range(counts[item])
                )
                collector_offsets = tuple(group[0] for group in lane_groups)
                remaining_rate = outputs[item]
                contract_rates = [0.0] * collector_count
                for index in range(collector_count - 1, -1, -1):
                    contract_rates[index] = min(
                        furnace_rates[item],
                        remaining_rate,
                    )
                    remaining_rate -= contract_rates[index]
                if remaining_rate > 1e-6:
                    raise MissionStrategyRequired(
                        f"{item} compact output cells are short by "
                        f"{remaining_rate:g}/min"
                    )
                output_machine_groups[item] = (1,) * counts[item]
                output_lane_offsets[item] = lane_groups
                output_collector_offsets[item] = collector_offsets
                output_contract_rates[item] = tuple(contract_rates)
                continue
            base_group_size, larger_groups = divmod(
                counts[item],
                collector_count,
            )
            group_sizes = tuple(
                base_group_size + (1 if index < larger_groups else 0)
                for index in range(collector_count)
            )
            if any(size <= 0 for size in group_sizes):
                raise MissionStrategyRequired(
                    f"{item} needs more furnaces before its output can be "
                    "partitioned into independent buffers"
                )
            cursor = 0.0
            lane_groups: list[tuple[float, ...]] = []
            collector_offsets: list[float] = []
            for size in group_sizes:
                lanes = tuple(cursor + index * lane_spacing for index in range(size))
                collector_offset = lanes[-1] + 3
                lane_groups.append(lanes)
                collector_offsets.append(collector_offset)
                cursor = collector_offset + 3
            remaining_rate = outputs[item]
            contract_rates = [0.0] * collector_count
            # Ore enters from the right and moves west. Assign the right-most
            # groups first so each advertised endpoint rate is sustainable
            # even when the row is operating exactly at its approved input rate.
            for index in range(collector_count - 1, -1, -1):
                group_capacity = group_sizes[index] * furnace_rates[item]
                contract_rates[index] = min(group_capacity, remaining_rate)
                remaining_rate -= contract_rates[index]
            if remaining_rate > 1e-6:
                raise MissionStrategyRequired(
                    f"{item} output groups are short by {remaining_rate:g}/min"
                )
            output_machine_groups[item] = group_sizes
            output_lane_offsets[item] = tuple(lane_groups)
            output_collector_offsets[item] = tuple(collector_offsets)
            output_contract_rates[item] = tuple(contract_rates)
        common_input_offset = max(
            output_collector_offsets[item][-1] for item in ordered_outputs
        ) + (2 if compact_direct_outputs else 4)
        right_extent = common_input_offset + 2
        layout_edge_margin = 4 if has_configured_layout_bounds else 8
        source_min_x = min(
            endpoint.position.x
            for endpoint in (available_relevant_endpoints or relevant_endpoints)
        )
        preferred_anchor_x = min(
            float(bounds["right_bottom_x"]) - right_extent - layout_edge_margin,
            max(
                float(bounds["left_top_x"]) + layout_edge_margin,
                source_min_x - 24,
            ),
        )
        if preferred_anchor_x < float(bounds["left_top_x"]) + layout_edge_margin:
            raise MissionStrategyRequired(
                "the approved zone is not wide enough for starter smelting"
            )
        layout_center_y = (
            float(bounds["left_top_y"]) + float(bounds["right_bottom_y"])
        ) / 2
        configured_center = self.mission.spec.constraints.get(
            "planning_center",
        )
        center_y = (
            float(configured_center["y"])
            if isinstance(configured_center, dict)
            and configured_center.get("y") is not None
            else layout_center_y
        )
        center_y = min(
            float(bounds["right_bottom_y"]) - 8,
            max(float(bounds["left_top_y"]) + 8, center_y),
        )
        allow_natural_clearing = bool(
            sketch.strategy_preferences.get(
                "allow_natural_obstacle_clearing",
                False,
            )
        )
        blocking_context = context
        if allow_natural_clearing:
            blocking_context = {
                **context,
                "blockers": [
                    value
                    for value in context.get("blockers", [])
                    if str(value.get("type", "")) not in {"tree", "simple-entity"}
                ],
            }
        blocked_world = (
            _site_blocked_tiles(blocking_context)
            | _site_transport_discharge_tiles(context)
            | _site_water_tiles(context)
        )

        def fixed_layout_tiles(
            candidate_x: float,
            candidate_y: float,
        ) -> set[tuple[int, int]]:
            fixed: set[tuple[int, int]] = set()
            candidate_x = math.floor(candidate_x) + 0.5
            candidate_common_input_x = candidate_x + common_input_offset
            output_inserter_offset = 1 if even_furnace else 2
            output_belt_offset = output_inserter_offset + 1
            for output_item in ordered_outputs:
                row_center_y = candidate_y + row_offsets[output_item]
                input_y = row_center_y - 3
                coal_y = input_y - 1
                output_y = row_center_y + output_belt_offset
                lane_groups = output_lane_offsets[output_item]
                collector_offsets = output_collector_offsets[output_item]
                for lane_offset in (
                    offset for group in lane_groups for offset in group
                ):
                    lane = Position(
                        candidate_x + lane_offset,
                        row_center_y,
                    )
                    center = lane.offset(-0.5, -0.5) if even_furnace else lane
                    center_x, center_tile_y = _position_tile(center)
                    machine_left = center_x - furnace_spec.width // 2
                    machine_top = center_tile_y - furnace_spec.height // 2
                    fixed.update(
                        (x, y)
                        for x in range(
                            machine_left,
                            machine_left + furnace_spec.width,
                        )
                        for y in range(
                            machine_top,
                            machine_top + furnace_spec.height,
                        )
                    )
                    fixed.add(_position_tile(lane.offset(0, -2)))
                    fixed.add(_position_tile(lane.offset(-1, -2)))
                    fixed.add(_position_tile(lane.offset(0, output_inserter_offset)))
                for tile_x in range(
                    math.floor(candidate_x),
                    math.floor(candidate_common_input_x) + 1,
                ):
                    fixed.add((tile_x, math.floor(input_y)))
                for tile_x in range(
                    math.floor(candidate_x) - 1,
                    math.floor(candidate_common_input_x) + 1,
                ):
                    fixed.add((tile_x, math.floor(coal_y)))
                fixed.update(
                    (
                        math.floor(candidate_common_input_x) + lateral,
                        math.floor(input_y) + distance,
                    )
                    for lateral in (-1, 0, 1)
                    for distance in range(
                        1,
                        SMELTING_INPUT_APPROACH_RUNWAY + 1,
                    )
                )
                for lanes, collector_offset in zip(
                    lane_groups,
                    collector_offsets,
                    strict=True,
                ):
                    if not compact_direct_outputs:
                        for tile_x in range(
                            math.floor(candidate_x + lanes[0]),
                            math.floor(candidate_x + collector_offset) + 1,
                        ):
                            fixed.add((tile_x, math.floor(output_y)))
                for collector_offset in collector_offsets:
                    collector_x = candidate_x + collector_offset
                    if compact_direct_outputs:
                        chest = Position(
                            collector_x,
                            row_center_y + output_belt_offset,
                        )
                    else:
                        collector = Position(collector_x, output_y)
                        chest = collector.offset(0, 2)
                        fixed.add(_position_tile(collector.offset(0, 1)))
                    fixed.add(_position_tile(chest))
                    fixed.update(
                        _position_tile(chest.offset(0, distance))
                        for distance in range(
                            1,
                            SMELTING_OUTPUT_EGRESS_RUNWAY + 1,
                        )
                    )
            candidate_coal_ys = [
                math.floor(candidate_y + row_offsets[output_item] - 4)
                for output_item in ordered_outputs
            ]
            candidate_coal_trunk_x = candidate_common_input_x + 2
            fixed.update(
                (math.floor(candidate_coal_trunk_x), coal_y)
                for coal_y in range(
                    min(candidate_coal_ys),
                    max(candidate_coal_ys) + 1,
                )
            )
            fixed.update(
                (math.floor(candidate_common_input_x + 1), coal_y)
                for coal_y in candidate_coal_ys
            )
            return fixed

        layout_height = row_offsets[ordered_outputs[-1]]
        preferred_row_y = math.floor(center_y - layout_height / 2) + 0.5
        anchor_x = None
        row_y = None
        minimum_row_y = math.floor(float(bounds["left_top_y"]) + 4) + 0.5
        maximum_row_y = (
            math.floor(float(bounds["right_bottom_y"]) - layout_height - 8) + 0.5
        )
        nearby_offsets = (
            0,
            -1,
            1,
            -2,
            2,
            -3,
            3,
            -4,
            4,
            -6,
            6,
            -8,
            8,
            -12,
            12,
            -16,
            16,
        )
        candidate_rows = {preferred_row_y + offset for offset in nearby_offsets}
        candidate_rows.update(
            minimum_row_y + offset
            for offset in range(
                0,
                max(0, math.floor(maximum_row_y - minimum_row_y)) + 1,
                8,
            )
        )
        minimum_anchor_x = float(bounds["left_top_x"]) + layout_edge_margin
        maximum_anchor_x = (
            float(bounds["right_bottom_x"]) - right_extent - layout_edge_margin
        )
        candidate_anchor_xs = {
            math.floor(preferred_anchor_x + offset) + 0.5
            for offset in (
                0,
                -8,
                8,
                -16,
                16,
                -24,
                24,
                -32,
                32,
                -48,
                48,
                -64,
                64,
            )
        }
        candidate_anchor_xs.update(
            math.floor(minimum_anchor_x + offset) + 0.5
            for offset in range(
                0,
                max(
                    0,
                    math.floor(maximum_anchor_x - minimum_anchor_x),
                )
                + 1,
                16,
            )
        )
        output_by_input = {
            input_item: output_item for output_item, input_item in row_inputs.items()
        }

        def candidate_transport_score(
            candidate_x: float,
            candidate_y: float,
        ) -> float:
            targets = {
                input_item: Position(
                    candidate_x + common_input_offset,
                    candidate_y + row_offsets[output_item] - 3,
                )
                for input_item, output_item in output_by_input.items()
            }
            targets["coal"] = Position(
                candidate_x + common_input_offset + 2,
                candidate_y - 4,
            )
            score = 0.0
            direction_vectors = {
                Direction.NORTH: (0, -1),
                Direction.EAST: (1, 0),
                Direction.SOUTH: (0, 1),
                Direction.WEST: (-1, 0),
            }
            for endpoint in relevant_endpoints:
                target = targets.get(endpoint.item)
                if target is None:
                    continue
                source = (
                    endpoint.egress_belt_position
                    if endpoint.egress_belt_position is not None
                    else endpoint.position
                )
                score += abs(source.x - target.x) + abs(source.y - target.y)
                egress_direction = (
                    endpoint.egress_direction
                    if endpoint.egress_direction is not None
                    else endpoint.direction
                )
                vector = direction_vectors.get(egress_direction)
                if vector is not None:
                    outward_progress = (target.x - source.x) * vector[0] + (
                        target.y - source.y
                    ) * vector[1]
                    if outward_progress < 0:
                        score += abs(outward_progress) * 2
            return score

        rejected = set(rejected_layout_anchors)
        layout_candidates = sorted(
            (
                (
                    candidate_transport_score(candidate_x, candidate_y),
                    abs(candidate_x - preferred_anchor_x),
                    abs(candidate_y - preferred_row_y),
                    candidate_x,
                    candidate_y,
                )
                for candidate_x in candidate_anchor_xs
                if minimum_anchor_x <= candidate_x <= maximum_anchor_x
                for candidate_y in candidate_rows
                if candidate_y - 4 >= float(bounds["left_top_y"])
                and candidate_y + layout_height + 8 <= float(bounds["right_bottom_y"])
                and (candidate_x, candidate_y) not in rejected
                and fixed_layout_tiles(
                    candidate_x,
                    candidate_y,
                ).isdisjoint(blocked_world)
            ),
        )
        if layout_candidates:
            _, _, _, anchor_x, row_y = layout_candidates[0]
        if anchor_x is None or row_y is None:
            search_suffix = (
                f"; layout-search={json.dumps(layout_search_stats, sort_keys=True)}"
                if rejected_layout_anchors
                else ""
            )
            raise MissionStrategyRequired(
                f"no collision-free compact smelting row is available{search_suffix}"
            )

        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        belt_items: dict[tuple[int, int], str] = {}
        belt_directions: dict[tuple[int, int], int] = {}
        egress_tiles: set[tuple[int, int]] = set()
        protected_endpoint_egress: set[tuple[int, int]] = set()
        input_runway_items: dict[tuple[int, int], str] = {}
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        underground_types: dict[tuple[int, int], str] = {}
        underground_tunnels = {
            (tile[0], tile[1], axis)
            for value in context.get("blockers", [])
            if str(value.get("name", "")) == "underground-belt"
            for tile in (_position_tile(Position.from_dict(value.get("position"))),)
            for axis in (0, 1)
        }
        output_contracts: list[dict[str, Any]] = []
        longest_input_transit_ticks = 0

        def reserve_machine(position: Position) -> None:
            tile_x, tile_y = _position_tile(position)
            machine_left = tile_x - furnace_spec.width // 2
            machine_top = tile_y - furnace_spec.height // 2
            occupied.update(
                (x, y)
                for x in range(
                    machine_left,
                    machine_left + furnace_spec.width,
                )
                for y in range(
                    machine_top,
                    machine_top + furnace_spec.height,
                )
            )

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            recipe: str = "",
            depends_on: tuple[str, ...] = (),
            belt_to_ground_type: str = "",
        ) -> str:
            tile = _position_tile(position)
            belt_item = (
                role.split(":", 1)[1]
                if entity in {"transport-belt", "underground-belt"} and ":" in role
                else ""
            )
            if tile in egress_tiles:
                raise MissionStrategyRequired(
                    "smelting layout occupies reserved output egress at "
                    f"{tile[0]},{tile[1]}"
                )
            runway_item = input_runway_items.get(tile)
            if runway_item is not None and belt_item != runway_item:
                raise MissionStrategyRequired(
                    "smelting layout occupies the "
                    f"{runway_item} input runway at {tile[0]},{tile[1]} "
                    f"with {entity} for {role}"
                )
            existing = entity_at.get(tile)
            if existing is not None:
                if existing[0] != entity:
                    raise MissionStrategyRequired(
                        f"smelting layout collision at {tile[0]},{tile[1]}: "
                        f"{existing[0]} conflicts with {entity}"
                    )
                if (
                    entity in {"transport-belt", "underground-belt"}
                    and belt_items.get(tile, belt_item) != belt_item
                ):
                    raise MissionStrategyRequired(
                        f"smelting material belts collide at {tile[0]},{tile[1]}"
                    )
                if (
                    entity == "underground-belt"
                    and underground_types.get(tile, belt_to_ground_type)
                    != belt_to_ground_type
                ):
                    raise MissionStrategyRequired(
                        f"smelting underground endpoints collide at {tile[0]},{tile[1]}"
                    )
                return existing[1]
            if tile in blocked_world:
                raise MissionStrategyRequired(
                    f"existing structure blocks smelting at {tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            payload: dict[str, Any] = {
                "entity": entity,
                "item": entity,
                "position": position.to_dict(),
                "direction": direction,
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
            }
            if recipe:
                payload["recipe"] = recipe
            if belt_to_ground_type:
                payload["belt_to_ground_type"] = belt_to_ground_type
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    depends_on=depends_on,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": direction,
                    "role": role,
                    "block_id": block_id,
                    **(
                        {"belt_to_ground_type": belt_to_ground_type}
                        if belt_to_ground_type
                        else {}
                    ),
                }
            )
            required[entity] += 1
            entity_at[tile] = (entity, action_id)
            if entity in {"transport-belt", "underground-belt"}:
                belt_tiles.add(tile)
                belt_items[tile] = belt_item
                belt_directions[tile] = direction
                if belt_to_ground_type:
                    underground_types[tile] = belt_to_ground_type
            else:
                occupied.add(tile)
            return action_id

        row_starts: dict[str, Position] = {}
        base_x = math.floor(anchor_x) + 0.5
        common_input_x = base_x + common_input_offset
        output_inserter_offset = 1 if even_furnace else 2
        output_belt_offset = output_inserter_offset + 1
        row_centers = {
            output_item: row_y + row_offsets[output_item]
            for output_item in ordered_outputs
        }
        coal_row_belt_actions: dict[str, str] = {}

        for output_item in ordered_outputs:
            input_item = row_inputs[output_item]
            row_center_y = row_centers[output_item]
            input_y = row_center_y - 3
            coal_y = input_y - 1
            output_y = row_center_y + output_belt_offset
            lane_groups = output_lane_offsets[output_item]
            collector_offsets = output_collector_offsets[output_item]
            row_starts[output_item] = Position(base_x, input_y)
            input_belts: dict[int, str] = {}
            for tile_x in range(
                math.floor(row_starts[output_item].x),
                math.floor(common_input_x) + 1,
            ):
                input_belts[tile_x] = add_build(
                    "transport-belt",
                    Position(tile_x + 0.5, input_y),
                    Direction.WEST,
                    f"input-belt:{input_item}",
                    f"smelting-{input_item}",
                )
            coal_belts: dict[int, str] = {}
            for tile_x in range(
                math.floor(row_starts[output_item].x) - 1,
                math.floor(common_input_x) + 1,
            ):
                coal_belts[tile_x] = add_build(
                    "transport-belt",
                    Position(tile_x + 0.5, coal_y),
                    Direction.WEST,
                    "fuel-belt:coal",
                    f"smelting-coal-row-{output_item}",
                )
            coal_row_belt_actions[output_item] = coal_belts[math.floor(common_input_x)]

            output_belts: dict[int, str] = {}
            if not compact_direct_outputs:
                for lanes, collector_offset in zip(
                    lane_groups,
                    collector_offsets,
                    strict=True,
                ):
                    for tile_x in range(
                        math.floor(base_x + lanes[0]),
                        math.floor(base_x + collector_offset) + 1,
                    ):
                        output_belts[tile_x] = add_build(
                            "transport-belt",
                            Position(tile_x + 0.5, output_y),
                            Direction.EAST,
                            f"output-belt:{output_item}",
                            f"smelting-output-{output_item}",
                        )

            lane_offsets = tuple(offset for group in lane_groups for offset in group)
            direct_output_inserters: list[tuple[str, str, Position, int]] = []
            for index, lane_offset in enumerate(lane_offsets):
                lane = Position(
                    base_x + lane_offset,
                    row_center_y,
                )
                center = lane.offset(-0.5, -0.5) if even_furnace else lane
                block_id = f"smelting-{output_item}-{index + 1:02d}"
                reserve_machine(center)
                furnace = add_build(
                    furnace_name,
                    center,
                    Direction.NORTH,
                    f"furnace:{output_item}",
                    block_id,
                    recipe=output_item,
                )
                feed_belt = input_belts[math.floor(lane.x)]
                add_build(
                    "inserter",
                    lane.offset(0, -2),
                    Direction.NORTH,
                    f"feed:{input_item}",
                    block_id,
                    depends_on=(furnace, feed_belt),
                )
                fuel_belt = coal_belts[math.floor(lane.x - 1)]
                add_build(
                    "long-handed-inserter",
                    lane.offset(-1, -2),
                    Direction.NORTH,
                    "fuel:coal",
                    block_id,
                    depends_on=(furnace, fuel_belt),
                )
                output_dependencies = [furnace]
                if not compact_direct_outputs:
                    output_dependencies.append(output_belts[math.floor(lane.x)])
                output_inserter_position = lane.offset(
                    0,
                    output_inserter_offset,
                )
                output_inserter_direction = Direction.NORTH
                direct_output_inserters.append(
                    (
                        add_build(
                            "inserter",
                            output_inserter_position,
                            output_inserter_direction,
                            f"output:{output_item}",
                            block_id,
                            depends_on=tuple(output_dependencies),
                        ),
                        "inserter",
                        output_inserter_position,
                        output_inserter_direction,
                    )
                )

            for collector_index, collector_offset in enumerate(collector_offsets):
                collector_x = base_x + collector_offset
                per_chest_rate = output_contract_rates[output_item][collector_index]
                block_id = f"smelting-{output_item}-buffer-{collector_index + 1:02d}"
                if compact_direct_outputs:
                    (
                        collector_inserter,
                        source_entity,
                        source_position,
                        source_direction,
                    ) = direct_output_inserters[collector_index]
                    output_chest_position = Position(
                        collector_x,
                        row_center_y + output_belt_offset,
                    )
                else:
                    source_entity = collector_inserter_name
                    source_position = Position(collector_x, output_y + 1)
                    source_direction = Direction.NORTH
                    collector_inserter = add_build(
                        source_entity,
                        source_position,
                        source_direction,
                        f"collect:{output_item}",
                        block_id,
                        depends_on=(output_belts[math.floor(collector_x)],),
                    )
                    output_chest_position = Position(
                        collector_x,
                        output_y + 2,
                    )
                output_chest = add_build(
                    chest_name,
                    output_chest_position,
                    Direction.NORTH,
                    f"buffer:{output_item}",
                    block_id,
                    depends_on=(collector_inserter,),
                )
                egress_direction = Direction.SOUTH
                egress_inserter_position = output_chest_position.offset(
                    0,
                    1,
                )
                egress_belt_position = output_chest_position.offset(0, 2)
                output_egress_tiles = {
                    _position_tile(output_chest_position.offset(0, distance))
                    for distance in range(
                        1,
                        SMELTING_OUTPUT_EGRESS_RUNWAY + 1,
                    )
                }
                unavailable_egress = output_egress_tiles & (
                    blocked_world
                    | occupied
                    | belt_tiles
                    | egress_tiles
                    | set(input_runway_items)
                )
                if unavailable_egress:
                    blocked_tile = min(unavailable_egress)
                    raise MissionStrategyRequired(
                        "smelting output has no reserved egress runway at "
                        f"{blocked_tile[0]},{blocked_tile[1]}"
                    )
                egress_tiles.update(output_egress_tiles)
                endpoint_id = (
                    f"fc-mission-input-{self.mission.spec.id}-"
                    f"{self.stage.id}-{output_item}-"
                    f"{collector_index + 1:02d}"
                )
                register_id = f"register-{output_item}-{collector_index + 1:02d}"
                if not batch_production:
                    actions.append(
                        PlanAction(
                            register_id,
                            "register_input",
                            f"Register {output_item} smelting buffer.",
                            {
                                "endpoint_id": endpoint_id,
                                "entity": chest_name,
                                "item": output_item,
                                "rate_per_minute": per_chest_rate,
                                "position": output_chest_position.to_dict(),
                                "owner_player": self.mission.spec.owner_player,
                                "block_id": block_id,
                                "source_mode": "managed_output_buffer",
                                "source_entity": source_entity,
                                "source_position": source_position.to_dict(),
                                "source_direction": source_direction,
                                "egress_direction": egress_direction,
                                "egress_inserter_position": (
                                    egress_inserter_position.to_dict()
                                ),
                                "egress_belt_position": (
                                    egress_belt_position.to_dict()
                                ),
                            },
                            depends_on=(output_chest,),
                            idempotency_key=(
                                f"{self.mission.spec.id}:{self.stage.id}:{register_id}"
                            ),
                        )
                    )
                    output_contracts.append(
                        {
                            "endpoint_id": endpoint_id,
                            "item": output_item,
                            "rate_per_minute": per_chest_rate,
                            "position": output_chest_position.to_dict(),
                            "source_mode": "managed_output_buffer",
                            "source_entity": source_entity,
                            "source_position": source_position.to_dict(),
                            "source_direction": source_direction,
                            "egress_direction": egress_direction,
                            "egress_inserter_position": (
                                egress_inserter_position.to_dict()
                            ),
                            "egress_belt_position": (egress_belt_position.to_dict()),
                        }
                    )

        for output_item in ordered_outputs:
            input_item = row_inputs[output_item]
            target = Position(
                common_input_x,
                row_starts[output_item].y,
            )
            for distance in range(
                1,
                SMELTING_INPUT_APPROACH_RUNWAY + 1,
            ):
                for lateral in (-1, 0, 1):
                    tile = _position_tile(target.offset(lateral, distance))
                    if tile in entity_at:
                        raise MissionStrategyRequired(
                            f"smelting {input_item} input runway is occupied at "
                            f"{tile[0]},{tile[1]}"
                        )
                    input_runway_items[tile] = input_item

        coal_trunk_x = common_input_x + 2
        coal_row_ys = sorted(
            math.floor(row_starts[output_item].y) - 1 for output_item in ordered_outputs
        )
        coal_placement_sources = [
            endpoint for endpoint in relevant_endpoints if endpoint.item == "coal"
        ]
        if not coal_placement_sources:
            raise MissionStrategyRequired(
                "smelting requires a registered coal endpoint"
            )
        coal_source_y = sum(
            endpoint.position.y for endpoint in coal_placement_sources
        ) / len(coal_placement_sources)
        coal_flows_south = coal_source_y <= (coal_row_ys[0] + coal_row_ys[-1]) / 2
        coal_trunk_ys = (
            list(range(coal_row_ys[0], coal_row_ys[-1] + 1))
            if coal_flows_south
            else list(range(coal_row_ys[-1], coal_row_ys[0] - 1, -1))
        )
        coal_trunk_actions: dict[int, str] = {}
        previous_coal_trunk = ""
        for trunk_y in coal_trunk_ys:
            coal_trunk_actions[trunk_y] = add_build(
                "transport-belt",
                Position(coal_trunk_x, trunk_y + 0.5),
                (Direction.SOUTH if coal_flows_south else Direction.NORTH),
                "coal-trunk:coal",
                "smelting-coal-trunk",
                depends_on=((previous_coal_trunk,) if previous_coal_trunk else ()),
            )
            previous_coal_trunk = coal_trunk_actions[trunk_y]
        for output_item in ordered_outputs:
            coal_y = math.floor(row_starts[output_item].y) - 1
            add_build(
                "inserter",
                Position(common_input_x + 1, coal_y + 0.5),
                Direction.EAST,
                f"coal-feed:{output_item}",
                f"smelting-coal-feed-{output_item}",
                depends_on=(
                    coal_trunk_actions[coal_y],
                    coal_row_belt_actions[output_item],
                ),
            )

        used_inputs: list[InputEndpoint] = []
        requirements = self._input_requirements(furnace_name)

        def endpoint_has_open_extraction(endpoint: InputEndpoint) -> bool:
            if (
                endpoint.egress_inserter_position is not None
                and endpoint.egress_belt_position is not None
            ):
                candidates = (
                    (
                        endpoint.egress_inserter_position,
                        endpoint.egress_belt_position,
                    ),
                )
            else:
                candidates = (
                    (
                        endpoint.position.offset(1, 0),
                        endpoint.position.offset(2, 0),
                    ),
                    (
                        endpoint.position.offset(-1, 0),
                        endpoint.position.offset(-2, 0),
                    ),
                    (
                        endpoint.position.offset(0, 1),
                        endpoint.position.offset(0, 2),
                    ),
                    (
                        endpoint.position.offset(0, -1),
                        endpoint.position.offset(0, -2),
                    ),
                )
            return any(
                _position_tile(inserter) not in blocked_world
                and _position_tile(belt) not in blocked_world
                for inserter, belt in candidates
            )

        allocatable_endpoints = tuple(
            endpoint for endpoint in endpoints if endpoint_has_open_extraction(endpoint)
        )
        allocations = tuple(
            ProceduralPlanner.allocate_inputs(
                allocatable_endpoints,
                requirements,
            )
        )
        allocated_by_endpoint = {
            allocation.endpoint_id: allocation.allocated_rate_per_minute
            for allocation in allocations
        }
        coal_source_inserter = (
            "fast-inserter" if "fast-inserter" in capabilities.entities else "inserter"
        )
        coal_source_capacity = (
            FAST_INSERTER_CHEST_RATE
            if coal_source_inserter == "fast-inserter"
            else 45.0
        )
        ore_source_inserter = coal_source_inserter
        ore_source_capacity = coal_source_capacity
        coal_route_endpoints = [
            endpoint
            for endpoint in endpoints
            if endpoint.item == "coal"
            for _ in range(
                math.ceil(
                    allocated_by_endpoint.get(endpoint.id, 0.0) / coal_source_capacity
                )
            )
        ]
        endpoint_route_uses: Counter[str] = Counter()

        def route_inputs(
            item: str,
            item_endpoints: list[InputEndpoint],
            target: Position,
            belt_material: str,
            *,
            source_inserter: str = "inserter",
        ) -> None:
            nonlocal longest_input_transit_ticks
            network_targets = [target]
            network_transit_ticks = {_position_tile(target): 0}
            collector_active = False
            collector_note = "not-attempted"
            endpoint_escape_tiles: dict[str, set[tuple[int, int]]] = {}
            for endpoint in endpoints:
                if (
                    endpoint.egress_inserter_position is not None
                    and endpoint.egress_belt_position is not None
                ):
                    direction = (
                        endpoint.egress_direction
                        if endpoint.egress_direction is not None
                        else endpoint.direction
                    )
                    dx, dy = {
                        Direction.NORTH: (0, -1),
                        Direction.EAST: (1, 0),
                        Direction.SOUTH: (0, 1),
                        Direction.WEST: (-1, 0),
                    }.get(direction, (1, 0))
                    escape_lane = {
                        _position_tile(
                            endpoint.position.offset(
                                dx * distance,
                                dy * distance,
                            )
                        )
                        for distance in range(1, 5)
                    }
                    endpoint_escape_tiles[endpoint.id] = {
                        (tile[0] + offset_x, tile[1] + offset_y)
                        for tile in escape_lane
                        for offset_x, offset_y in (
                            (0, 0),
                            (1, 0),
                            (-1, 0),
                            (0, 1),
                            (0, -1),
                        )
                    }
                else:
                    endpoint_escape_tiles[endpoint.id] = {
                        _position_tile(endpoint.position.offset(dx, dy))
                        for axis_x, axis_y in (
                            (1, 0),
                            (-1, 0),
                            (0, 1),
                            (0, -1),
                        )
                        for distance in (1, 2)
                        for dx, dy in ((axis_x * distance, axis_y * distance),)
                    }
            all_endpoint_escapes = {
                tile for tiles in endpoint_escape_tiles.values() for tile in tiles
            }
            protected_endpoint_egress.update(all_endpoint_escapes)
            collector_foreign_halo = {
                neighbor
                for tile, existing_material in belt_items.items()
                if existing_material != belt_material
                for neighbor in (
                    tile,
                    (tile[0] + 1, tile[1]),
                    (tile[0] - 1, tile[1]),
                    (tile[0], tile[1] + 1),
                    (tile[0], tile[1] - 1),
                )
            }
            foreign_input_runways = {
                tile
                for tile, runway_item in input_runway_items.items()
                if runway_item != belt_material
            }
            if len(item_endpoints) >= 3:
                collector_note = "no-clear-line"
                source_tiles = [
                    _position_tile(endpoint.position) for endpoint in item_endpoints
                ]
                minimum_x = min(tile[0] for tile in source_tiles)
                maximum_x = max(tile[0] for tile in source_tiles)
                minimum_y = min(tile[1] for tile in source_tiles)
                maximum_y = max(tile[1] for tile in source_tiles)
                horizontal_bank = maximum_x - minimum_x >= maximum_y - minimum_y
                collector_positions: list[Position] = []
                for offset in (4, 6, 8, 10):
                    if horizontal_bank:
                        collector_y = (
                            minimum_y - offset
                            if target.y <= (minimum_y + maximum_y) / 2
                            else maximum_y + offset
                        )
                        collector_start = Position(minimum_x, collector_y)
                        collector_end = Position(maximum_x + 2, collector_y)
                    else:
                        collector_x = (
                            maximum_x + offset
                            if target.x >= (minimum_x + maximum_x) / 2
                            else minimum_x - offset
                        )
                        collector_start = Position(collector_x, minimum_y)
                        collector_end = Position(collector_x, maximum_y + 2)
                    collector_blocked = (
                        blocked_world
                        | occupied
                        | belt_tiles
                        | collector_foreign_halo
                        | foreign_input_runways
                        | egress_tiles
                        | all_endpoint_escapes
                    )
                    collector_limit = _maximum_route_tiles(
                        collector_start,
                        collector_end,
                    )
                    if (
                        _position_tile(collector_start) in collector_blocked
                        or _position_tile(collector_end) in collector_blocked
                    ):
                        continue
                    candidate_path = _bounded_path(
                        collector_start,
                        collector_end,
                        collector_blocked,
                        collector_limit,
                    )
                    if not candidate_path:
                        continue
                    collector_positions = [
                        Position(
                            math.floor(position.x) + 0.5,
                            math.floor(position.y) + 0.5,
                        )
                        for position in candidate_path
                    ]
                    break
                if collector_positions:
                    exit_position = min(
                        (
                            collector_positions[0],
                            collector_positions[-1],
                        ),
                        key=lambda position: (
                            _distance_squared(position, target),
                            position.y,
                            position.x,
                        ),
                    )
                    collector_tiles = {
                        _position_tile(position) for position in collector_positions
                    }
                    collector_route_blocked = (
                        blocked_world
                        | occupied
                        | belt_tiles
                        | collector_foreign_halo
                        | foreign_input_runways
                        | egress_tiles
                        | all_endpoint_escapes
                        | (collector_tiles - {_position_tile(exit_position)})
                    ) - {_position_tile(target)}
                    collector_limit = _maximum_route_tiles(
                        exit_position,
                        target,
                    )
                    collector_route = _bounded_path(
                        exit_position,
                        target,
                        collector_route_blocked,
                        collector_limit,
                    )
                    if collector_route:
                        collector_note = (
                            f"{_position_tile(exit_position)}->{_position_tile(target)}"
                        )
                        collector_route_steps = tuple(
                            BeltRouteStep(
                                Position(
                                    math.floor(point.x) + 0.5,
                                    math.floor(point.y) + 0.5,
                                )
                            )
                            for point in collector_route
                        )
                        collector_suffix_ticks = _belt_route_suffix_ticks(
                            collector_route_steps,
                            self.catalog,
                        )
                        previous = ""
                        for path_index, point in enumerate(collector_route[:-1]):
                            following = collector_route[path_index + 1]
                            normalized = Position(
                                math.floor(point.x) + 0.5,
                                math.floor(point.y) + 0.5,
                            )
                            previous = add_build(
                                "transport-belt",
                                normalized,
                                _direction_between(
                                    _position_tile(point),
                                    _position_tile(following),
                                ),
                                f"collector-route:{belt_material}",
                                f"collector-{item}",
                                depends_on=((previous,) if previous else ()),
                            )
                        exit_tile = _position_tile(exit_position)
                        for route_index, route_step in enumerate(
                            collector_route_steps[:-1]
                        ):
                            network_transit_ticks[
                                _position_tile(route_step.position)
                            ] = collector_suffix_ticks[route_index]
                        exit_index = (
                            0
                            if exit_position == collector_positions[0]
                            else len(collector_positions) - 1
                        )
                        for collector_index, position in enumerate(collector_positions):
                            tile = _position_tile(position)
                            if tile == exit_tile:
                                continue
                            next_position = collector_positions[
                                collector_index - 1
                                if exit_index == 0
                                else collector_index + 1
                            ]
                            direction = _direction_between(
                                tile,
                                _position_tile(next_position),
                            )
                            add_build(
                                "transport-belt",
                                position,
                                direction,
                                f"collector:{belt_material}",
                                f"collector-{item}",
                            )
                            if exit_index == 0:
                                path_to_exit = tuple(
                                    BeltRouteStep(value)
                                    for value in reversed(
                                        collector_positions[: collector_index + 1]
                                    )
                                )
                            else:
                                path_to_exit = tuple(
                                    BeltRouteStep(value)
                                    for value in collector_positions[collector_index:]
                                )
                            path_ticks = _belt_route_suffix_ticks(
                                path_to_exit,
                                self.catalog,
                            )
                            network_transit_ticks[tile] = (
                                path_ticks[0] if path_ticks else 0
                            ) + network_transit_ticks.get(exit_tile, 0)
                        network_targets = list(collector_positions)
                        network_targets.extend(collector_route[:-1])
                        collector_active = True
                    else:
                        collector_note = (
                            f"no-route-from-{_position_tile(exit_position)}"
                        )
            for endpoint in sorted(
                item_endpoints,
                key=lambda value: (
                    _distance_squared(value.position, target),
                    value.position.y,
                    value.position.x,
                    value.id,
                ),
            ):
                selected_route = None
                route_diagnostics: list[str] = []
                foreign_belt_halo = {
                    neighbor
                    for tile, belt_item in belt_items.items()
                    if belt_item != belt_material
                    for neighbor in (
                        tile,
                        (tile[0] + 1, tile[1]),
                        (tile[0] - 1, tile[1]),
                        (tile[0], tile[1] + 1),
                        (tile[0], tile[1] - 1),
                    )
                }
                foreign_belt_discharge = {
                    (tile[0] + vector[0], tile[1] + vector[1])
                    for tile, belt_item in belt_items.items()
                    if belt_item != belt_material
                    for vector in (
                        {
                            Direction.NORTH: (0, -1),
                            Direction.EAST: (1, 0),
                            Direction.SOUTH: (0, 1),
                            Direction.WEST: (-1, 0),
                        }.get(
                            belt_directions.get(tile, -1),
                            (0, 0),
                        ),
                    )
                }
                generic_source_specs = (
                    (
                        endpoint.position.offset(1, 0),
                        endpoint.position.offset(2, 0),
                        Direction.WEST,
                    ),
                    (
                        endpoint.position.offset(-1, 0),
                        endpoint.position.offset(-2, 0),
                        Direction.EAST,
                    ),
                    (
                        endpoint.position.offset(0, 1),
                        endpoint.position.offset(0, 2),
                        Direction.NORTH,
                    ),
                    (
                        endpoint.position.offset(0, -1),
                        endpoint.position.offset(0, -2),
                        Direction.SOUTH,
                    ),
                )
                source_specs = generic_source_specs
                if (
                    endpoint.egress_inserter_position is not None
                    and endpoint.egress_belt_position is not None
                ):
                    outward_direction = (
                        endpoint.egress_direction
                        if endpoint.egress_direction is not None
                        else endpoint.direction
                    )
                    contracted_source = (
                        endpoint.egress_inserter_position,
                        endpoint.egress_belt_position,
                        {
                            Direction.NORTH: Direction.SOUTH,
                            Direction.EAST: Direction.WEST,
                            Direction.SOUTH: Direction.NORTH,
                            Direction.WEST: Direction.EAST,
                        }.get(outward_direction, Direction.WEST),
                    )
                    source_specs = (
                        (contracted_source,)
                        if endpoint_route_uses[endpoint.id] == 0
                        else generic_source_specs
                    )
                source_choices = tuple(
                    spec
                    for spec in source_specs
                    if (
                        _position_tile(spec[0])
                        not in (
                            blocked_world
                            | occupied
                            | belt_tiles
                            | foreign_belt_discharge
                            | foreign_input_runways
                            | egress_tiles
                        )
                        and _position_tile(spec[1])
                        not in (
                            blocked_world
                            | occupied
                            | belt_tiles
                            | foreign_belt_discharge
                            | foreign_input_runways
                            | egress_tiles
                        )
                    )
                )
                for inserter_position, start, direction in source_choices:
                    candidates = sorted(
                        network_targets,
                        key=lambda value: (
                            _distance_squared(start, value),
                            value.y,
                            value.x,
                        ),
                    )
                    for merge_target in candidates:
                        merge_tile = _position_tile(merge_target)
                        safe_ingress_tiles: set[tuple[int, int]] = set()
                        for ingress_tile in (
                            (merge_tile[0] + 1, merge_tile[1]),
                            (merge_tile[0], merge_tile[1] + 1),
                            (merge_tile[0], merge_tile[1] - 1),
                            (merge_tile[0] - 1, merge_tile[1]),
                        ):
                            if ingress_tile in (
                                blocked_world
                                | occupied
                                | belt_tiles
                                | foreign_input_runways
                                | egress_tiles
                                | (
                                    all_endpoint_escapes
                                    - endpoint_escape_tiles[endpoint.id]
                                )
                                | {_position_tile(inserter_position)}
                            ):
                                continue
                            receives_foreign_discharge = any(
                                belt_items.get(source_tile, belt_material)
                                != belt_material
                                and (
                                    source_tile[0] + vector[0],
                                    source_tile[1] + vector[1],
                                )
                                == ingress_tile
                                for source_tile in (
                                    (ingress_tile[0] + 1, ingress_tile[1]),
                                    (ingress_tile[0] - 1, ingress_tile[1]),
                                    (ingress_tile[0], ingress_tile[1] + 1),
                                    (ingress_tile[0], ingress_tile[1] - 1),
                                )
                                for vector in (
                                    {
                                        Direction.NORTH: (0, -1),
                                        Direction.EAST: (1, 0),
                                        Direction.SOUTH: (0, 1),
                                        Direction.WEST: (-1, 0),
                                    }.get(
                                        belt_directions.get(source_tile, -1),
                                        (0, 0),
                                    ),
                                )
                            )
                            if not receives_foreign_discharge:
                                safe_ingress_tiles.add(ingress_tile)
                        route_blocked = (
                            (
                                blocked_world
                                | occupied
                                | belt_tiles
                                | foreign_belt_discharge
                                | foreign_input_runways
                                | egress_tiles
                                | (
                                    all_endpoint_escapes
                                    - endpoint_escape_tiles[endpoint.id]
                                )
                                | {_position_tile(inserter_position)}
                            )
                            - {merge_tile}
                            - safe_ingress_tiles
                        )
                        route_limit = _maximum_route_tiles(
                            start,
                            merge_target,
                        )
                        candidate_path = _bounded_path(
                            start,
                            merge_target,
                            route_blocked,
                            route_limit,
                        )
                        if (
                            not candidate_path
                            and item == "coal"
                            and len(network_targets) == 1
                        ):
                            candidate_path = _bounded_outside_corridor_path(
                                start,
                                merge_target,
                                route_blocked,
                                route_limit,
                            )
                        route_steps = (
                            tuple(
                                BeltRouteStep(position) for position in candidate_path
                            )
                            if candidate_path
                            else ()
                        )
                        if (
                            not route_steps
                            and "underground-belt" in capabilities.entities
                            and self.catalog.entities.get("underground-belt")
                            is not None
                        ):
                            underground_blocked = set(route_blocked)
                            for _ in range(4):
                                underground_route = _bounded_path_with_underground(
                                    start,
                                    merge_target,
                                    underground_blocked,
                                    route_limit,
                                    tunnel_occupancy=underground_tunnels,
                                )
                                candidate_steps = (
                                    underground_route.steps
                                    if underground_route is not None
                                    else ()
                                )
                                conflicts: set[tuple[int, int]] = set()
                                candidate_entities: dict[
                                    tuple[int, int],
                                    tuple[str, str],
                                ] = {}
                                for route_step in candidate_steps[:-1]:
                                    route_tile = _position_tile(route_step.position)
                                    candidate_entity = (
                                        route_step.entity,
                                        route_step.belt_to_ground_type,
                                    )
                                    existing_candidate = candidate_entities.get(
                                        route_tile
                                    )
                                    existing_entity = entity_at.get(route_tile)
                                    if (
                                        existing_candidate is not None
                                        and existing_candidate != candidate_entity
                                    ) or (
                                        existing_entity is not None
                                        and existing_entity[0] != route_step.entity
                                    ):
                                        conflicts.add(route_tile)
                                    candidate_entities[route_tile] = candidate_entity
                                if not conflicts:
                                    route_steps = candidate_steps
                                    break
                                underground_blocked.update(conflicts)
                        if route_steps and len(route_steps) <= route_limit:
                            selected_route = (
                                inserter_position,
                                direction,
                                route_steps,
                                merge_target,
                            )
                            break
                        if len(route_diagnostics) < 4:
                            unrestricted = _bounded_path(
                                start,
                                merge_target,
                                set(),
                                route_limit,
                            )
                            unrestricted_tiles = {
                                _position_tile(position) for position in unrestricted
                            }
                            blocker_groups = {
                                "world": blocked_world,
                                "machines": occupied,
                                "belts": belt_tiles,
                                "foreign-belt-halo": foreign_belt_halo,
                                "foreign-belt-discharge": (foreign_belt_discharge),
                                "foreign-runways": foreign_input_runways,
                                "output-egress": egress_tiles,
                                "other-endpoint-egress": (
                                    all_endpoint_escapes
                                    - endpoint_escape_tiles[endpoint.id]
                                ),
                                "source-inserter": {_position_tile(inserter_position)},
                            }
                            goal_tile = _position_tile(merge_target)
                            goal_neighbors = (
                                (goal_tile[0] + 1, goal_tile[1]),
                                (goal_tile[0], goal_tile[1] + 1),
                                (goal_tile[0], goal_tile[1] - 1),
                                (goal_tile[0] - 1, goal_tile[1]),
                            )
                            start_tile = _position_tile(start)
                            start_neighbors = (
                                (start_tile[0] + 1, start_tile[1]),
                                (start_tile[0], start_tile[1] + 1),
                                (start_tile[0], start_tile[1] - 1),
                                (start_tile[0] - 1, start_tile[1]),
                            )
                            extended_route = _bounded_path(
                                start,
                                merge_target,
                                route_blocked,
                                route_limit + 64,
                            )
                            route_diagnostics.append(
                                f"{_position_tile(start)}->"
                                f"{_position_tile(merge_target)} "
                                f"limit={route_limit} direct-blockers="
                                + ",".join(
                                    name
                                    for name, tiles in blocker_groups.items()
                                    if unrestricted_tiles & tiles
                                )
                                + " goal-neighbors="
                                + ",".join(
                                    f"{neighbor}:"
                                    + "/".join(
                                        name
                                        for name, tiles in blocker_groups.items()
                                        if neighbor in tiles
                                    )
                                    for neighbor in goal_neighbors
                                )
                                + " start-neighbors="
                                + ",".join(
                                    f"{neighbor}:"
                                    + "/".join(
                                        name
                                        for name, tiles in blocker_groups.items()
                                        if neighbor in tiles
                                    )
                                    for neighbor in start_neighbors
                                )
                                + " safe-ingress="
                                + repr(sorted(safe_ingress_tiles))
                                + " repairs="
                                + ",".join(
                                    name
                                    for name, tiles in blocker_groups.items()
                                    if _bounded_path(
                                        start,
                                        merge_target,
                                        route_blocked - tiles,
                                        route_limit,
                                    )
                                )
                                + " extended-length="
                                + str(len(extended_route))
                            )
                    if selected_route is not None:
                        break
                if not source_choices:
                    raise MissionStrategyRequired(
                        f"no extraction side is open on endpoint {endpoint.id}"
                    )
                if selected_route is None:
                    raise MissionStrategyRequired(
                        "no crossing-free merge route connects endpoint "
                        f"{endpoint.id} at {_position_tile(endpoint.position)} "
                        f"to {_position_tile(target)}; collector="
                        f"{collector_active}:{collector_note}; "
                        f"network_tiles={len(network_targets)}; "
                        f"source_choices={len(source_choices)}; "
                        f"diagnostics={' | '.join(route_diagnostics)}"
                    )
                inserter_position, direction, route_steps, merge_target = selected_route
                suffix_ticks = _belt_route_suffix_ticks(
                    route_steps,
                    self.catalog,
                )
                downstream_ticks = network_transit_ticks.get(
                    _position_tile(merge_target),
                    0,
                )
                if suffix_ticks:
                    longest_input_transit_ticks = max(
                        longest_input_transit_ticks,
                        suffix_ticks[0] + downstream_ticks,
                    )
                underground_tunnels.update(_underground_tunnel_occupancy(route_steps))
                source_action = add_build(
                    source_inserter,
                    inserter_position,
                    direction,
                    f"source:{item}",
                    f"source-{endpoint.id}",
                )
                endpoint_route_uses[endpoint.id] += 1
                previous = source_action
                added_points: list[Position] = []
                for path_index, route_step in enumerate(route_steps[:-1]):
                    following = route_steps[path_index + 1]
                    point = route_step.position
                    normalized = Position(
                        math.floor(point.x) + 0.5,
                        math.floor(point.y) + 0.5,
                    )
                    belt_direction = (
                        route_step.direction
                        if route_step.direction is not None
                        else _direction_between(
                            _position_tile(point),
                            _position_tile(following.position),
                        )
                    )
                    belt_action = add_build(
                        route_step.entity,
                        normalized,
                        belt_direction,
                        f"route:{belt_material}",
                        f"route-{endpoint.id}",
                        depends_on=(previous,),
                        belt_to_ground_type=(route_step.belt_to_ground_type),
                    )
                    previous = belt_action
                    if route_step.entity == "transport-belt":
                        added_points.append(normalized)
                        network_transit_ticks[_position_tile(normalized)] = (
                            suffix_ticks[path_index] + downstream_ticks
                        )
                network_targets.extend(added_points)
                used_inputs.append(endpoint)

        try:
            for output_item in ordered_outputs:
                item = row_inputs[output_item]
                needed_rate = requirements[item]
                selected_endpoints: list[InputEndpoint] = []
                supplied = 0.0
                for endpoint in sorted(
                    (
                        value
                        for value in endpoints
                        if value.item == item
                        and allocated_by_endpoint.get(value.id, 0) > 0
                    ),
                    key=lambda value: (
                        value.position.y,
                        value.position.x,
                        value.id,
                    ),
                ):
                    selected_endpoints.append(endpoint)
                    supplied += allocated_by_endpoint[endpoint.id]
                    if supplied + 1e-6 >= needed_rate:
                        break
                selected = [
                    endpoint
                    for endpoint in selected_endpoints
                    for _ in range(
                        math.ceil(
                            allocated_by_endpoint[endpoint.id] / ore_source_capacity
                        )
                    )
                ]
                route_inputs(
                    item,
                    selected,
                    Position(
                        common_input_x,
                        row_starts[output_item].y,
                    ),
                    item,
                    source_inserter=ore_source_inserter,
                )
            route_inputs(
                "coal",
                coal_route_endpoints,
                Position(
                    coal_trunk_x,
                    coal_trunk_ys[0] + 0.5,
                ),
                "coal",
                source_inserter=coal_source_inserter,
            )
        except MissionStrategyRequired as exc:
            layout_search_stats["route_failures"] = (
                int(layout_search_stats["route_failures"]) + 1
            )
            if "no crossing-free" in str(exc) and len(rejected_layout_anchors) < 255:
                return self._plan(
                    sketch,
                    capabilities,
                    rejected_layout_anchors=(
                        *rejected_layout_anchors,
                        (anchor_x, row_y),
                    ),
                    layout_search_stats=layout_search_stats,
                )
            if "no crossing-free" in str(exc):
                raise MissionStrategyRequired(
                    f"{exc}; layout-search="
                    f"{json.dumps(layout_search_stats, sort_keys=True)}"
                ) from None
            raise

        layout_search_stats["routable_candidates"] = (
            int(layout_search_stats["routable_candidates"]) + 1
        )
        best_belt_count = layout_search_stats["best_belt_count"]
        if best_belt_count is None or required["transport-belt"] < int(best_belt_count):
            belt_breakdown = Counter(
                str(action.payload.get("block_id", "unassigned"))
                for action in actions
                if action.type == "build"
                and action.payload.get("entity") == "transport-belt"
            )
            layout_search_stats["best_belt_count"] = required["transport-belt"]
            layout_search_stats["best_anchor"] = {
                "x": anchor_x,
                "y": row_y,
            }
            layout_search_stats["best_belt_breakdown"] = dict(
                sorted(belt_breakdown.items())
            )

        transport_belt_budget_total = int(
            math.floor(
                self.mission.envelope.material_budget.get(
                    "transport-belt",
                    0,
                )
                * (1 + self.mission.envelope.tolerance)
                + 1e-6
            )
        )
        transport_belt_budget = transport_belt_budget_total - int(
            self.mission.consumed_materials.get(
                "transport-belt",
                0,
            )
        )
        if (
            transport_belt_budget_total > 0
            and required["transport-belt"] > transport_belt_budget
        ):
            layout_search_stats["over_budget_candidates"] = (
                int(layout_search_stats["over_budget_candidates"]) + 1
            )
            if len(rejected_layout_anchors) < 255:
                return self._plan(
                    sketch,
                    capabilities,
                    rejected_layout_anchors=(
                        *rejected_layout_anchors,
                        (anchor_x, row_y),
                    ),
                    layout_search_stats=layout_search_stats,
                )
            raise MissionStrategyRequired(
                "no compact smelting candidate fits the approved "
                f"transport-belt budget of {transport_belt_budget}; "
                f"layout-search="
                f"{json.dumps(layout_search_stats, sort_keys=True)}"
            )

        pole_spec = self.catalog.entities.get(pole_name)
        wire_distance = (
            max(4.0, pole_spec.max_wire_distance - 0.5) if pole_spec else 6.0
        )
        supply_range = max(
            2.0,
            pole_spec.supply_area_distance if pole_spec else 2.5,
        )
        pole_records = tuple(context.get("power_poles", []))
        anchor_record = min(
            pole_records,
            key=lambda value: _distance_squared(
                Position.from_dict(value.get("position")),
                Position(anchor_x, row_y),
            ),
        )
        power_anchor = Position.from_dict(anchor_record.get("position"))
        anchor_network_id = int(anchor_record.get("electric_network_id", 0) or 0)
        powered_poles = tuple(
            Position.from_dict(value.get("position"))
            for value in pole_records
            if (
                anchor_network_id == 0
                or int(value.get("electric_network_id", 0) or 0) == anchor_network_id
            )
        )
        pole_targets = sorted(
            (
                Position.from_dict(action.payload["position"])
                for action in actions
                if action.type == "build"
                and self.catalog.entities.get(str(action.payload.get("entity", "")))
                and self.catalog.entities[str(action.payload.get("entity", ""))].type
                == "inserter"
            ),
            key=lambda position: (position.y, position.x),
        )
        power_network: list[tuple[Position, str]] = [
            (position, "") for position in powered_poles
        ] or [(power_anchor, "")]
        forbidden = set(
            blocked_world
            | occupied
            | belt_tiles
            | egress_tiles
            | protected_endpoint_egress
            | set(input_runway_items)
        )
        coverage_radius = math.floor(supply_range)
        for target in pole_targets:
            if any(
                abs(position.x - target.x) <= supply_range
                and abs(position.y - target.y) <= supply_range
                for position, _ in power_network
            ):
                continue
            destinations = sorted(
                (
                    target.offset(offset_x, offset_y)
                    for offset_x in range(
                        -coverage_radius,
                        coverage_radius + 1,
                    )
                    for offset_y in range(
                        -coverage_radius,
                        coverage_radius + 1,
                    )
                    if _position_tile(target.offset(offset_x, offset_y))
                    not in forbidden
                ),
                key=lambda destination: (
                    min(
                        _distance_squared(source, destination)
                        for source, _ in power_network
                    ),
                    _distance_squared(destination, target),
                    destination.y,
                    destination.x,
                ),
            )
            selected: tuple[tuple[Position, ...], str] | None = None
            for destination in destinations:
                for source, previous_action in sorted(
                    power_network,
                    key=lambda value: (
                        _distance_squared(value[0], destination),
                        value[0].y,
                        value[0].x,
                    ),
                ):
                    points = _wire_chain_points(
                        source,
                        destination,
                        forbidden,
                        wire_distance,
                    )
                    if points:
                        selected = (points, previous_action)
                        break
                if selected is not None:
                    break
            if selected is None:
                layout_search_stats["power_route_failures"] = (
                    int(layout_search_stats["power_route_failures"]) + 1
                )
                if len(rejected_layout_anchors) < 255:
                    return self._plan(
                        sketch,
                        capabilities,
                        rejected_layout_anchors=(
                            *rejected_layout_anchors,
                            (anchor_x, row_y),
                        ),
                        layout_search_stats=layout_search_stats,
                    )
                raise MissionStrategyRequired(
                    "could not route a connected smelting power pole to "
                    f"{target.x:g},{target.y:g}; layout-search="
                    f"{json.dumps(layout_search_stats, sort_keys=True)}"
                )
            points, previous_action = selected
            for point in points:
                pole_action = add_build(
                    pole_name,
                    point,
                    Direction.NORTH,
                    "smelting-power",
                    "smelting-power",
                    depends_on=((previous_action,) if previous_action else ()),
                )
                forbidden.add(_position_tile(point))
                power_network.append((point, pole_action))
                previous_action = pole_action

        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        targets = tuple(
            VerificationTarget(
                item,
                rate,
                rate * 0.9,
                "final",
            )
            for item, rate in outputs.items()
        )
        primary_output = ordered_outputs[0]
        transport_belt = self.catalog.entities.get("transport-belt")
        belt_speed = (
            transport_belt.belt_speed
            if transport_belt is not None and transport_belt.belt_speed > 0
            else 0.03125
        )
        row_distribution_tiles = max(
            abs(math.floor(common_input_x) - math.floor(row_starts[output_item].x))
            for output_item in ordered_outputs
        )
        coal_trunk_tiles = max(coal_row_ys) - min(coal_row_ys)
        internal_distribution_ticks = math.ceil(
            (row_distribution_tiles + coal_trunk_tiles) / belt_speed
        )
        verification_warmup_ticks = max(
            3600,
            longest_input_transit_ticks
            + internal_distribution_ticks
            + SMELTING_STEADY_STATE_BUFFER_TICKS,
        )
        verification_deadline_ticks = max(
            21600,
            verification_warmup_ticks + 14400,
        )
        verification = VerificationSpec(
            primary_output,
            outputs[primary_output],
            outputs[primary_output] * 0.9,
            targets=targets,
            domain="smelting-outputs",
            warmup_ticks=verification_warmup_ticks,
            deadline_ticks=verification_deadline_ticks,
            contracts={
                "endpoints": output_contracts,
                "pause_and_release_inputs_on_complete": batch_production,
            },
        )
        quote = {
            "materials": dict(required),
            "power_kw": (
                required["inserter"] * 13.0 + required["long-handed-inserter"] * 20.0
            ),
            "area_tiles": _area_for_previews(previews),
            "layout_row_y": row_y,
            "layout_anchor_x": anchor_x,
            "layout_retry_count": len(rejected_layout_anchors),
            "planning_bounds": {
                key: float(bounds[key])
                for key in (
                    "left_top_x",
                    "left_top_y",
                    "right_bottom_x",
                    "right_bottom_y",
                )
            },
            "planning_center": {
                "x": (
                    float(configured_center["x"])
                    if isinstance(configured_center, dict)
                    and configured_center.get("x") is not None
                    else (float(bounds["left_top_x"]) + float(bounds["right_bottom_x"]))
                    / 2
                ),
                "y": center_y,
            },
            "natural_obstacle_clearing": allow_natural_clearing,
            "input_transit_ticks": longest_input_transit_ticks,
            "internal_distribution_ticks": internal_distribution_ticks,
        }
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Burner-furnace smelting rows use separate ore, fuel, and "
                "collection belts with routable output buffers."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every furnace receives its approved ingredient and coal "
                "from dedicated capacity-bounded belts.",
                "Every product leaves on a separate collection belt.",
                "Every smelting output buffer is registered for downstream stages.",
                "Measured smelting production reaches the approved rates.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=Position(anchor_x, row_y),
            expected_metrics=outputs,
            planner_version=self.id,
            input_endpoints=tuple(
                {endpoint.id: endpoint for endpoint in used_inputs}.values()
            ),
            input_allocations=allocations,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=6,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _endpoints(self) -> tuple[InputEndpoint, ...]:
        return tuple(
            sorted(
                (
                    InputEndpoint.from_dict(value)
                    for value in self.snapshot.input_endpoints
                    if str(value.get("force", "")) == self.mission.spec.force
                    and str(value.get("surface", ""))
                    in self.mission.envelope.approved_surfaces
                ),
                key=lambda value: (
                    value.item,
                    value.position.y,
                    value.position.x,
                    value.id,
                ),
            )
        )

    def _furnace_name(self, capabilities: CapabilitySnapshot) -> str:
        return next(
            (
                name
                for name in ("steel-furnace", "stone-furnace")
                if name in capabilities.entities
            ),
            "",
        )

    def _furnace_rate(self, furnace_name: str, output_item: str) -> float:
        recipe = self.catalog.recipe_for_product(output_item)
        machine = self.catalog.machines.get(furnace_name)
        if recipe is None or machine is None:
            return 18.75
        output = sum(
            product.amount * product.probability
            for product in recipe.products
            if product.name == output_item
        )
        return 60 * machine.crafting_speed / recipe.energy * max(output, 1)

    def _output_rates(self) -> dict[str, float]:
        configured = self.stage.verification.get("output_rates") or {}
        if configured:
            return {
                str(item): float(rate)
                for item, rate in sorted(configured.items())
                if float(rate) > 0
            }
        return {"iron-plate": 330.0, "copper-plate": 90.0}

    def _smelting_input(self, output_item: str) -> str:
        recipe = self.catalog.recipe_for_product(output_item)
        if recipe is None or recipe.category != "smelting":
            raise MissionStrategyRequired(
                f"no enabled smelting recipe produces {output_item}"
            )
        ingredients = [
            ingredient for ingredient in recipe.ingredients if ingredient.type == "item"
        ]
        if len(ingredients) != 1 or len(recipe.ingredients) != 1:
            raise MissionStrategyRequired(
                f"{recipe.name} is not a deterministic one-input smelting recipe"
            )
        return ingredients[0].name

    def _input_requirements(self, furnace_name: str) -> dict[str, float]:
        requirements: dict[str, float] = {}
        furnace_count = 0
        for output_item, output_rate in self._output_rates().items():
            recipe = self.catalog.recipe_for_product(output_item)
            input_item = self._smelting_input(output_item)
            output_amount = sum(
                product.amount * product.probability
                for product in recipe.products
                if product.name == output_item
            )
            ingredient = next(
                value for value in recipe.ingredients if value.name == input_item
            )
            requirements[input_item] = (
                requirements.get(input_item, 0.0)
                + output_rate * ingredient.amount / output_amount
            )
            furnace_count += math.ceil(
                output_rate / self._furnace_rate(furnace_name, output_item)
            )
        coal_rate = furnace_count * 90 * 60 / 4_000
        requirements["coal"] = requirements.get("coal", 0.0) + coal_rate
        return requirements
