from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from itertools import permutations
from typing import Any

from factorio_companion.capabilities.site_support import (
    BULK_INSERTER_CHEST_RATE,
    FAST_INSERTER_CHEST_RATE,
    MINING_ENDPOINT_EGRESS_RUNWAY,
    TRANSPORT_BELT_SINGLE_LANE_RATE,
)
from factorio_companion.capabilities.site_support import (
    area_for_previews as _area_for_previews,
)
from factorio_companion.capabilities.site_support import (
    distance_squared as _distance_squared,
)
from factorio_companion.capabilities.site_support import (
    fanout_clearance as _fanout_clearance,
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
    site_water_tiles as _site_water_tiles,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.enums import (
    RiskLevel,
)
from factorio_companion.contracts.models.world import (
    FluidEndpoint,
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
from factorio_companion.generic_production import (
    GenericProductionCompiler,
)
from factorio_companion.geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
    fluid_connection_points,
)
from factorio_companion.geometry.routing import (
    BeltRouteStep,
    emit_belt_route_steps,
)
from factorio_companion.geometry.routing import (
    bounded_path as _bounded_path,
)
from factorio_companion.geometry.routing import (
    bounded_path_with_underground as _bounded_path_with_underground,
)
from factorio_companion.geometry.routing import (
    bounded_wire_path as _bounded_wire_path,
)
from factorio_companion.geometry.routing import (
    maximum_route_tiles as _maximum_route_tiles,
)
from factorio_companion.geometry.routing import (
    underground_tunnel_occupancy as _underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.packages import (
    make_work_packages as _make_work_packages,
)


class MiningCapabilityPlanner:
    id = "nauvis-mining-v1"
    rate_per_drill = 30.0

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
        if domain != "mining":
            return False, (f"domain {domain or 'unspecified'} is not mining",)
        reasons: list[str] = []
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current mining compiler supports Nauvis only")
        if "electric-mining-drill" not in capabilities.entities:
            reasons.append("electric-mining-drill is not currently placeable")
        preferred_chest = str(sketch.strategy_preferences.get("output_chest", ""))
        if not self._chest_name(capabilities, preferred_chest):
            reasons.append("no currently placeable output chest is available")
        if not self._pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        samples = self._resource_samples(sketch)
        for item, rate in sorted(self._build_rates().items()):
            if not samples.get(item, []):
                reasons.append(
                    f"bounded survey has no {item} samples for the requested "
                    f"{rate:g}/min output"
                )
        fluid_requirements = self._fluid_requirements(self._build_rates())
        if fluid_requirements:
            if "pipe" not in capabilities.entities:
                reasons.append("fluid-assisted mining requires placeable pipe")
            drill = self.catalog.entities.get("electric-mining-drill")
            if drill is None or not fluid_connection_points(
                drill,
                Position(0.5, 0.5),
                direction=Direction.NORTH,
            ):
                reasons.append(
                    "electric-mining-drill exposes no catalogued fluid input ports"
                )
            try:
                GenericProductionCompiler._allocate_fluids(
                    self._fluid_endpoints(),
                    fluid_requirements,
                )
            except ValueError as exc:
                reasons.append(str(exc))
        if not (self.snapshot.site_context or {}).get("power_poles"):
            reasons.append("mining stage has no existing power anchor")
        return not reasons, tuple(reasons)

    def _resource_samples(
        self,
        sketch: PlanSketch,
    ) -> dict[str, list[dict[str, Any]]]:
        context = self.snapshot.site_context or {}
        raw_samples = {
            str(name): [dict(value) for value in values]
            for name, values in (context.get("resource_samples_by_name") or {}).items()
        }
        preferred_ids = {
            str(value)
            for value in sketch.strategy_preferences.get(
                "preferred_resource_patch_ids",
                (),
            )
            if str(value)
        }
        if not preferred_ids:
            return raw_samples
        bounds_by_resource: dict[
            str,
            list[tuple[float, float, float, float]],
        ] = {}
        for resource, patches in (
            context.get("resource_patches_by_name") or {}
        ).items():
            for patch in patches:
                if str(patch.get("id", "")) not in preferred_ids:
                    continue
                bounds = dict(patch.get("bounding_box") or {})
                left = bounds.get("left_top_x", bounds.get("left"))
                top = bounds.get("left_top_y", bounds.get("top"))
                right = bounds.get(
                    "right_bottom_x",
                    bounds.get("right"),
                )
                bottom = bounds.get(
                    "right_bottom_y",
                    bounds.get("bottom"),
                )
                if None in {left, top, right, bottom}:
                    continue
                bounds_by_resource.setdefault(
                    str(resource),
                    [],
                ).append(
                    (
                        float(left),
                        float(top),
                        float(right),
                        float(bottom),
                    )
                )
        return {
            resource: [
                sample
                for sample in samples
                for position in (Position.from_dict(sample.get("position")),)
                if any(
                    left <= position.x <= right and top <= position.y <= bottom
                    for left, top, right, bottom in bounds_by_resource.get(
                        resource,
                        (),
                    )
                )
            ]
            for resource, samples in raw_samples.items()
        }

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._plan(sketch, capabilities)
        drill_count = plan.required_items.get("electric-mining-drill", 0)
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=drill_count * 90.0,
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=900.0 - len(plan.actions) / 1000.0,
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
        contracts = plan.verification.contracts if plan.verification else {}
        registered = {
            str(value.get("id", "")) for value in observation.get("inputs", [])
        }
        expected = {
            str(value.get("endpoint_id", ""))
            for value in contracts.get("endpoints", [])
        }
        return {
            "ok": expected.issubset(registered),
            "missing_endpoints": sorted(expected - registered),
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        chest_name = self._chest_name(
            capabilities,
            str(sketch.strategy_preferences.get("output_chest", "")),
        )
        pole_name = self._pole_name(capabilities)
        if not chest_name or not pole_name:
            raise MissionStrategyRequired(
                "mining requires a currently placeable chest and electric pole"
            )
        context = self.snapshot.site_context or {}
        samples_by_name = self._resource_samples(sketch)
        pole_records = tuple(context.get("power_poles", []))
        producer_network_ids = {
            int(value.get("electric_network_id", 0) or 0)
            for value in context.get("power_producers", [])
            if int(value.get("electric_network_id", 0) or 0) > 0
        }
        live_pole_records = tuple(
            value
            for value in pole_records
            if (
                not producer_network_ids
                or int(value.get("electric_network_id", 0) or 0) in producer_network_ids
            )
        )
        if producer_network_ids and not live_pole_records:
            raise MissionStrategyRequired(
                "mining stage has no pole on a producer-backed electric network"
            )
        resource_tiles_by_name = {
            str(name): {
                _position_tile(Position.from_dict(value.get("position")))
                for value in values
            }
            for name, values in samples_by_name.items()
        }
        water_tiles = _site_water_tiles(context)
        blocked = _site_blocked_tiles(context) | water_tiles
        blocker_types_by_tile: dict[tuple[int, int], set[str]] = {}
        for value in (
            *context.get("blockers", []),
            *context.get("power_poles", []),
        ):
            blocker_type = str(value.get("type") or value.get("name") or "entity")
            for tile in _site_blocked_tiles({"blockers": [value]}):
                blocker_types_by_tile.setdefault(tile, set()).add(blocker_type)
        drill_clearance = _site_blocked_tiles(context, padding=1) | water_tiles
        occupied: set[tuple[int, int]] = set()
        egress_tiles: set[tuple[int, int]] = set()
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        endpoint_contracts: list[dict[str, Any]] = []
        drill_positions: list[Position] = []
        collection_power_targets: list[Position] = []
        source_buffers: dict[str, list[dict[str, Any]]] = {}
        selection_origins = tuple(
            Position.from_dict(value.get("position"))
            for value in live_pole_records
            if value.get("position")
        )
        configured_center = self.mission.spec.constraints.get(
            "planning_center",
        )
        selection_center = (
            Position.from_dict(configured_center)
            if isinstance(configured_center, dict)
            else Position.from_dict(context.get("center"))
        )
        if not selection_origins and isinstance(configured_center, dict):
            selection_origins = (selection_center,)

        def reserve_footprint(position: Position, radius: int) -> None:
            center_x, center_y = _position_tile(position)
            occupied.update(
                (x, y)
                for x in range(center_x - radius, center_x + radius + 1)
                for y in range(center_y - radius, center_y + radius + 1)
            )

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            depends_on: tuple[str, ...] = (),
            *,
            belt_to_ground_type: str = "",
        ) -> str:
            action_id = f"build-{len(actions):04d}-{entity}"
            payload = {
                "entity": entity,
                "item": entity,
                "position": position.to_dict(),
                "direction": direction,
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
            }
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
            return action_id

        build_rates = self._build_rates()
        fluid_requirements = self._fluid_requirements(build_rates)
        fluid_endpoints = self._fluid_endpoints()
        fluid_allocations = (
            GenericProductionCompiler._allocate_fluids(
                fluid_endpoints,
                fluid_requirements,
            )
            if fluid_requirements
            else ()
        )
        local_output_buffers = bool(
            sketch.strategy_preferences.get(
                "local_output_buffers",
                False,
            )
        )
        if local_output_buffers and fluid_requirements:
            raise MissionStrategyRequired(
                "local mining output buffers do not support fluid-assisted ores"
            )
        allocated_fluid_endpoint_ids = {
            allocation.endpoint_id
            for allocation in fluid_allocations
            if allocation.allocated_rate_per_minute > 0
        }
        used_fluid_endpoints = tuple(
            endpoint
            for endpoint in fluid_endpoints
            if endpoint.id in allocated_fluid_endpoint_ids
        )
        mining_productivity_multiplier = 1.0 + max(
            0.0,
            float(
                capabilities.modifiers.get(
                    "mining_drill_productivity_bonus",
                    0.0,
                )
            ),
        )
        for item, target_rate in sorted(build_rates.items()):
            if target_rate <= 0:
                continue
            rate_per_drill = self._rate_per_drill(item) * mining_productivity_multiplier
            count = math.ceil(target_rate / rate_per_drill)
            resource = self.catalog.resources.get(item)
            requires_fluid = bool(resource and resource.required_fluid)
            drill_spec = self.catalog.entities.get("electric-mining-drill")
            samples = [
                Position.from_dict(value.get("position"))
                for value in samples_by_name.get(item, [])
            ]
            candidate_centers = {
                (
                    math.floor(sample.x) + offset_x,
                    math.floor(sample.y) + offset_y,
                )
                for sample in samples
                for offset_x in (range(-2, 3) if requires_fluid else (0,))
                for offset_y in (range(-2, 3) if requires_fluid else (0,))
            }
            incompatible_resource_tiles = {
                tile
                for name, tiles in resource_tiles_by_name.items()
                if name != item
                for tile in tiles
            }
            minimum_drill_spacing = (
                5 if requires_fluid else (8 if len(samples) >= count * 3 else 4)
            )
            selected: list[
                tuple[
                    Position,
                    Position,
                    int,
                    tuple[Position, int, tuple[Position, ...]] | None,
                    Position,
                ]
            ] = []
            base_occupied = set(occupied)
            base_egress_tiles = set(egress_tiles)
            spacing_attempts = tuple(dict.fromkeys((minimum_drill_spacing, 4)))
            for drill_spacing in spacing_attempts:
                selected = []
                occupied.clear()
                occupied.update(base_occupied)
                egress_tiles.clear()
                egress_tiles.update(base_egress_tiles)
                for sample in (
                    Position(x + 0.5, y + 0.5)
                    for x, y in sorted(
                        candidate_centers,
                        key=lambda value: (
                            min(
                                (
                                    (value[0] + 0.5 - origin.x) ** 2
                                    + (value[1] + 0.5 - origin.y) ** 2
                                    for origin in selection_origins
                                ),
                                default=0.0,
                            ),
                            value[1],
                            value[0],
                        ),
                    )
                ):
                    center = Position(
                        math.floor(sample.x) + 0.5,
                        math.floor(sample.y) + 0.5,
                    )
                    if any(
                        max(
                            abs(center.x - prior[0].x),
                            abs(center.y - prior[0].y),
                        )
                        < drill_spacing
                        for prior in selected
                    ):
                        continue
                    drill_tiles = {
                        (x, y)
                        for x in range(
                            _position_tile(center)[0] - 1,
                            _position_tile(center)[0] + 2,
                        )
                        for y in range(
                            _position_tile(center)[1] - 1,
                            _position_tile(center)[1] + 2,
                        )
                    }
                    resource_search_tiles = {
                        (x, y)
                        for x in range(
                            _position_tile(center)[0] - 2,
                            _position_tile(center)[0] + 3,
                        )
                        for y in range(
                            _position_tile(center)[1] - 2,
                            _position_tile(center)[1] + 3,
                        )
                    }
                    if (
                        drill_tiles & (drill_clearance | occupied | egress_tiles)
                        or not (
                            resource_search_tiles
                            & resource_tiles_by_name.get(item, set())
                        )
                        or resource_search_tiles & incompatible_resource_tiles
                    ):
                        continue
                    output_choice = None
                    nearest_origin = min(
                        selection_origins,
                        key=lambda origin: (
                            _distance_squared(center, origin),
                            origin.y,
                            origin.x,
                        ),
                        default=selection_center,
                    )
                    delta_x = nearest_origin.x - center.x
                    delta_y = nearest_origin.y - center.y
                    if abs(delta_y) >= abs(delta_x):
                        preferred_direction = (
                            Direction.NORTH if delta_y <= 0 else Direction.SOUTH
                        )
                    else:
                        preferred_direction = (
                            Direction.WEST if delta_x <= 0 else Direction.EAST
                        )
                    direction_order = {
                        Direction.NORTH: (
                            Direction.NORTH,
                            Direction.WEST,
                            Direction.EAST,
                            Direction.SOUTH,
                        ),
                        Direction.SOUTH: (
                            Direction.SOUTH,
                            Direction.EAST,
                            Direction.WEST,
                            Direction.NORTH,
                        ),
                        Direction.WEST: (
                            Direction.WEST,
                            Direction.NORTH,
                            Direction.SOUTH,
                            Direction.EAST,
                        ),
                        Direction.EAST: (
                            Direction.EAST,
                            Direction.SOUTH,
                            Direction.NORTH,
                            Direction.WEST,
                        ),
                    }[preferred_direction]
                    offsets = {
                        Direction.NORTH: (0, -2),
                        Direction.EAST: (2, 0),
                        Direction.SOUTH: (0, 2),
                        Direction.WEST: (-2, 0),
                    }
                    for direction in direction_order:
                        offset = offsets[direction]
                        chest = center.offset(*offset)
                        tile = _position_tile(chest)
                        direction_offset = {
                            Direction.EAST: (1, 0),
                            Direction.WEST: (-1, 0),
                            Direction.SOUTH: (0, 1),
                            Direction.NORTH: (0, -1),
                        }[direction]
                        base_egress = {
                            _position_tile(
                                chest.offset(
                                    direction_offset[0] * distance,
                                    direction_offset[1] * distance,
                                )
                            )
                            for distance in (
                                range(1, 7)
                                if local_output_buffers
                                else (range(1, 3) if requires_fluid else ())
                            )
                        }
                        lateral_offset = (
                            -direction_offset[1],
                            direction_offset[0],
                        )
                        escape_offsets = (
                            (
                                (
                                    direction_offset[0] * 3,
                                    direction_offset[1] * 3,
                                ),
                                (
                                    direction_offset[0] * 2 + lateral_offset[0],
                                    direction_offset[1] * 2 + lateral_offset[1],
                                ),
                                (
                                    direction_offset[0] * 2 - lateral_offset[0],
                                    direction_offset[1] * 2 - lateral_offset[1],
                                ),
                            )
                            if requires_fluid
                            else (
                                (
                                    0,
                                    0,
                                ),
                            )
                        )
                        for escape_offset in escape_offsets:
                            escape_position = chest.offset(*escape_offset)
                            candidate_egress = {
                                *base_egress,
                                _position_tile(escape_position),
                            }
                            unavailable = (
                                blocked | occupied | drill_tiles | egress_tiles
                            )
                            if tile in unavailable or not candidate_egress.isdisjoint(
                                unavailable
                            ):
                                continue
                            fluid_port = None
                            if requires_fluid and drill_spec is not None:
                                fluid_source_positions = tuple(
                                    endpoint.connection_position or endpoint.position
                                    for endpoint in used_fluid_endpoints
                                    if endpoint.fluid == resource.required_fluid
                                )
                                fluid_ports = []
                                for (
                                    port_position,
                                    port_direction,
                                ) in fluid_connection_points(
                                    drill_spec,
                                    center,
                                    direction=direction,
                                ):
                                    clearance = _fanout_clearance(
                                        port_position,
                                        port_direction,
                                        0,
                                        forward_distance=1,
                                    )
                                    fluid_ports.append(
                                        (
                                            port_position,
                                            port_direction,
                                            clearance,
                                        )
                                    )
                                fluid_ports.sort(
                                    key=lambda value: (
                                        min(
                                            (
                                                _distance_squared(
                                                    source,
                                                    value[0],
                                                )
                                                for source in (fluid_source_positions)
                                            ),
                                            default=0.0,
                                        ),
                                        int(value[1]),
                                        value[0].y,
                                        value[0].x,
                                    ),
                                )
                                fluid_port = next(
                                    (
                                        value
                                        for value in fluid_ports
                                        if {
                                            _position_tile(value[0]),
                                            *(
                                                _position_tile(position)
                                                for position in value[2]
                                            ),
                                        }.isdisjoint(
                                            unavailable | candidate_egress | {tile}
                                        )
                                    ),
                                    None,
                                )
                                if fluid_port is None:
                                    continue
                            output_choice = (
                                chest,
                                direction,
                                candidate_egress,
                                fluid_port,
                                escape_position,
                            )
                            break
                        if output_choice is not None:
                            break
                    if output_choice is None:
                        continue
                    selected.append(
                        (
                            center,
                            output_choice[0],
                            output_choice[1],
                            output_choice[3],
                            output_choice[4],
                        )
                    )
                    reserve_footprint(center, 1)
                    occupied.add(_position_tile(output_choice[0]))
                    egress_tiles.update(output_choice[2])
                    if output_choice[3] is not None:
                        occupied.add(_position_tile(output_choice[3][0]))
                        occupied.update(
                            _position_tile(position) for position in output_choice[3][2]
                        )
                    if len(selected) >= count:
                        break
                if len(selected) >= count:
                    break
            if len(selected) < count:
                raise MissionStrategyRequired(
                    f"could not place {count} non-overlapping {item} drills "
                    "inside the surveyed resource patch"
                )
            for index, (
                drill,
                chest,
                direction,
                fluid_port,
                route_clearance,
            ) in enumerate(selected, start=1):
                block_id = f"mining-{item}-{index:02d}"
                direction_offset = {
                    Direction.EAST: (1, 0),
                    Direction.WEST: (-1, 0),
                    Direction.SOUTH: (0, 1),
                    Direction.NORTH: (0, -1),
                }[direction]
                direct_output = not requires_fluid
                if direct_output:
                    chest_action = (
                        add_build(
                            chest_name,
                            chest,
                            Direction.NORTH,
                            f"local-buffer:{item}",
                            block_id,
                        )
                        if local_output_buffers
                        else ""
                    )
                    drill_action = add_build(
                        "electric-mining-drill",
                        drill,
                        direction,
                        f"mine:{item}",
                        block_id,
                        ((chest_action,) if chest_action else ()),
                    )
                    egress_inserter_position = None
                    egress_belt_position = chest
                    route_clearance_tiles = (_position_tile(chest),)
                else:
                    egress_inserter_position = chest.offset(*direction_offset)
                    egress_belt_position = chest.offset(
                        direction_offset[0] * 2,
                        direction_offset[1] * 2,
                    )
                    chest_action = add_build(
                        chest_name,
                        chest,
                        Direction.NORTH,
                        f"buffer:{item}",
                        block_id,
                    )
                    drill_action = add_build(
                        "electric-mining-drill",
                        drill,
                        direction,
                        f"mine:{item}",
                        block_id,
                        (chest_action,),
                    )
                    route_clearance_tiles = (_position_tile(route_clearance),)
                source_buffers.setdefault(item, []).append(
                    {
                        "drill_position": drill,
                        "position": chest,
                        "chest_action": chest_action,
                        "drill_action": drill_action,
                        "direct_output": direct_output,
                        "direction": direction,
                        "fluid_port": fluid_port,
                        "route_clearance_tiles": route_clearance_tiles,
                        "egress_inserter_position": (egress_inserter_position),
                        "egress_belt_position": egress_belt_position,
                    }
                )
                drill_positions.append(drill)

        if "bulk-inserter" in capabilities.entities:
            collector_inserter = "bulk-inserter"
            collector_capacity = BULK_INSERTER_CHEST_RATE
        elif "fast-inserter" in capabilities.entities:
            collector_inserter = "fast-inserter"
            collector_capacity = FAST_INSERTER_CHEST_RATE
        else:
            collector_inserter = "inserter"
            collector_capacity = 45.0
        belt_tiles: set[tuple[int, int]] = set()
        belt_items: dict[tuple[int, int], str] = {}

        def make_route_step_emitter(
            collector_actions_by_tile: dict[tuple[int, int], str],
            route_item: str,
            route_block_id: str,
        ) -> Callable[[BeltRouteStep, int, tuple[str, ...]], str]:
            def emit_route_step(
                step: BeltRouteStep,
                belt_direction: int,
                dependencies: tuple[str, ...],
            ) -> str:
                tile = _position_tile(step.position)
                existing_action = collector_actions_by_tile.get(tile)
                if existing_action is not None:
                    return existing_action
                belt_action = add_build(
                    step.entity,
                    Position(
                        math.floor(step.position.x) + 0.5,
                        math.floor(step.position.y) + 0.5,
                    ),
                    belt_direction,
                    f"route:{route_item}",
                    route_block_id,
                    dependencies,
                    belt_to_ground_type=step.belt_to_ground_type,
                )
                belt_tiles.add(tile)
                belt_items[tile] = route_item
                collector_actions_by_tile[tile] = belt_action
                return belt_action

            return emit_route_step

        underground_tunnels = {
            (tile[0], tile[1], axis)
            for value in context.get("blockers", [])
            if str(value.get("name", "")) == "underground-belt"
            for tile in (_position_tile(Position.from_dict(value.get("position"))),)
            for axis in (0, 1)
        }
        planning_center = selection_center
        zone = dict(
            (self.mission.envelope.expansion_zones[0]).get("area")
            or self.mission.envelope.expansion_zones[0]
        )

        def in_zone(position: Position) -> bool:
            return float(zone["left_top_x"]) <= position.x <= float(
                zone["right_bottom_x"]
            ) and float(zone["left_top_y"]) <= position.y <= float(
                zone["right_bottom_y"]
            )

        pipe_actions, fluid_route_contracts = self._compile_fluid_network(
            source_buffers=source_buffers,
            fluid_requirements=fluid_requirements,
            used_fluid_endpoints=used_fluid_endpoints,
            blocked=blocked,
            occupied=occupied,
            egress_tiles=egress_tiles,
            context=context,
            capabilities=capabilities,
        )
        actions.extend(pipe_actions)
        for action in pipe_actions:
            entity = str(action.payload.get("entity", "pipe"))
            position = Position.from_dict(action.payload["position"])
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": int(action.payload.get("direction", Direction.NORTH)),
                    "role": (f"mining-fluid:{action.payload.get('fluid', '')}"),
                    "block_id": str(action.payload.get("block_id", "")),
                }
            )
            required[str(action.payload.get("item", entity))] += 1
            occupied.add(_position_tile(position))

        for item in sorted(source_buffers):
            rate_per_drill = self._rate_per_drill(item) * mining_productivity_multiplier
            if local_output_buffers:
                remaining_rate = build_rates[item]
                for endpoint_index, source in enumerate(
                    sorted(
                        source_buffers[item],
                        key=lambda value: (
                            value["position"].y,
                            value["position"].x,
                        ),
                    ),
                    1,
                ):
                    endpoint_rate = min(remaining_rate, rate_per_drill)
                    if endpoint_rate <= 0:
                        break
                    remaining_rate -= endpoint_rate
                    chest_position = source["position"]
                    endpoint_id = (
                        f"fc-mission-input-{self.mission.spec.id}-"
                        f"{self.stage.id}-{item}-{endpoint_index:02d}"
                    )
                    register_id = f"register-{item}-{endpoint_index:02d}"
                    actions.append(
                        PlanAction(
                            register_id,
                            "register_input",
                            f"Register local {item} mining buffer.",
                            {
                                "endpoint_id": endpoint_id,
                                "entity": chest_name,
                                "item": item,
                                "rate_per_minute": endpoint_rate,
                                "position": chest_position.to_dict(),
                                "owner_player": (self.mission.spec.owner_player),
                                "block_id": (f"mining-{item}-{endpoint_index:02d}"),
                                "source_mode": "local_output_buffer",
                                "source_entity": "electric-mining-drill",
                                "source_position": source["drill_position"].to_dict(),
                                "source_direction": source["direction"],
                            },
                            depends_on=(
                                source["chest_action"],
                                source["drill_action"],
                            ),
                            idempotency_key=(
                                f"{self.mission.spec.id}:{self.stage.id}:{register_id}"
                            ),
                        )
                    )
                    endpoint_contracts.append(
                        {
                            "endpoint_id": endpoint_id,
                            "item": item,
                            "rate_per_minute": endpoint_rate,
                            "position": chest_position.to_dict(),
                            "source_mode": "local_output_buffer",
                            "source_entity": "electric-mining-drill",
                            "source_position": source["drill_position"].to_dict(),
                            "source_direction": source["direction"],
                        }
                    )
                if remaining_rate > 1e-6:
                    raise MissionStrategyRequired(
                        f"{item} local buffers are short {remaining_rate:g}/min"
                    )
                continue
            if rate_per_drill > collector_capacity + 1e-6:
                raise MissionStrategyRequired(
                    f"{item} drill output {rate_per_drill:g}/min exceeds "
                    f"{collector_inserter} collector capacity "
                    f"{collector_capacity:g}/min"
                )
            sources_per_collector = max(
                1,
                math.floor(TRANSPORT_BELT_SINGLE_LANE_RATE / rate_per_drill + 1e-9),
            )
            unassigned_sources = list(
                enumerate(
                    sorted(
                        source_buffers[item],
                        key=lambda value: (
                            value["position"].y,
                            value["position"].x,
                        ),
                    ),
                    start=1,
                )
            )
            grouped_sources: list[tuple[tuple[int, dict[str, Any]], ...]] = []
            resource = self.catalog.resources.get(item)
            fluid_collector = bool(resource is not None and resource.required_fluid)
            endpoint_capacity = (
                collector_capacity if fluid_collector else min(collector_capacity, 60.0)
            )
            while unassigned_sources:
                seed = unassigned_sources[0][1]["egress_belt_position"]
                group = tuple(
                    sorted(
                        unassigned_sources,
                        key=lambda value: (
                            _distance_squared(
                                value[1]["egress_belt_position"],
                                seed,
                            ),
                            value[1]["position"].y,
                            value[1]["position"].x,
                            value[0],
                        ),
                    )[:sources_per_collector]
                )
                selected_indexes = {source_index for source_index, _ in group}
                unassigned_sources = [
                    value
                    for value in unassigned_sources
                    if value[0] not in selected_indexes
                ]
                grouped_sources.append(group)
            source_groups = tuple(grouped_sources)
            remaining_rate = build_rates[item]
            endpoint_sequence = 0
            for group_index, sources in enumerate(
                source_groups,
                start=1,
            ):
                output_bank_count = math.ceil(
                    min(
                        remaining_rate,
                        len(sources) * rate_per_drill,
                    )
                    / endpoint_capacity
                )
                source_belts = [value["egress_belt_position"] for _, value in sources]
                source_center_y = sum(position.y for position in source_belts) / len(
                    source_belts
                )
                source_min_y = min(position.y for position in source_belts)
                source_max_y = max(position.y for position in source_belts)
                source_min_x = min(position.x for position in source_belts)
                source_max_x = max(position.x for position in source_belts)
                preferred_north = planning_center.y <= source_center_y
                collector_failures: Counter[str] = Counter()
                collector_layout: (
                    tuple[
                        list[Position],
                        bool,
                        tuple[float, ...],
                        int,
                        int,
                        int,
                        int,
                        dict[int, tuple[BeltRouteStep, ...]],
                    ]
                    | None
                ) = None
                for extra_offset in range(0, 65, 4):
                    distance_from_sources = 4 + extra_offset
                    for toward_north in (
                        preferred_north,
                        not preferred_north,
                    ):
                        line_y = (
                            math.floor(source_min_y - distance_from_sources) + 0.5
                            if toward_north
                            else math.floor(source_max_y + distance_from_sources) + 0.5
                        )
                        chest_delta = -2 if toward_north else 2
                        inserter_delta = -1 if toward_north else 1
                        egress_delta = -1 if toward_north else 1
                        for output_east in (True, False):
                            first_output_x = (
                                source_max_x + 4 if output_east else source_min_x - 4
                            )
                            output_x_values = tuple(
                                first_output_x
                                + (2 * index if output_east else -2 * index)
                                for index in range(output_bank_count)
                            )
                            line_start_x = (
                                math.floor(min(source_min_x, *output_x_values)) + 0.5
                            )
                            line_end_x = (
                                math.floor(max(source_max_x, *output_x_values)) + 0.5
                            )
                            candidate_line = [
                                Position(x + 0.5, line_y)
                                for x in range(
                                    math.floor(line_start_x),
                                    math.floor(line_end_x) + 1,
                                )
                            ]
                            bank_positions = {
                                _position_tile(
                                    Position(
                                        output_x,
                                        line_y + offset,
                                    )
                                )
                                for output_x in output_x_values
                                for offset in (
                                    inserter_delta,
                                    chest_delta,
                                    *(
                                        chest_delta + egress_delta * distance
                                        for distance in range(
                                            1,
                                            MINING_ENDPOINT_EGRESS_RUNWAY + 1,
                                        )
                                    ),
                                )
                            }
                            candidate_tiles = {
                                _position_tile(position) for position in candidate_line
                            }
                            unavailable = blocked | occupied | belt_tiles | egress_tiles
                            line_in_zone = all(
                                in_zone(position) for position in candidate_line
                            )
                            line_clear = candidate_tiles.isdisjoint(unavailable)
                            bank_clear = bank_positions.isdisjoint(unavailable)
                            if not line_in_zone:
                                collector_failures["outside-zone"] += 1
                            elif not line_clear:
                                collector_failures["corridor-occupied"] += 1
                                if candidate_tiles & blocked:
                                    collector_failures["corridor-existing"] += 1
                                    existing_types = {
                                        blocker_type
                                        for tile in candidate_tiles & blocked
                                        for blocker_type in (
                                            blocker_types_by_tile.get(
                                                tile,
                                                {"water"},
                                            )
                                        )
                                    }
                                    for blocker_type in existing_types:
                                        collector_failures[
                                            "existing-" + blocker_type
                                        ] += 1
                                if candidate_tiles & occupied:
                                    collector_failures[
                                        "corridor-planned-footprint"
                                    ] += 1
                                if candidate_tiles & belt_tiles:
                                    collector_failures["corridor-planned-belt"] += 1
                                if candidate_tiles & egress_tiles:
                                    collector_failures["corridor-egress"] += 1
                            elif not bank_clear:
                                collector_failures["output-bank-occupied"] += 1
                            else:
                                candidate_routes = None
                                indexed_sources = tuple(
                                    sorted(
                                        sources,
                                        key=lambda value: value[0],
                                    )
                                )
                                route_orders = (
                                    permutations(indexed_sources)
                                    if len(indexed_sources) <= 4
                                    else (indexed_sources,)
                                )
                                for route_order in route_orders:
                                    routed_tiles = set(belt_tiles) | candidate_tiles
                                    network_targets = {
                                        _position_tile(position): position
                                        for position in candidate_line
                                    }
                                    routes: dict[
                                        int,
                                        tuple[BeltRouteStep, ...],
                                    ] = {}
                                    candidate_tunnels = set(underground_tunnels)
                                    for (
                                        source_index,
                                        source,
                                    ) in route_order:
                                        start = source["egress_belt_position"]
                                        start_tile = _position_tile(start)
                                        route_steps: tuple[
                                            BeltRouteStep,
                                            ...,
                                        ] = ()
                                        for goal in sorted(
                                            network_targets.values(),
                                            key=lambda position: (
                                                _distance_squared(
                                                    start,
                                                    position,
                                                ),
                                                position.y,
                                                position.x,
                                            ),
                                        ):
                                            goal_tile = _position_tile(goal)
                                            route_blocked = (
                                                blocked
                                                | occupied
                                                | routed_tiles
                                                | egress_tiles
                                                | bank_positions
                                            ) - {
                                                start_tile,
                                                goal_tile,
                                                *source.get(
                                                    "route_clearance_tiles",
                                                    (),
                                                ),
                                            }
                                            candidate = _bounded_path(
                                                start,
                                                goal,
                                                route_blocked,
                                                _maximum_route_tiles(
                                                    start,
                                                    goal,
                                                ),
                                            )
                                            if candidate:
                                                route_steps = tuple(
                                                    BeltRouteStep(point)
                                                    for point in candidate
                                                )
                                                break
                                            underground_entity = (
                                                self.catalog.entities.get(
                                                    "underground-belt"
                                                )
                                            )
                                            if (
                                                underground_entity is not None
                                                and underground_entity.available
                                                and "underground-belt"
                                                in capabilities.entities
                                            ):
                                                underground_route = (
                                                    _bounded_path_with_underground(
                                                        start,
                                                        goal,
                                                        route_blocked,
                                                        _maximum_route_tiles(
                                                            start,
                                                            goal,
                                                        ),
                                                        tunnel_occupancy=(
                                                            candidate_tunnels
                                                        ),
                                                    )
                                                )
                                                if underground_route is not None:
                                                    route_steps = (
                                                        underground_route.steps
                                                    )
                                                    break
                                        if not route_steps:
                                            routes = {}
                                            break
                                        routes[source_index] = route_steps
                                        routed_tiles.update(
                                            _position_tile(step.position)
                                            for step in route_steps[:-1]
                                        )
                                        candidate_tunnels.update(
                                            _underground_tunnel_occupancy(route_steps)
                                        )
                                        network_targets.update(
                                            {
                                                _position_tile(step.position): (
                                                    step.position
                                                )
                                                for step in route_steps[:-1]
                                                if step.entity == "transport-belt"
                                            }
                                        )
                                    if len(routes) == len(sources):
                                        candidate_routes = routes
                                        break
                                if candidate_routes is not None:
                                    collector_layout = (
                                        candidate_line,
                                        toward_north,
                                        output_x_values,
                                        chest_delta,
                                        inserter_delta,
                                        egress_delta,
                                        (
                                            Direction.EAST
                                            if output_east
                                            else Direction.WEST
                                        ),
                                        candidate_routes,
                                    )
                                else:
                                    collector_failures["source-route-failed"] += 1
                        if collector_layout is not None:
                            break
                    if collector_layout is not None:
                        break
                if collector_layout is None:
                    failure_summary = ", ".join(
                        f"{name}={count}"
                        for name, count in sorted(collector_failures.items())
                    )
                    raise MissionStrategyRequired(
                        f"no compact collector corridor fits {item} group "
                        f"{group_index}"
                        + (f" ({failure_summary})" if failure_summary else "")
                    )
                (
                    collector_line,
                    toward_north,
                    output_x_values,
                    chest_delta,
                    inserter_delta,
                    egress_delta,
                    collector_direction,
                    source_routes,
                ) = collector_layout

                occupied.update(
                    _position_tile(
                        Position(
                            output_x,
                            collector_line[0].y + offset,
                        )
                    )
                    for output_x in output_x_values
                    for offset in (inserter_delta, chest_delta)
                )
                egress_tiles.update(
                    _position_tile(
                        Position(
                            output_x,
                            collector_line[0].y + chest_delta + egress_delta * distance,
                        )
                    )
                    for output_x in output_x_values
                    for distance in range(
                        1,
                        MINING_ENDPOINT_EGRESS_RUNWAY + 1,
                    )
                )

                collector_actions: dict[tuple[int, int], str] = {}
                collector_block_id = f"mining-{item}-collector-{group_index:02d}"
                for position in collector_line:
                    action_id = add_build(
                        "transport-belt",
                        position,
                        collector_direction,
                        f"collector:{item}",
                        collector_block_id,
                    )
                    tile = _position_tile(position)
                    collector_actions[tile] = action_id
                    belt_tiles.add(tile)
                    belt_items[tile] = item

                source_lookup = dict(sources)
                for source_index, route_steps in source_routes.items():
                    source = source_lookup[source_index]
                    source_block_id = f"mining-{item}-source-{source_index:02d}"
                    if source.get("direct_output"):
                        source_action = source["drill_action"]
                    else:
                        inserter_position = source["egress_inserter_position"]
                        inserter_tile = _position_tile(inserter_position)
                        source_direction = {
                            Direction.NORTH: Direction.SOUTH,
                            Direction.EAST: Direction.WEST,
                            Direction.SOUTH: Direction.NORTH,
                            Direction.WEST: Direction.EAST,
                        }[source["direction"]]
                        source_action = add_build(
                            "inserter",
                            inserter_position,
                            source_direction,
                            f"collect-source:{item}",
                            source_block_id,
                            (
                                source["chest_action"],
                                source["drill_action"],
                            ),
                        )
                        occupied.add(inserter_tile)
                        collection_power_targets.append(inserter_position)

                    route_action_ids = emit_belt_route_steps(
                        route_steps,
                        make_route_step_emitter(
                            collector_actions,
                            item,
                            source_block_id,
                        ),
                        initial_dependency=(
                            "" if source.get("direct_output") else source_action
                        ),
                    )
                    if source.get("direct_output") and route_action_ids:
                        for action_index, planned in enumerate(actions):
                            if planned.id == source_action:
                                actions[action_index] = replace(
                                    planned,
                                    depends_on=(route_action_ids[0],),
                                )
                                break
                    underground_tunnels.update(
                        _underground_tunnel_occupancy(route_steps)
                    )

                available_group_rate = min(
                    remaining_rate,
                    len(sources) * rate_per_drill,
                )
                for _bank_index, output_x in enumerate(
                    output_x_values,
                    start=1,
                ):
                    endpoint_rate = min(
                        remaining_rate,
                        available_group_rate,
                        endpoint_capacity,
                    )
                    if endpoint_rate <= 0:
                        break
                    remaining_rate -= endpoint_rate
                    available_group_rate -= endpoint_rate
                    endpoint_sequence += 1
                    endpoint_index = endpoint_sequence
                    belt_position = Position(
                        output_x,
                        collector_line[0].y,
                    )
                    inserter_position = belt_position.offset(
                        0,
                        inserter_delta,
                    )
                    chest_position = belt_position.offset(
                        0,
                        chest_delta,
                    )
                    egress_inserter_position = chest_position.offset(
                        0,
                        egress_delta,
                    )
                    egress_belt_position = chest_position.offset(
                        0,
                        egress_delta * 2,
                    )
                    block_id = f"mining-{item}-buffer-{endpoint_index:02d}"
                    chest_action = add_build(
                        chest_name,
                        chest_position,
                        Direction.NORTH,
                        f"managed-buffer:{item}",
                        block_id,
                    )
                    occupied.add(_position_tile(chest_position))
                    collector_action = add_build(
                        collector_inserter,
                        inserter_position,
                        (Direction.SOUTH if toward_north else Direction.NORTH),
                        f"managed-collect:{item}",
                        block_id,
                        (
                            chest_action,
                            collector_actions[_position_tile(belt_position)],
                        ),
                    )
                    occupied.add(_position_tile(inserter_position))
                    collection_power_targets.append(inserter_position)
                    egress_tiles.update(
                        _position_tile(
                            chest_position.offset(
                                0,
                                egress_delta * distance,
                            )
                        )
                        for distance in range(
                            1,
                            MINING_ENDPOINT_EGRESS_RUNWAY + 1,
                        )
                    )
                    endpoint_id = (
                        f"fc-mission-input-{self.mission.spec.id}-"
                        f"{self.stage.id}-{item}-{endpoint_index:02d}"
                    )
                    register_id = f"register-{item}-{endpoint_index:02d}"
                    actions.append(
                        PlanAction(
                            register_id,
                            "register_input",
                            f"Register managed {item} mining buffer.",
                            {
                                "endpoint_id": endpoint_id,
                                "entity": chest_name,
                                "item": item,
                                "rate_per_minute": endpoint_rate,
                                "position": chest_position.to_dict(),
                                "owner_player": (self.mission.spec.owner_player),
                                "block_id": block_id,
                                "egress_direction": (
                                    Direction.NORTH if toward_north else Direction.SOUTH
                                ),
                                "egress_inserter_position": (
                                    egress_inserter_position.to_dict()
                                ),
                                "egress_belt_position": (
                                    egress_belt_position.to_dict()
                                ),
                            },
                            depends_on=(collector_action,),
                            idempotency_key=(
                                f"{self.mission.spec.id}:{self.stage.id}:{register_id}"
                            ),
                        )
                    )
                    endpoint_contracts.append(
                        {
                            "endpoint_id": endpoint_id,
                            "item": item,
                            "rate_per_minute": endpoint_rate,
                            "position": chest_position.to_dict(),
                            "egress_direction": (
                                Direction.NORTH if toward_north else Direction.SOUTH
                            ),
                            "egress_inserter_position": (
                                egress_inserter_position.to_dict()
                            ),
                            "egress_belt_position": (egress_belt_position.to_dict()),
                        }
                    )
            if remaining_rate > 1e-6:
                raise MissionStrategyRequired(
                    f"{item} collectors are short {remaining_rate:g}/min after grouping"
                )

        pole_spec = self.catalog.entities.get(pole_name)
        wire_distance = (
            max(4.0, pole_spec.max_wire_distance - 0.5) if pole_spec else 6.0
        )
        anchor_record = min(
            live_pole_records,
            key=lambda value: min(
                _distance_squared(
                    Position.from_dict(value.get("position")),
                    drill,
                )
                for drill in drill_positions
            ),
        )
        power_anchor = Position.from_dict(anchor_record.get("position"))
        anchor_network_id = int(anchor_record.get("electric_network_id", 0) or 0)
        powered_poles = tuple(
            Position.from_dict(value.get("position"))
            for value in live_pole_records
            if (
                producer_network_ids
                or anchor_network_id == 0
                or int(value.get("electric_network_id", 0) or 0) == anchor_network_id
            )
        )
        pole_supply_distance = (
            pole_spec.supply_area_distance
            if pole_spec and pole_spec.supply_area_distance > 0
            else 2.5
        )
        drill_supply_radius = max(
            1.0,
            pole_supply_distance + 1.0,
        )
        collection_supply_radius = max(
            1.0,
            pole_supply_distance,
        )

        def pole_covers_target(
            pole: Position,
            target: Position,
            radius: float,
        ) -> bool:
            return abs(pole.x - target.x) <= radius and abs(pole.y - target.y) <= radius

        pole_targets: list[Position] = []
        power_targets = (
            *((position, drill_supply_radius) for position in drill_positions),
            *(
                (position, collection_supply_radius)
                for position in collection_power_targets
            ),
        )
        for target_position, target_radius in power_targets:
            if any(
                pole_covers_target(
                    pole,
                    target_position,
                    target_radius,
                )
                for pole in (*powered_poles, *pole_targets)
            ):
                continue
            maximum_offset = math.floor(target_radius)
            pole_candidate_offsets = sorted(
                (
                    (offset_x, offset_y)
                    for offset_x in range(
                        -maximum_offset,
                        maximum_offset + 1,
                    )
                    for offset_y in range(
                        -maximum_offset,
                        maximum_offset + 1,
                    )
                    if max(abs(offset_x), abs(offset_y)) >= 2
                ),
                key=lambda offset: (
                    offset[0] * offset[0] + offset[1] * offset[1],
                    abs(offset[0]) + abs(offset[1]),
                    offset[1],
                    offset[0],
                ),
            )
            pole_target = None
            for offset_x, offset_y in pole_candidate_offsets:
                candidate = target_position.offset(
                    offset_x,
                    offset_y,
                )
                tile = _position_tile(candidate)
                if (
                    tile not in occupied
                    and tile not in blocked
                    and tile not in belt_tiles
                    and tile not in egress_tiles
                ):
                    pole_target = candidate
                    break
            if pole_target is None:
                raise MissionStrategyRequired(
                    f"no collision-free pole position covers mining target at "
                    f"{target_position.x:g},{target_position.y:g}"
                )
            pole_targets.append(pole_target)
            occupied.add(_position_tile(pole_target))

        existing_poles = {_position_tile(position) for position in powered_poles}
        other_existing_poles = {
            _position_tile(Position.from_dict(value.get("position")))
            for value in pole_records
            if _position_tile(Position.from_dict(value.get("position")))
            not in existing_poles
        }
        planned_poles: dict[tuple[int, int], str] = {}
        network_points = list(powered_poles) or [power_anchor]
        network_tiles = {_position_tile(position) for position in network_points}
        pole_bounds = (
            math.ceil(float(zone["left_top_x"])),
            math.ceil(float(zone["left_top_y"])),
            math.floor(float(zone["right_bottom_x"])),
            math.floor(float(zone["right_bottom_y"])),
        )
        for target_index, target in enumerate(
            sorted(
                pole_targets,
                key=lambda value: (value.y, value.x),
            ),
            start=1,
        ):
            power_block_id = f"mining-power-{target_index:03d}"
            connection = min(
                network_points,
                key=lambda value: (
                    _distance_squared(value, target),
                    value.y,
                    value.x,
                ),
            )
            previous_action = planned_poles.get(
                _position_tile(connection),
                "",
            )
            start_tile = _position_tile(connection)
            target_tile = _position_tile(target)
            pole_blocked = (
                blocked
                | _site_water_tiles(context)
                | occupied
                | belt_tiles
                | egress_tiles
                | other_existing_poles
            )
            pole_blocked.difference_update(existing_poles)
            pole_blocked.difference_update(planned_poles)
            pole_blocked.discard(start_tile)
            pole_blocked.discard(target_tile)
            path = _bounded_wire_path(
                connection,
                target,
                pole_blocked,
                wire_distance,
                pole_bounds,
            )
            if not path:
                raise MissionStrategyRequired(
                    f"no connected pole route reaches mining target at "
                    f"{target.x:g},{target.y:g}"
                )
            for point in path[1:]:
                snapped = Position(
                    math.floor(point.x) + 0.5,
                    math.floor(point.y) + 0.5,
                )
                tile = _position_tile(snapped)
                if tile in existing_poles:
                    previous_action = ""
                    if tile not in network_tiles:
                        network_points.append(snapped)
                        network_tiles.add(tile)
                    continue
                action_id = planned_poles.get(tile)
                if action_id is None:
                    dependencies = (previous_action,) if previous_action else ()
                    action_id = add_build(
                        pole_name,
                        snapped,
                        Direction.NORTH,
                        "mining-power",
                        power_block_id,
                        dependencies,
                    )
                    planned_poles[tile] = action_id
                    occupied.add(tile)
                previous_action = action_id
                if tile not in network_tiles:
                    network_points.append(snapped)
                    network_tiles.add(tile)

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
        aggregate_rates = self._output_rates()
        measured_build_rates = self._build_rates()
        mining_targets = tuple(
            VerificationTarget(
                item,
                rate,
                rate * 0.9,
                "final",
            )
            for item, rate in sorted(measured_build_rates.items())
            if rate > 1e-6
        )
        if not mining_targets:
            raise MissionStrategyRequired(
                "registered mining endpoints already satisfy this stage"
            )
        verification = VerificationSpec(
            mining_targets[0].item,
            mining_targets[0].target_rate_per_minute,
            mining_targets[0].minimum_rate_per_minute,
            targets=mining_targets,
            domain="mining-outputs",
            contracts={
                "endpoints": endpoint_contracts,
                "aggregate_rates": aggregate_rates,
                "fluid_inputs": [
                    endpoint.to_dict() for endpoint in used_fluid_endpoints
                ],
                "fluid_routes": fluid_route_contracts,
            },
        )
        quote = {
            "materials": dict(required),
            "power_kw": required["electric-mining-drill"] * 90.0,
            "area_tiles": _area_for_previews(previews),
            "fluid_inputs": dict(fluid_requirements),
            "preferred_resource_patch_ids": sorted(
                str(value)
                for value in sketch.strategy_preferences.get(
                    "preferred_resource_patch_ids",
                    (),
                )
                if str(value)
            ),
        }
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Capability-aware electric mining cells with physical output "
                "buffers and registered stage contracts."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every approved mining drill and output chest exists and is powered.",
                "Every output chest is registered at its deterministic ore rate.",
                "Both physical workers commit construction actions.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=power_anchor,
            expected_metrics=self._output_rates(),
            planner_version=self.id,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=6,
            fluid_endpoints=used_fluid_endpoints,
            fluid_allocations=fluid_allocations,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _compile_fluid_network(
        self,
        *,
        source_buffers: dict[str, list[dict[str, Any]]],
        fluid_requirements: dict[str, float],
        used_fluid_endpoints: tuple[FluidEndpoint, ...],
        blocked: set[tuple[int, int]],
        occupied: set[tuple[int, int]],
        egress_tiles: set[tuple[int, int]],
        context: dict[str, Any],
        capabilities: CapabilitySnapshot,
    ) -> tuple[tuple[PlanAction, ...], list[dict[str, Any]]]:
        if not fluid_requirements:
            return (), []
        drill_spec = self.catalog.entities.get("electric-mining-drill")
        if drill_spec is None:
            raise MissionStrategyRequired(
                "fluid-assisted mining has no electric-mining-drill metadata"
            )
        endpoints_by_fluid: dict[str, list[FluidEndpoint]] = {}
        for endpoint in used_fluid_endpoints:
            endpoints_by_fluid.setdefault(endpoint.fluid, []).append(endpoint)
        fluid_requests: list[FluidRouteRequest] = []
        contracts: list[dict[str, Any]] = []
        zone = dict(
            (self.mission.envelope.expansion_zones[0]).get("area")
            or self.mission.envelope.expansion_zones[0]
        )

        def in_zone(position: Position) -> bool:
            return float(zone["left_top_x"]) <= position.x <= float(
                zone["right_bottom_x"]
            ) and float(zone["left_top_y"]) <= position.y <= float(
                zone["right_bottom_y"]
            )

        for item in sorted(source_buffers):
            resource = self.catalog.resources.get(item)
            if resource is None or not resource.required_fluid:
                continue
            sources = endpoints_by_fluid.get(resource.required_fluid, [])
            if not sources:
                raise MissionStrategyRequired(
                    f"no allocated fluid endpoint supplies {resource.required_fluid}"
                )
            records = sorted(
                source_buffers[item],
                key=lambda value: (
                    value["drill_position"].y,
                    value["drill_position"].x,
                ),
            )
            per_drill_rate = (
                self._rate_per_drill(item)
                * resource.fluid_amount
                / self._resource_output_per_mining_action(item)
            )
            for index, record in enumerate(records, start=1):
                endpoint = sources[(index - 1) % len(sources)]
                drill_position = record["drill_position"]
                drill_direction = int(record["direction"])
                reserved_port = record.get("fluid_port")
                ports = (
                    [(reserved_port[0], reserved_port[1])]
                    if reserved_port is not None
                    else fluid_connection_points(
                        drill_spec,
                        drill_position,
                        direction=drill_direction,
                    )
                )
                legal_ports = [
                    value
                    for value in ports
                    if (
                        _position_tile(value[0]) not in blocked
                        and (
                            reserved_port is not None
                            or _position_tile(value[0]) not in occupied
                        )
                        and _position_tile(value[0]) not in egress_tiles
                        and in_zone(value[0])
                    )
                ]
                if not legal_ports:
                    raise MissionStrategyRequired(
                        f"no clear {resource.required_fluid} port reaches "
                        f"{item} drill at {drill_position.x:g},"
                        f"{drill_position.y:g}"
                    )
                source_position = endpoint.connection_position or endpoint.position
                target_position, _ = min(
                    legal_ports,
                    key=lambda value: (
                        _distance_squared(source_position, value[0]),
                        int(value[1]),
                        value[0].y,
                        value[0].x,
                    ),
                )
                route_id = f"mining-fluid-{item}-{index:03d}"
                fluid_requests.append(
                    FluidRouteRequest(
                        route_id,
                        resource.required_fluid,
                        source_position,
                        target_position,
                        target_dependency=str(record["drill_action"]),
                        block_id=f"mining-{item}-{index:03d}",
                        target_clearance=(
                            reserved_port[2] if reserved_port is not None else ()
                        ),
                    )
                )
                contracts.append(
                    {
                        "id": route_id,
                        "fluid": resource.required_fluid,
                        "source_endpoint_id": endpoint.id,
                        "target_item": item,
                        "target_position": target_position.to_dict(),
                        "rate_per_minute": per_drill_rate,
                    }
                )
        route_terminals = {
            _position_tile(request.source) for request in fluid_requests
        } | {_position_tile(request.target) for request in fluid_requests}
        try:
            pipe_actions, route_action_ids = compile_fluid_pipe_routes(
                fluid_requests,
                blocked_tiles=(
                    blocked | occupied | egress_tiles | _site_water_tiles(context)
                )
                - route_terminals,
                underground_crossing_tiles=(
                    occupied | egress_tiles
                    if "pipe-to-ground" in capabilities.entities
                    else ()
                ),
                owner_player=self.mission.spec.owner_player,
                idempotency_prefix=(f"{self.mission.spec.id}:{self.stage.id}"),
                action_id_prefix="mining-pipe",
                fluid_priority=tuple(sorted(fluid_requirements)),
                compact_straight_runs=True,
                grow_from_existing_network=True,
            )
        except ValueError as exc:
            raise MissionStrategyRequired(
                f"fluid-assisted mining routing failed: {exc}"
            ) from exc
        return pipe_actions, [
            {
                **contract,
                "action_ids": list(route_action_ids.get(str(contract["id"]), ())),
            }
            for contract in contracts
        ]

    def _output_rates(self) -> dict[str, float]:
        return {
            str(item): float(rate)
            for item, rate in (
                self.stage.verification.get("output_rates") or {}
            ).items()
        }

    def _build_rates(self) -> dict[str, float]:
        targets = self._output_rates()
        existing: Counter[str] = Counter()
        for value in self.snapshot.input_endpoints:
            endpoint = (
                value
                if isinstance(value, InputEndpoint)
                else InputEndpoint.from_dict(value)
            )
            if (
                endpoint.item in targets
                and endpoint.force == self.mission.spec.force
                and endpoint.surface == "nauvis"
                and endpoint.owner_player == self.mission.spec.owner_player
                and endpoint.unit_number > 0
            ):
                existing[endpoint.item] += max(
                    0.0,
                    endpoint.rate_per_minute,
                )
        return {item: max(0.0, rate - existing[item]) for item, rate in targets.items()}

    def _rate_per_drill(self, item: str) -> float:
        drill = self.catalog.entities.get("electric-mining-drill")
        mining_speed = (
            drill.mining_speed if drill is not None and drill.mining_speed > 0 else 0.5
        )
        resource = self.catalog.resources.get(item)
        if resource is None:
            return self.rate_per_drill
        output = sum(
            product.amount * product.probability
            for product in resource.products
            if product.type == "item" and product.name == item
        )
        if output <= 0:
            output = 1.0
        return mining_speed / resource.mining_time * output * 60

    def _resource_output_per_mining_action(self, item: str) -> float:
        resource = self.catalog.resources.get(item)
        if resource is None:
            return 1.0
        output = sum(
            product.amount * product.probability
            for product in resource.products
            if product.type == "item" and product.name == item
        )
        return output if output > 0 else 1.0

    def _fluid_requirements(
        self,
        build_rates: dict[str, float],
    ) -> dict[str, float]:
        requirements: Counter[str] = Counter()
        for item, rate in sorted(build_rates.items()):
            resource = self.catalog.resources.get(item)
            if (
                resource is None
                or not resource.required_fluid
                or resource.fluid_amount <= 0
                or rate <= 0
            ):
                continue
            requirements[resource.required_fluid] += (
                rate
                * resource.fluid_amount
                / self._resource_output_per_mining_action(item)
            )
        return dict(requirements)

    def _fluid_endpoints(self) -> tuple[FluidEndpoint, ...]:
        endpoints = (
            value
            if isinstance(value, FluidEndpoint)
            else FluidEndpoint.from_dict(value)
            for value in self.snapshot.fluid_endpoints
        )
        return tuple(
            sorted(
                (
                    endpoint
                    for endpoint in endpoints
                    if endpoint.force == self.mission.spec.force
                    and endpoint.surface == "nauvis"
                    and endpoint.owner_player == self.mission.spec.owner_player
                    and endpoint.unit_number > 0
                ),
                key=lambda endpoint: (
                    endpoint.fluid,
                    endpoint.position.y,
                    endpoint.position.x,
                    endpoint.id,
                ),
            )
        )

    @staticmethod
    def _chest_name(
        capabilities: CapabilitySnapshot,
        preferred: str = "",
    ) -> str:
        if preferred:
            return preferred if preferred in capabilities.entities else ""
        return next(
            (
                name
                for name in ("steel-chest", "iron-chest", "wooden-chest")
                if name in capabilities.entities
            ),
            "",
        )

    @staticmethod
    def _pole_name(capabilities: CapabilitySnapshot) -> str:
        return next(
            (
                name
                for name in (
                    "substation",
                    "medium-electric-pole",
                    "small-electric-pole",
                )
                if name in capabilities.entities
            ),
            "",
        )
