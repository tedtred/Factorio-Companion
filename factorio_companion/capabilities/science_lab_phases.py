from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from factorio_companion.capabilities.site_support import (
    area_for_previews,
    distance_squared,
    position_tile,
    select_pole_name,
    site_blocked_tiles,
    site_water_tiles,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.enums import RiskLevel
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.planning import (
    PlanAction,
    PlanRevision,
    VerificationSpec,
)
from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.contracts.models.topology import PlanSketch
from factorio_companion.contracts.models.world import (
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
)
from factorio_companion.geometry.routing import (
    BeltRouteStep,
    bounded_path,
    bounded_path_with_underground,
    bounded_wire_path,
    direction_between,
    maximum_route_tiles,
    underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.packages import make_work_packages


@dataclass
class ScienceLabBuildWorkspace:
    catalog: PrototypeCatalog
    owner_player: int
    mission_id: str
    stage_id: str
    blocked_world: set[tuple[int, int]]
    bounds: tuple[int, int, int, int]
    actions: list[PlanAction] = field(default_factory=list)
    previews: list[dict[str, Any]] = field(default_factory=list)
    required: Counter[str] = field(default_factory=Counter)
    occupied: set[tuple[int, int]] = field(default_factory=set)
    belt_tiles: set[tuple[int, int]] = field(default_factory=set)
    entity_at: dict[tuple[int, int], tuple[str, str]] = field(default_factory=dict)
    underground_types: dict[tuple[int, int], str] = field(default_factory=dict)

    def add_build(
        self,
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
        tile = position_tile(position)
        existing = self.entity_at.get(tile)
        if existing is not None:
            if existing[0] != entity:
                raise MissionStrategyRequired(
                    f"lab layout collision at {tile[0]},{tile[1]}"
                )
            if (
                entity == "underground-belt"
                and self.underground_types.get(tile, belt_to_ground_type)
                != belt_to_ground_type
            ):
                raise MissionStrategyRequired(
                    f"lab underground endpoint collision at {tile[0]},{tile[1]}"
                )
            return existing[1]
        left, top, right, bottom = self.bounds
        if (
            tile in self.blocked_world
            or tile in self.occupied
            or tile[0] < left
            or tile[0] > right
            or tile[1] < top
            or tile[1] > bottom
        ):
            raise MissionStrategyRequired(
                f"lab infrastructure is blocked at {tile[0]},{tile[1]}"
            )
        action_id = f"build-{len(self.actions):04d}-{entity}"
        entity_spec = self.catalog.entities.get(entity)
        item = entity_spec.item if entity_spec is not None else entity
        payload = {
            "entity": entity,
            "item": item,
            "position": position.to_dict(),
            "direction": direction,
            "owner_player": self.owner_player,
            "block_id": block_id,
            "role": role,
        }
        if belt_to_ground_type:
            payload["belt_to_ground_type"] = belt_to_ground_type
        if filter_item:
            payload["filter_item"] = filter_item
        if material_item:
            payload["material_item"] = material_item
        self.actions.append(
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
                idempotency_key=f"{self.mission_id}:{self.stage_id}:{action_id}",
            )
        )
        self.previews.append(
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
        self.required[item] += 1
        self.entity_at[tile] = (entity, action_id)
        if entity in {"transport-belt", "underground-belt"}:
            self.belt_tiles.add(tile)
            if belt_to_ground_type:
                self.underground_types[tile] = belt_to_ground_type
        else:
            self.occupied.add(tile)
        return action_id


@dataclass(frozen=True)
class ScienceLabSite:
    science_items: tuple[str, ...]
    endpoints: tuple[InputEndpoint, ...]
    endpoint_groups: dict[str, tuple[InputEndpoint, ...]]
    pole_name: str
    context: dict[str, Any]
    power_anchor: Position
    zone: dict[str, Any]
    bounds: tuple[int, int, int, int]
    blocked_world: set[tuple[int, int]]
    existing_pole_positions: tuple[Position, ...]
    existing_pole_tiles: set[tuple[int, int]]
    lab_count: int
    spacing: int
    anchor: Position


@dataclass(frozen=True)
class ScienceLabCore:
    centers: tuple[Position, ...]
    port_networks: dict[str, tuple[Position, ...]]
    local_poles: tuple[Position, ...]


@dataclass
class ScienceLabPowerNetwork:
    workspace: ScienceLabBuildWorkspace
    site: ScienceLabSite
    pole_name: str
    wire_distance: float
    supply_range: float
    reserved_local_poles: set[tuple[int, int]]
    pole_positions: list[Position]
    previous_pole_action: str = ""

    def add_pole(self, position: Position, role: str) -> str:
        if position_tile(position) in self.site.existing_pole_tiles:
            return self.previous_pole_action
        action = self.workspace.add_build(
            self.pole_name,
            position,
            Direction.NORTH,
            role,
            "science-lab-power",
            depends_on=(
                (self.previous_pole_action,) if self.previous_pole_action else ()
            ),
        )
        self.previous_pole_action = action
        if position_tile(position) not in {
            position_tile(value) for value in self.pole_positions
        }:
            self.pole_positions.append(position)
        return action

    def connect(self, start: Position, goal: Position) -> None:
        start_tile = position_tile(start)
        goal_tile = position_tile(goal)
        pole_blocked = (
            self.workspace.blocked_world
            | self.workspace.occupied
            | self.workspace.belt_tiles
            | (self.reserved_local_poles - {goal_tile})
        )
        pole_blocked.difference_update(self.site.existing_pole_tiles)
        pole_blocked.discard(start_tile)
        pole_blocked.discard(goal_tile)
        path = bounded_wire_path(
            start,
            goal,
            pole_blocked,
            self.wire_distance,
            self.site.bounds,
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
            self.add_pole(selected, "science-lab-power-chain")

    def ensure_source_power(
        self,
        source_inserters: list[tuple[Position, str]],
    ) -> None:
        for inserter_position, endpoint_id in source_inserters:
            if self._is_powered(inserter_position):
                continue
            pole_candidate = self._nearest_open_pole_position(inserter_position)
            if pole_candidate is None:
                raise MissionStrategyRequired(
                    f"no power-pole position is open near endpoint {endpoint_id}"
                )
            nearest = min(
                self.pole_positions,
                key=lambda value: (
                    distance_squared(value, pole_candidate),
                    value.y,
                    value.x,
                ),
            )
            self.connect(nearest, pole_candidate)

    def _is_powered(self, position: Position) -> bool:
        return any(
            abs(position.x - pole.x) <= self.supply_range
            and abs(position.y - pole.y) <= self.supply_range
            for pole in self.pole_positions
        )

    def _nearest_open_pole_position(
        self,
        inserter_position: Position,
    ) -> Position | None:
        radius = max(1, math.floor(self.supply_range))
        offsets = sorted(
            (
                (offset_x, offset_y)
                for offset_x in range(-radius, radius + 1)
                for offset_y in range(-radius, radius + 1)
            ),
            key=lambda value: (
                min(
                    distance_squared(
                        pole,
                        inserter_position.offset(value[0], value[1]),
                    )
                    for pole in self.pole_positions
                ),
                value[0] * value[0] + value[1] * value[1],
                value[1],
                value[0],
            ),
        )
        for offset_x, offset_y in offsets:
            candidate = inserter_position.offset(offset_x, offset_y)
            tile = position_tile(candidate)
            if (
                tile not in self.workspace.blocked_world
                and tile not in self.workspace.occupied
                and tile not in self.workspace.belt_tiles
            ):
                return candidate
        return None


def prepare_science_lab_site(
    science_items: tuple[str, ...],
    endpoints: tuple[InputEndpoint, ...],
    lab_count: int,
    mission: MissionState,
    snapshot: WorldSnapshot,
    capabilities: CapabilitySnapshot,
) -> ScienceLabSite:
    endpoint_groups = {
        item: tuple(endpoint for endpoint in endpoints if endpoint.item == item)
        for item in science_items
    }
    pole_name = select_pole_name(capabilities)
    if not pole_name:
        raise MissionStrategyRequired("science labs require an electric pole")
    context = snapshot.site_context or {}
    power_anchor = min(
        (
            Position.from_dict(value.get("position"))
            for value in context.get("power_poles", [])
        ),
        key=lambda position: (
            min(
                distance_squared(position, endpoint.position) for endpoint in endpoints
            ),
            position.y,
            position.x,
        ),
    )
    zone = mission.envelope.expansion_zones[0]
    bounds_data = dict(zone.get("area") or zone)
    left = math.floor(float(bounds_data["left_top_x"])) + 1
    top = math.floor(float(bounds_data["left_top_y"])) + 1
    right = math.ceil(float(bounds_data["right_bottom_x"])) - 1
    bottom = math.ceil(float(bounds_data["right_bottom_y"])) - 1
    left, top, right, bottom = _survey_bounds(
        context,
        left,
        top,
        right,
        bottom,
    )
    if right - left < 64 or bottom - top < 32:
        raise MissionStrategyRequired(
            "the surveyed site is too small for the research lab bank"
        )
    blocked_world = site_blocked_tiles(context)
    blocked_world.update(site_water_tiles(context))
    blocked_world.update(
        position_tile(Position.from_dict(value.get("position")))
        for values in context.get("resource_samples_by_name", {}).values()
        for value in values
    )
    existing_poles = tuple(
        Position.from_dict(value.get("position"))
        for value in context.get("power_poles", [])
    )
    existing_pole_tiles = {position_tile(value) for value in existing_poles}
    blocked_world.update(existing_pole_tiles)
    blocked_world.update((x, top - 1) for x in range(left - 1, right + 2))
    blocked_world.update((x, bottom + 1) for x in range(left - 1, right + 2))
    blocked_world.update((left - 1, y) for y in range(top - 1, bottom + 2))
    blocked_world.update((right + 1, y) for y in range(top - 1, bottom + 2))
    spacing = 4
    row_width = (lab_count - 1) * spacing
    preferred_x = max(endpoint.position.x for endpoint in endpoints) + 40
    preferred_y = sum(endpoint.position.y for endpoint in endpoints) / len(endpoints)
    anchor = select_science_lab_anchor(
        endpoints,
        blocked_world,
        (left, top, right, bottom),
        row_width,
        preferred_x,
        preferred_y,
    )
    return ScienceLabSite(
        science_items,
        endpoints,
        endpoint_groups,
        pole_name,
        context,
        power_anchor,
        zone,
        (left, top, right, bottom),
        blocked_world,
        existing_poles,
        existing_pole_tiles,
        lab_count,
        spacing,
        anchor,
    )


def _survey_bounds(
    context: dict[str, Any],
    left: int,
    top: int,
    right: int,
    bottom: int,
) -> tuple[int, int, int, int]:
    center_value = context.get("center")
    radius = float(context.get("radius", 0) or 0)
    if not isinstance(center_value, dict) or radius <= 0:
        return left, top, right, bottom
    center = Position.from_dict(center_value)
    return (
        max(left, math.floor(center.x - radius) + 1),
        max(top, math.floor(center.y - radius) + 1),
        min(right, math.ceil(center.x + radius) - 1),
        min(bottom, math.ceil(center.y + radius) - 1),
    )


def select_science_lab_anchor(
    endpoints: tuple[InputEndpoint, ...],
    blocked_world: set[tuple[int, int]],
    bounds: tuple[int, int, int, int],
    row_width: int,
    preferred_x: float,
    preferred_y: float,
) -> Position:
    left, top, right, bottom = bounds
    center_x = (left + right) / 2
    center_y = (top + bottom) / 2
    candidate_y_values = tuple(
        dict.fromkeys(
            min(bottom - 8, max(top + 8, value))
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
            min(right - row_width - 10, max(left + 12, value))
            for value in (
                preferred_x,
                min(endpoint.position.x for endpoint in endpoints) - row_width - 40,
                center_x - row_width / 2,
                left + 32,
                right - row_width - 32,
            )
        )
    )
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
                return normalized
    raise MissionStrategyRequired(
        "no clear bounded site is available for the research lab bank"
    )


def emit_science_lab_core(
    site: ScienceLabSite,
    workspace: ScienceLabBuildWorkspace,
) -> ScienceLabCore:
    centers = tuple(
        site.anchor.offset(index * site.spacing, 0) for index in range(site.lab_count)
    )
    lab_actions: list[str] = []
    for index, center in enumerate(centers, start=1):
        lab_action = workspace.add_build(
            "lab",
            center,
            Direction.NORTH,
            "research-lab",
            f"science-lab-{index:02d}",
        )
        lab_actions.append(lab_action)
        tile_x, tile_y = position_tile(center)
        workspace.occupied.update(
            (x, y)
            for x in range(tile_x - 1, tile_x + 2)
            for y in range(tile_y - 1, tile_y + 2)
        )

    port_networks: dict[str, tuple[Position, ...]] = {}
    horizontal_ports = (
        (-3, -2, -1, "inserter", Direction.NORTH),
        (-4, -2, 1, "long-handed-inserter", Direction.NORTH),
        (3, 2, -1, "inserter", Direction.SOUTH),
        (4, 2, 1, "long-handed-inserter", Direction.SOUTH),
    )
    for item, port in zip(
        site.science_items[:4],
        horizontal_ports,
        strict=False,
    ):
        port_networks[item] = _emit_horizontal_science_port(
            item,
            port,
            site,
            centers,
            lab_actions,
            workspace,
        )
    if len(site.science_items) == 5:
        item = site.science_items[4]
        port_networks[item] = _emit_chain_science_port(
            item,
            site,
            centers,
            lab_actions,
            workspace,
        )
    local_poles = tuple(
        center.offset(0, y_offset) for center in centers for y_offset in (-2, 2)
    )
    return ScienceLabCore(centers, port_networks, local_poles)


def _emit_horizontal_science_port(
    item: str,
    port: tuple[int, int, int, str, int],
    site: ScienceLabSite,
    centers: tuple[Position, ...],
    lab_actions: list[str],
    workspace: ScienceLabBuildWorkspace,
) -> tuple[Position, ...]:
    belt_y_offset, inserter_y_offset, inserter_x_offset, inserter, direction = port
    belt_y = math.floor(site.anchor.y) + belt_y_offset + 0.5
    positions = tuple(
        Position(x + 0.5, belt_y)
        for x in range(
            math.floor(centers[0].x) - 9,
            math.floor(centers[-1].x) + 4,
        )
    )
    source_center_x = sum(
        endpoint.position.x for endpoint in site.endpoint_groups[item]
    ) / len(site.endpoint_groups[item])
    belt_direction = (
        Direction.WEST
        if source_center_x >= (positions[0].x + positions[-1].x) / 2
        else Direction.EAST
    )
    belt_actions: dict[tuple[int, int], str] = {}
    for position in positions:
        belt_actions[position_tile(position)] = workspace.add_build(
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
        pickup_belt = Position(inserter_position.x, belt_y)
        workspace.add_build(
            inserter,
            inserter_position,
            direction,
            f"feed-lab:{item}",
            f"science-lab-{lab_index + 1:02d}",
            depends_on=(
                lab_actions[lab_index],
                belt_actions[position_tile(pickup_belt)],
            ),
        )
    return (positions[-1] if belt_direction == Direction.WEST else positions[0],)


def _emit_chain_science_port(
    item: str,
    site: ScienceLabSite,
    centers: tuple[Position, ...],
    lab_actions: list[str],
    workspace: ScienceLabBuildWorkspace,
) -> tuple[Position, ...]:
    belt_x = math.floor(site.anchor.x) - 3 + 0.5
    positions = tuple(
        Position(belt_x, y + 0.5)
        for y in range(
            math.floor(site.anchor.y) - 10,
            math.floor(site.anchor.y) + 1,
        )
    )
    source_center_y = sum(
        endpoint.position.y for endpoint in site.endpoint_groups[item]
    ) / len(site.endpoint_groups[item])
    belt_direction = (
        Direction.NORTH
        if source_center_y >= (positions[0].y + positions[-1].y) / 2
        else Direction.SOUTH
    )
    belt_actions: dict[tuple[int, int], str] = {}
    for position in positions:
        belt_actions[position_tile(position)] = workspace.add_build(
            "transport-belt",
            position,
            belt_direction,
            f"science-belt:{item}",
            f"science-port-{item}",
            material_item=item,
        )
    workspace.add_build(
        "inserter",
        site.anchor.offset(-2, 0),
        Direction.WEST,
        f"feed-lab:{item}",
        "science-lab-01",
        depends_on=(
            lab_actions[0],
            belt_actions[position_tile(site.anchor.offset(-3, 0))],
        ),
    )
    for index in range(site.lab_count - 1):
        workspace.add_build(
            "inserter",
            centers[index].offset(2, 0),
            Direction.WEST,
            "lab-chain-transfer",
            f"science-lab-chain-{index + 1:02d}",
            depends_on=(lab_actions[index], lab_actions[index + 1]),
        )
    return (positions[-1] if belt_direction == Direction.NORTH else positions[0],)


def establish_science_lab_power(
    site: ScienceLabSite,
    core: ScienceLabCore,
    workspace: ScienceLabBuildWorkspace,
) -> ScienceLabPowerNetwork:
    pole_spec = workspace.catalog.entities.get(site.pole_name)
    network = ScienceLabPowerNetwork(
        workspace=workspace,
        site=site,
        pole_name=site.pole_name,
        wire_distance=max(
            4.0,
            (pole_spec.max_wire_distance if pole_spec else 7.5) - 2.0,
        ),
        supply_range=max(
            2.0,
            pole_spec.supply_area_distance if pole_spec else 2.5,
        ),
        reserved_local_poles={position_tile(value) for value in core.local_poles},
        pole_positions=list(site.existing_pole_positions),
    )
    network.connect(site.power_anchor, core.local_poles[0])
    for position in core.local_poles:
        network.add_pole(position, "science-lab-local-power")
    return network


def route_science_input_endpoints(
    item: str,
    item_endpoints: tuple[InputEndpoint, ...],
    endpoints: tuple[InputEndpoint, ...],
    network_targets: list[Position],
    workspace: ScienceLabBuildWorkspace,
    capabilities: CapabilitySnapshot,
    underground_tunnels: set[tuple[int, int, int]],
    used_inputs: list[InputEndpoint],
    source_inserters: list[tuple[Position, str]],
) -> None:
    endpoint_escape_tiles = science_endpoint_escape_tiles(endpoints)
    all_endpoint_escapes = {
        tile for tiles in endpoint_escape_tiles.values() for tile in tiles
    }
    for endpoint in item_endpoints:
        selected = select_science_endpoint_route(
            endpoint,
            network_targets,
            workspace,
            capabilities,
            underground_tunnels,
            endpoint_escape_tiles,
            all_endpoint_escapes,
        )
        if selected is None:
            raise MissionStrategyRequired(
                f"no crossing-free lab route connects endpoint {endpoint.id}"
            )
        inserter_position, direction, route_steps = selected
        underground_tunnels.update(underground_tunnel_occupancy(route_steps))
        source_action = workspace.add_build(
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
            previous = workspace.add_build(
                route_step.entity,
                normalized,
                route_step.direction
                if route_step.direction is not None
                else direction_between(
                    position_tile(point),
                    position_tile(following.position),
                ),
                f"science-route:{item}",
                f"science-route-{endpoint.id}",
                depends_on=(previous,),
                belt_to_ground_type=route_step.belt_to_ground_type,
                material_item=item,
            )
            if route_step.entity == "transport-belt":
                added_points.append(normalized)
        network_targets.extend(added_points)
        used_inputs.append(endpoint)


def science_endpoint_escape_tiles(
    endpoints: tuple[InputEndpoint, ...],
) -> dict[str, set[tuple[int, int]]]:
    result: dict[str, set[tuple[int, int]]] = {}
    for endpoint in endpoints:
        if (
            endpoint.egress_inserter_position is not None
            and endpoint.egress_belt_position is not None
        ):
            direction = endpoint.egress_direction or endpoint.direction
            dx, dy = {
                Direction.NORTH: (0, -1),
                Direction.EAST: (1, 0),
                Direction.SOUTH: (0, 1),
                Direction.WEST: (-1, 0),
            }.get(direction, (1, 0))
            escape_lane = {
                position_tile(endpoint.position.offset(dx * distance, dy * distance))
                for distance in range(1, 5)
            }
            result[endpoint.id] = {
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
            result[endpoint.id] = {
                position_tile(endpoint.position.offset(dx, dy))
                for axis_x, axis_y in (
                    (1, 0),
                    (-1, 0),
                    (0, 1),
                    (0, -1),
                )
                for distance in (1, 2)
                for dx, dy in ((axis_x * distance, axis_y * distance),)
            }
    return result


def select_science_endpoint_route(
    endpoint: InputEndpoint,
    network_targets: list[Position],
    workspace: ScienceLabBuildWorkspace,
    capabilities: CapabilitySnapshot,
    underground_tunnels: set[tuple[int, int, int]],
    endpoint_escape_tiles: dict[str, set[tuple[int, int]]],
    all_endpoint_escapes: set[tuple[int, int]],
) -> tuple[Position, int, tuple[BeltRouteStep, ...]] | None:
    for inserter_position, start, direction in science_source_specs(endpoint):
        if (
            position_tile(inserter_position)
            in workspace.blocked_world | workspace.occupied | workspace.belt_tiles
            or position_tile(start)
            in workspace.blocked_world | workspace.occupied | workspace.belt_tiles
        ):
            continue
        for merge_target in sorted(
            network_targets,
            key=lambda value: (
                distance_squared(start, value),
                value.y,
                value.x,
            ),
        ):
            route_blocked = (
                workspace.blocked_world
                | workspace.occupied
                | workspace.belt_tiles
                | (all_endpoint_escapes - endpoint_escape_tiles[endpoint.id])
                | {position_tile(inserter_position)}
            ) - {position_tile(merge_target)}
            route_limit = maximum_route_tiles(start, merge_target)
            path = bounded_path(start, merge_target, route_blocked, route_limit)
            route_steps = (
                tuple(BeltRouteStep(position) for position in path) if path else ()
            )
            if (
                not route_steps
                and "underground-belt" in capabilities.entities
                and workspace.catalog.entities.get("underground-belt") is not None
            ):
                underground_route = bounded_path_with_underground(
                    start,
                    merge_target,
                    route_blocked,
                    route_limit,
                    tunnel_occupancy=underground_tunnels,
                )
                route_steps = (
                    underground_route.steps if underground_route is not None else ()
                )
            if route_steps and len(route_steps) <= route_limit:
                return inserter_position, direction, route_steps
    return None


def science_source_specs(
    endpoint: InputEndpoint,
) -> tuple[tuple[Position, Position, int], ...]:
    values = [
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
        outward_direction = endpoint.egress_direction or endpoint.direction
        values.insert(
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
    return tuple(dict.fromkeys(values))


def assemble_science_lab_plan(
    mission: MissionState,
    stage: MissionStage,
    sketch: PlanSketch,
    planner_id: str,
    site: ScienceLabSite,
    core: ScienceLabCore,
    workspace: ScienceLabBuildWorkspace,
    used_inputs: list[InputEndpoint],
) -> PlanRevision:
    packages = make_work_packages(
        workspace.actions,
        workspace.catalog,
        site.power_anchor,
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
            "labs": [position.to_dict() for position in core.centers],
            "science_items": list(site.science_items),
        },
    )
    quote = {
        "materials": dict(workspace.required),
        "power_kw": (site.lab_count * 60.0 + workspace.required["inserter"] * 13.0),
        "area_tiles": area_for_previews(workspace.previews),
    }
    goal = GoalSpec(
        id=f"{mission.spec.id}-{stage.id}-goal",
        text=stage.objective,
        title=stage.objective,
        player_index=mission.spec.owner_player,
        force=mission.spec.force,
        surface=sketch.surfaces[0],
    )
    return PlanRevision(
        plan_id=f"fc-plan-{mission.spec.id}-{stage.id}",
        revision=1,
        goal=goal,
        title=stage.objective,
        summary=(
            "A powered lab bank with dedicated science belts and a bounded "
            "registered-output fan-in."
        ),
        actions=tuple(workspace.actions),
        entity_previews=tuple(workspace.previews),
        required_items=dict(workspace.required),
        acceptance_criteria=(
            "Every registered science output remains the approved input source.",
            "All labs and science inserters are connected to live power.",
            "Dedicated belts deliver every currently required science pack.",
        ),
        risk=RiskAssessment(RiskLevel.LOW),
        anchor=site.anchor,
        planner_version=planner_id,
        input_endpoints=tuple(used_inputs),
        work_packages=tuple(packages),
        verification=verification,
        revision_schema=6,
        mission_id=mission.spec.id,
        mission_stage_id=stage.id,
        mission_envelope_hash=mission.envelope.envelope_hash,
        mission_quote=quote,
    )
