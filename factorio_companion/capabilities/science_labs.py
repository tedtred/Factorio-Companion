from __future__ import annotations

import math
from collections import Counter
from typing import Any

from factorio_companion.capabilities.site_support import (
    area_for_previews as _area_for_previews,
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
    select_pole_name,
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
    bounded_wire_path as _bounded_wire_path,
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
from factorio_companion.planning.packages import (
    make_work_packages as _make_work_packages,
)


class ScienceLabCapabilityPlanner:
    id = "nauvis-science-labs-v1"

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
        science_items = self._science_items()
        reasons: list[str] = []
        if domain != "science-labs":
            reasons.append(f"domain {domain or 'unspecified'} is not science labs")
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current lab compiler supports Nauvis only")
        if not science_items:
            reasons.append("the lab stage has no science-pack contract")
        if len(science_items) > 5:
            reasons.append("the current lab cell supports at most five science packs")
        try:
            self._lab_count()
        except MissionStrategyRequired as exc:
            reasons.append(str(exc))
        for entity in ("lab", "transport-belt", "inserter"):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if (
            len(science_items) >= 2
            and "long-handed-inserter" not in capabilities.entities
        ):
            reasons.append("multi-pack lab cells require long-handed-inserters")
        if not select_pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        endpoints = self._endpoints()
        for item in science_items:
            matching = [endpoint for endpoint in endpoints if endpoint.item == item]
            if not matching:
                reasons.append(f"no registered {item} output is available")
            elif sum(endpoint.rate_per_minute for endpoint in matching) <= 0:
                reasons.append(f"registered {item} outputs declare no usable rate")
        if not (self.snapshot.site_context or {}).get("power_poles"):
            reasons.append("the lab stage has no existing power anchor")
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
        del plan
        return {
            "ok": bool(observation.get("labs_powered", False)),
            "science_inputs": dict(observation.get("science_inputs") or {}),
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        science_items = self._science_items()
        endpoints = self._endpoints()
        endpoint_groups = {
            item: tuple(endpoint for endpoint in endpoints if endpoint.item == item)
            for item in science_items
        }
        pole_name = select_pole_name(capabilities)
        if not pole_name:
            raise MissionStrategyRequired("science labs require an electric pole")
        context = self.snapshot.site_context or {}
        power_anchor = min(
            (
                Position.from_dict(value.get("position"))
                for value in context.get("power_poles", [])
            ),
            key=lambda position: (
                min(
                    _distance_squared(position, endpoint.position)
                    for endpoint in endpoints
                ),
                position.y,
                position.x,
            ),
        )
        zone = self.mission.envelope.expansion_zones[0]
        bounds = dict(zone.get("area") or zone)
        left = math.floor(float(bounds["left_top_x"])) + 1
        top = math.floor(float(bounds["left_top_y"])) + 1
        right = math.ceil(float(bounds["right_bottom_x"])) - 1
        bottom = math.ceil(float(bounds["right_bottom_y"])) - 1
        survey_center_value = context.get("center")
        survey_radius = float(context.get("radius", 0) or 0)
        if isinstance(survey_center_value, dict) and survey_radius > 0:
            survey_center = Position.from_dict(survey_center_value)
            left = max(left, math.floor(survey_center.x - survey_radius) + 1)
            top = max(top, math.floor(survey_center.y - survey_radius) + 1)
            right = min(
                right,
                math.ceil(survey_center.x + survey_radius) - 1,
            )
            bottom = min(
                bottom,
                math.ceil(survey_center.y + survey_radius) - 1,
            )
        if right - left < 64 or bottom - top < 32:
            raise MissionStrategyRequired(
                "the surveyed site is too small for the research lab bank"
            )
        blocked_world = _site_blocked_tiles(context)
        blocked_world.update(_site_water_tiles(context))
        blocked_world.update(
            _position_tile(Position.from_dict(value.get("position")))
            for values in context.get(
                "resource_samples_by_name",
                {},
            ).values()
            for value in values
        )
        existing_pole_positions = [
            Position.from_dict(value.get("position"))
            for value in context.get("power_poles", [])
        ]
        existing_pole_tiles = {
            _position_tile(position) for position in existing_pole_positions
        }
        blocked_world.update(existing_pole_tiles)
        blocked_world.update((x, top - 1) for x in range(left - 1, right + 2))
        blocked_world.update((x, bottom + 1) for x in range(left - 1, right + 2))
        blocked_world.update((left - 1, y) for y in range(top - 1, bottom + 2))
        blocked_world.update((right + 1, y) for y in range(top - 1, bottom + 2))

        lab_count = self._lab_count()
        spacing = 4
        row_width = (lab_count - 1) * spacing
        preferred_x = max(endpoint.position.x for endpoint in endpoints) + 40
        preferred_y = sum(endpoint.position.y for endpoint in endpoints) / len(
            endpoints
        )
        center_x = (left + right) / 2
        center_y = (top + bottom) / 2

        def clamp_x(value: float) -> float:
            return min(right - row_width - 10, max(left + 12, value))

        def clamp_y(value: float) -> float:
            return min(bottom - 8, max(top + 8, value))

        candidate_y_values = tuple(
            dict.fromkeys(
                clamp_y(value)
                for value in (
                    preferred_y,
                    preferred_y - 72,
                    preferred_y + 72,
                    center_y,
                    center_y - 72,
                    center_y + 72,
                    top + 48,
                    bottom - 48,
                )
            )
        )
        candidate_x_values = tuple(
            dict.fromkeys(
                clamp_x(value)
                for value in (
                    preferred_x,
                    min(endpoint.position.x for endpoint in endpoints) - row_width - 40,
                    center_x - row_width / 2,
                    left + 32,
                    right - row_width - 32,
                )
            )
        )
        anchor = None
        for candidate_y in candidate_y_values:
            for candidate_x in candidate_x_values:
                normalized = Position(
                    math.floor(candidate_x) + 0.5,
                    math.floor(candidate_y) + 0.5,
                )
                footprint = {
                    (x, y)
                    for x in range(
                        math.floor(normalized.x) - 10,
                        math.floor(normalized.x) + row_width + 7,
                    )
                    for y in range(
                        math.floor(normalized.y) - 7,
                        math.floor(normalized.y) + 8,
                    )
                }
                if not footprint & blocked_world:
                    anchor = normalized
                    break
            if anchor is not None:
                break
        if anchor is None:
            raise MissionStrategyRequired(
                "no clear bounded site is available for the research lab bank"
            )

        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        underground_types: dict[tuple[int, int], str] = {}
        underground_tunnels = {
            (tile[0], tile[1], axis)
            for value in context.get("blockers", [])
            if str(value.get("name", "")) == "underground-belt"
            for tile in (_position_tile(Position.from_dict(value.get("position"))),)
            for axis in (0, 1)
        }

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            depends_on: tuple[str, ...] = (),
            belt_to_ground_type: str = "",
            filter_item: str = "",
            material_item: str = "",
        ) -> str:
            tile = _position_tile(position)
            existing = entity_at.get(tile)
            if existing is not None:
                if existing[0] != entity:
                    raise MissionStrategyRequired(
                        f"lab layout collision at {tile[0]},{tile[1]}"
                    )
                if (
                    entity == "underground-belt"
                    and underground_types.get(tile, belt_to_ground_type)
                    != belt_to_ground_type
                ):
                    raise MissionStrategyRequired(
                        f"lab underground endpoint collision at {tile[0]},{tile[1]}"
                    )
                return existing[1]
            if (
                tile in blocked_world
                or tile in occupied
                or tile[0] < left
                or tile[0] > right
                or tile[1] < top
                or tile[1] > bottom
            ):
                raise MissionStrategyRequired(
                    f"lab infrastructure is blocked at {tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            entity_spec = self.catalog.entities.get(entity)
            item = entity_spec.item if entity_spec is not None else entity
            payload = {
                "entity": entity,
                "item": item,
                "position": position.to_dict(),
                "direction": direction,
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
                "role": role,
            }
            if belt_to_ground_type:
                payload["belt_to_ground_type"] = belt_to_ground_type
            if filter_item:
                payload["filter_item"] = filter_item
            if material_item:
                payload["material_item"] = material_item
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
            required[item] += 1
            entity_at[tile] = (entity, action_id)
            if entity in {"transport-belt", "underground-belt"}:
                belt_tiles.add(tile)
                if belt_to_ground_type:
                    underground_types[tile] = belt_to_ground_type
            else:
                occupied.add(tile)
            return action_id

        centers = [anchor.offset(index * spacing, 0) for index in range(lab_count)]
        lab_actions: list[str] = []
        for index, center in enumerate(centers, start=1):
            lab_action = add_build(
                "lab",
                center,
                Direction.NORTH,
                "research-lab",
                f"science-lab-{index:02d}",
            )
            lab_actions.append(lab_action)
            tile_x, tile_y = _position_tile(center)
            occupied.update(
                (x, y)
                for x in range(tile_x - 1, tile_x + 2)
                for y in range(tile_y - 1, tile_y + 2)
            )

        port_networks: dict[str, list[Position]] = {}
        horizontal_ports = (
            (-3, -2, -1, "inserter", Direction.NORTH),
            (-4, -2, 1, "long-handed-inserter", Direction.NORTH),
            (3, 2, -1, "inserter", Direction.SOUTH),
            (4, 2, 1, "long-handed-inserter", Direction.SOUTH),
        )
        for item, port in zip(science_items[:4], horizontal_ports, strict=False):
            belt_y_offset, inserter_y_offset, inserter_x_offset, inserter, direction = (
                port
            )
            belt_y = math.floor(anchor.y) + belt_y_offset + 0.5
            positions = [
                Position(x + 0.5, belt_y)
                for x in range(
                    math.floor(centers[0].x) - 9,
                    math.floor(centers[-1].x) + 4,
                )
            ]
            source_center_x = sum(
                endpoint.position.x for endpoint in endpoint_groups[item]
            ) / len(endpoint_groups[item])
            belt_direction = (
                Direction.WEST
                if source_center_x >= (positions[0].x + positions[-1].x) / 2
                else Direction.EAST
            )
            belt_actions: dict[tuple[int, int], str] = {}
            for position in positions:
                belt_actions[_position_tile(position)] = add_build(
                    "transport-belt",
                    position,
                    belt_direction,
                    f"science-belt:{item}",
                    f"science-port-{item}",
                    material_item=item,
                )
            for lab_index, center in enumerate(centers):
                inserter_position = Position(
                    math.floor(center.x) + inserter_x_offset + 0.5,
                    math.floor(center.y) + inserter_y_offset + 0.5,
                )
                pickup_belt = Position(
                    inserter_position.x,
                    belt_y,
                )
                add_build(
                    inserter,
                    inserter_position,
                    direction,
                    f"feed-lab:{item}",
                    f"science-lab-{lab_index + 1:02d}",
                    depends_on=(
                        lab_actions[lab_index],
                        belt_actions[_position_tile(pickup_belt)],
                    ),
                )
            port_networks[item] = [
                positions[-1] if belt_direction == Direction.WEST else positions[0]
            ]

        if len(science_items) == 5:
            item = science_items[4]
            belt_x = math.floor(anchor.x) - 3 + 0.5
            positions = [
                Position(belt_x, y + 0.5)
                for y in range(
                    math.floor(anchor.y) - 10,
                    math.floor(anchor.y) + 1,
                )
            ]
            source_center_y = sum(
                endpoint.position.y for endpoint in endpoint_groups[item]
            ) / len(endpoint_groups[item])
            belt_direction = (
                Direction.NORTH
                if source_center_y >= (positions[0].y + positions[-1].y) / 2
                else Direction.SOUTH
            )
            belt_actions = {}
            for position in positions:
                belt_actions[_position_tile(position)] = add_build(
                    "transport-belt",
                    position,
                    belt_direction,
                    f"science-belt:{item}",
                    f"science-port-{item}",
                    material_item=item,
                )
            hub_inserter = anchor.offset(-2, 0)
            add_build(
                "inserter",
                hub_inserter,
                Direction.WEST,
                f"feed-lab:{item}",
                "science-lab-01",
                depends_on=(
                    lab_actions[0],
                    belt_actions[_position_tile(anchor.offset(-3, 0))],
                ),
            )
            for index in range(lab_count - 1):
                add_build(
                    "inserter",
                    centers[index].offset(2, 0),
                    Direction.WEST,
                    "lab-chain-transfer",
                    f"science-lab-chain-{index + 1:02d}",
                    depends_on=(lab_actions[index], lab_actions[index + 1]),
                )
            port_networks[item] = [
                positions[-1] if belt_direction == Direction.NORTH else positions[0]
            ]

        pole_spec = self.catalog.entities.get(pole_name)
        wire_distance = max(
            4.0,
            (pole_spec.max_wire_distance if pole_spec else 7.5) - 2.0,
        )
        supply_range = max(
            2.0,
            pole_spec.supply_area_distance if pole_spec else 2.5,
        )
        local_poles = [
            center.offset(0, y_offset) for center in centers for y_offset in (-2, 2)
        ]
        reserved_local_poles = {_position_tile(position) for position in local_poles}
        pole_positions = list(existing_pole_positions)
        previous_pole_action = ""

        def add_pole(position: Position, role: str) -> str:
            nonlocal previous_pole_action
            if _position_tile(position) in existing_pole_tiles:
                return previous_pole_action
            action = add_build(
                pole_name,
                position,
                Direction.NORTH,
                role,
                "science-lab-power",
                depends_on=((previous_pole_action,) if previous_pole_action else ()),
            )
            previous_pole_action = action
            if _position_tile(position) not in {
                _position_tile(value) for value in pole_positions
            }:
                pole_positions.append(position)
            return action

        def connect_pole_chain(start: Position, goal: Position) -> None:
            start_tile = _position_tile(start)
            goal_tile = _position_tile(goal)
            pole_blocked = (
                blocked_world
                | occupied
                | belt_tiles
                | (reserved_local_poles - {goal_tile})
            )
            pole_blocked.difference_update(existing_pole_tiles)
            pole_blocked.discard(start_tile)
            pole_blocked.discard(goal_tile)
            path = _bounded_wire_path(
                start,
                goal,
                pole_blocked,
                wire_distance,
                (left, top, right, bottom),
            )
            if not path:
                raise MissionStrategyRequired(
                    "could not connect the lab bank to the live power network"
                )
            for point in path[1:]:
                selected = Position(
                    math.floor(point.x) + 0.5,
                    math.floor(point.y) + 0.5,
                )
                add_pole(selected, "science-lab-power-chain")

        connect_pole_chain(power_anchor, local_poles[0])
        for position in local_poles:
            add_pole(position, "science-lab-local-power")

        used_inputs: list[InputEndpoint] = []
        source_inserters: list[tuple[Position, str]] = []

        def route_inputs(item: str, item_endpoints: tuple[InputEndpoint, ...]) -> None:
            network_targets = list(port_networks[item])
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
            for endpoint in item_endpoints:
                selected_route = None
                source_specs = [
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
                ]
                if (
                    endpoint.egress_inserter_position is not None
                    and endpoint.egress_belt_position is not None
                ):
                    outward_direction = (
                        endpoint.egress_direction
                        if endpoint.egress_direction is not None
                        else endpoint.direction
                    )
                    source_specs.insert(
                        0,
                        (
                            endpoint.egress_inserter_position,
                            endpoint.egress_belt_position,
                            {
                                Direction.NORTH: Direction.SOUTH,
                                Direction.EAST: Direction.WEST,
                                Direction.SOUTH: Direction.NORTH,
                                Direction.WEST: Direction.EAST,
                            }.get(outward_direction, Direction.WEST),
                        ),
                    )
                for inserter_position, start, direction in tuple(
                    dict.fromkeys(source_specs)
                ):
                    if (
                        _position_tile(inserter_position)
                        in blocked_world | occupied | belt_tiles
                        or _position_tile(start)
                        in blocked_world | occupied | belt_tiles
                    ):
                        continue
                    for merge_target in sorted(
                        network_targets,
                        key=lambda value: (
                            _distance_squared(start, value),
                            value.y,
                            value.x,
                        ),
                    ):
                        route_blocked = (
                            blocked_world
                            | occupied
                            | belt_tiles
                            | (
                                all_endpoint_escapes
                                - endpoint_escape_tiles[endpoint.id]
                            )
                            | {_position_tile(inserter_position)}
                        ) - {_position_tile(merge_target)}
                        route_limit = _maximum_route_tiles(
                            start,
                            merge_target,
                        )
                        path = _bounded_path(
                            start,
                            merge_target,
                            route_blocked,
                            route_limit,
                        )
                        route_steps = (
                            tuple(BeltRouteStep(position) for position in path)
                            if path
                            else ()
                        )
                        if (
                            not route_steps
                            and "underground-belt" in capabilities.entities
                            and self.catalog.entities.get("underground-belt")
                            is not None
                        ):
                            underground_route = _bounded_path_with_underground(
                                start,
                                merge_target,
                                route_blocked,
                                route_limit,
                                tunnel_occupancy=underground_tunnels,
                            )
                            route_steps = (
                                underground_route.steps
                                if underground_route is not None
                                else ()
                            )
                        if route_steps and len(route_steps) <= route_limit:
                            selected_route = (
                                inserter_position,
                                direction,
                                route_steps,
                            )
                            break
                    if selected_route is not None:
                        break
                if selected_route is None:
                    raise MissionStrategyRequired(
                        f"no crossing-free lab route connects endpoint {endpoint.id}"
                    )
                inserter_position, direction, route_steps = selected_route
                underground_tunnels.update(_underground_tunnel_occupancy(route_steps))
                source_action = add_build(
                    "inserter",
                    inserter_position,
                    direction,
                    f"science-source:{item}",
                    f"science-source-{endpoint.id}",
                    filter_item=item,
                )
                source_inserters.append((inserter_position, endpoint.id))
                previous = source_action
                added_points: list[Position] = []
                for index, route_step in enumerate(route_steps[:-1]):
                    following = route_steps[index + 1]
                    point = route_step.position
                    normalized = Position(
                        math.floor(point.x) + 0.5,
                        math.floor(point.y) + 0.5,
                    )
                    previous = add_build(
                        route_step.entity,
                        normalized,
                        (
                            route_step.direction
                            if route_step.direction is not None
                            else _direction_between(
                                _position_tile(point),
                                _position_tile(following.position),
                            )
                        ),
                        f"science-route:{item}",
                        f"science-route-{endpoint.id}",
                        depends_on=(previous,),
                        belt_to_ground_type=(route_step.belt_to_ground_type),
                        material_item=item,
                    )
                    if route_step.entity == "transport-belt":
                        added_points.append(normalized)
                network_targets.extend(added_points)
                used_inputs.append(endpoint)

        for item in science_items:
            route_inputs(item, endpoint_groups[item])

        def is_powered(position: Position) -> bool:
            return any(
                abs(position.x - pole.x) <= supply_range
                and abs(position.y - pole.y) <= supply_range
                for pole in pole_positions
            )

        for inserter_position, endpoint_id in source_inserters:
            if is_powered(inserter_position):
                continue
            pole_candidate = None
            radius = max(1, math.floor(supply_range))
            for offset_x, offset_y in sorted(
                (
                    (offset_x, offset_y)
                    for offset_x in range(-radius, radius + 1)
                    for offset_y in range(-radius, radius + 1)
                ),
                key=lambda value: (
                    min(
                        _distance_squared(
                            pole,
                            inserter_position.offset(
                                value[0],
                                value[1],
                            ),
                        )
                        for pole in pole_positions
                    ),
                    value[0] * value[0] + value[1] * value[1],
                    value[1],
                    value[0],
                ),
            ):
                candidate = inserter_position.offset(offset_x, offset_y)
                tile = _position_tile(candidate)
                if (
                    tile not in blocked_world
                    and tile not in occupied
                    and tile not in belt_tiles
                ):
                    pole_candidate = candidate
                    break
            if pole_candidate is None:
                raise MissionStrategyRequired(
                    f"no power-pole position is open near endpoint {endpoint_id}"
                )
            nearest = min(
                pole_positions,
                key=lambda value: (
                    _distance_squared(value, pole_candidate),
                    value.y,
                    value.x,
                ),
            )
            connect_pole_chain(nearest, pole_candidate)

        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        contracts = [
            {
                "endpoint_id": endpoint.id,
                "item": endpoint.item,
                "rate_per_minute": endpoint.rate_per_minute,
                "position": endpoint.position.to_dict(),
            }
            for endpoint in used_inputs
        ]
        verification = VerificationSpec(
            "",
            0,
            0,
            warmup_ticks=0,
            window_ticks=0,
            deadline_ticks=21600,
            domain="science-labs",
            contracts={
                "endpoints": contracts,
                "labs": [position.to_dict() for position in centers],
                "science_items": list(science_items),
            },
        )
        quote = {
            "materials": dict(required),
            "power_kw": lab_count * 60.0 + required["inserter"] * 13.0,
            "area_tiles": _area_for_previews(previews),
        }
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "A powered lab bank with dedicated science belts and a bounded "
                "registered-output fan-in."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every registered science output remains the approved input source.",
                "All labs and science inserters are connected to live power.",
                "Dedicated belts deliver every currently required science pack.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            planner_version=self.id,
            input_endpoints=tuple(used_inputs),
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

    def _science_items(self) -> tuple[str, ...]:
        return tuple(
            str(value)
            for value in self.stage.verification.get("science_items", ())
            if str(value)
        )

    def _lab_count(self) -> int:
        try:
            value = int(self.stage.verification.get("lab_count", 8))
        except (TypeError, ValueError) as exc:
            raise MissionStrategyRequired(
                "the lab count must be an integer between one and eight"
            ) from exc
        if value < 1 or value > 8:
            raise MissionStrategyRequired(
                "the current lab cell supports between one and eight labs"
            )
        return value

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
                key=lambda endpoint: (
                    endpoint.item,
                    endpoint.position.y,
                    endpoint.position.x,
                    endpoint.id,
                ),
            )
        )
