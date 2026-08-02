from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass

from factorio_companion.capabilities.site_support import (
    FAST_INSERTER_CHEST_RATE,
    belt_route_suffix_ticks,
    bounded_outside_corridor_path,
    distance_squared,
    position_tile,
)
from factorio_companion.capabilities.smelting_actions import (
    SmeltingBuildWorkspace,
)
from factorio_companion.capabilities.smelting_layout import SmeltingLayout
from factorio_companion.capabilities.smelting_policy import input_requirements
from factorio_companion.capabilities.smelting_rows import SmeltingRows
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.planning import InputAllocation
from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.contracts.models.world import InputEndpoint
from factorio_companion.geometry.routing import (
    BeltRouteStep,
    bounded_path,
    bounded_path_with_underground,
    direction_between,
    maximum_route_tiles,
    underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner


@dataclass(frozen=True)
class SmeltingRoutingResult:
    allocations: tuple[InputAllocation, ...]
    used_inputs: tuple[InputEndpoint, ...]
    longest_input_transit_ticks: int


@dataclass
class _RouteNetwork:
    targets: list[Position]
    transit_ticks: dict[tuple[int, int], int]
    endpoint_escapes: dict[str, set[tuple[int, int]]]
    all_endpoint_escapes: set[tuple[int, int]]
    foreign_input_runways: set[tuple[int, int]]
    collector_active: bool = False
    collector_note: str = "not-attempted"


@dataclass(frozen=True)
class _EndpointRoute:
    inserter_position: Position
    direction: int
    steps: tuple[BeltRouteStep, ...]
    merge_target: Position


class SmeltingInputRouter:
    def __init__(
        self,
        layout: SmeltingLayout,
        rows: SmeltingRows,
        workspace: SmeltingBuildWorkspace,
        capabilities: CapabilitySnapshot,
        catalog: PrototypeCatalog,
    ) -> None:
        self.layout = layout
        self.rows = rows
        self.workspace = workspace
        self.capabilities = capabilities
        self.catalog = catalog
        self.endpoint_route_uses: Counter[str] = Counter()
        self.used_inputs: list[InputEndpoint] = []
        self.longest_input_transit_ticks = 0

    def route_all(self) -> SmeltingRoutingResult:
        draft = self.layout.draft
        allocatable = tuple(
            endpoint
            for endpoint in draft.endpoints
            if self._endpoint_has_open_extraction(endpoint)
        )
        requirements = input_requirements(
            self.workspace.stage,
            self.catalog,
            draft.furnace_name,
        )
        allocations = tuple(
            ProceduralPlanner.allocate_inputs(allocatable, requirements)
        )
        allocated = {
            value.endpoint_id: value.allocated_rate_per_minute for value in allocations
        }
        source_inserter = (
            "fast-inserter"
            if "fast-inserter" in self.capabilities.entities
            else "inserter"
        )
        source_capacity = (
            FAST_INSERTER_CHEST_RATE if source_inserter == "fast-inserter" else 45.0
        )
        for output_item in draft.ordered_outputs:
            item = draft.row_inputs[output_item]
            selected_endpoints: list[InputEndpoint] = []
            supplied = 0.0
            for endpoint in sorted(
                (
                    value
                    for value in draft.endpoints
                    if value.item == item and allocated.get(value.id, 0) > 0
                ),
                key=lambda value: (
                    value.position.y,
                    value.position.x,
                    value.id,
                ),
            ):
                selected_endpoints.append(endpoint)
                supplied += allocated[endpoint.id]
                if supplied + 1e-6 >= requirements[item]:
                    break
            selected = [
                endpoint
                for endpoint in selected_endpoints
                for _ in range(math.ceil(allocated[endpoint.id] / source_capacity))
            ]
            self._route_inputs(
                item,
                selected,
                Position(
                    self.rows.common_input_x,
                    self.rows.row_starts[output_item].y,
                ),
                item,
                source_inserter,
            )
        coal_endpoints = [
            endpoint
            for endpoint in draft.endpoints
            if endpoint.item == "coal"
            for _ in range(math.ceil(allocated.get(endpoint.id, 0.0) / source_capacity))
        ]
        self._route_inputs(
            "coal",
            coal_endpoints,
            Position(self.rows.coal_trunk_x, self.rows.coal_trunk_ys[0] + 0.5),
            "coal",
            source_inserter,
        )
        return SmeltingRoutingResult(
            allocations,
            tuple(self.used_inputs),
            self.longest_input_transit_ticks,
        )

    def _endpoint_has_open_extraction(self, endpoint: InputEndpoint) -> bool:
        blocked = self.layout.draft.blocked_world
        if (
            endpoint.egress_inserter_position is not None
            and endpoint.egress_belt_position is not None
        ):
            candidates = (
                (endpoint.egress_inserter_position, endpoint.egress_belt_position),
            )
        else:
            candidates = (
                (endpoint.position.offset(1, 0), endpoint.position.offset(2, 0)),
                (endpoint.position.offset(-1, 0), endpoint.position.offset(-2, 0)),
                (endpoint.position.offset(0, 1), endpoint.position.offset(0, 2)),
                (endpoint.position.offset(0, -1), endpoint.position.offset(0, -2)),
            )
        return any(
            position_tile(inserter) not in blocked
            and position_tile(belt) not in blocked
            for inserter, belt in candidates
        )

    def _endpoint_escape_tiles(
        self,
    ) -> dict[str, set[tuple[int, int]]]:
        result: dict[str, set[tuple[int, int]]] = {}
        for endpoint in self.layout.draft.endpoints:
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
                    position_tile(
                        endpoint.position.offset(dx * distance, dy * distance)
                    )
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
                    for axis_x, axis_y in ((1, 0), (-1, 0), (0, 1), (0, -1))
                    for distance in (1, 2)
                    for dx, dy in ((axis_x * distance, axis_y * distance),)
                }
        return result

    def _prepare_network(
        self,
        item: str,
        item_endpoints: list[InputEndpoint],
        target: Position,
        belt_material: str,
    ) -> _RouteNetwork:
        endpoint_escapes = self._endpoint_escape_tiles()
        all_escapes = {tile for tiles in endpoint_escapes.values() for tile in tiles}
        self.workspace.protected_endpoint_egress.update(all_escapes)
        foreign_runways = {
            tile
            for tile, runway_item in self.workspace.input_runway_items.items()
            if runway_item != belt_material
        }
        network = _RouteNetwork(
            [target],
            {position_tile(target): 0},
            endpoint_escapes,
            all_escapes,
            foreign_runways,
        )
        if len(item_endpoints) >= 3:
            self._add_collector_network(
                item, item_endpoints, target, belt_material, network
            )
        return network

    def _collector_positions(
        self,
        item_endpoints: list[InputEndpoint],
        target: Position,
        belt_material: str,
        network: _RouteNetwork,
    ) -> list[Position]:
        workspace = self.workspace
        source_tiles = [position_tile(endpoint.position) for endpoint in item_endpoints]
        minimum_x = min(tile[0] for tile in source_tiles)
        maximum_x = max(tile[0] for tile in source_tiles)
        minimum_y = min(tile[1] for tile in source_tiles)
        maximum_y = max(tile[1] for tile in source_tiles)
        horizontal_bank = maximum_x - minimum_x >= maximum_y - minimum_y
        foreign_halo = {
            neighbor
            for tile, material in workspace.belt_items.items()
            if material != belt_material
            for neighbor in (
                tile,
                (tile[0] + 1, tile[1]),
                (tile[0] - 1, tile[1]),
                (tile[0], tile[1] + 1),
                (tile[0], tile[1] - 1),
            )
        }
        for offset in (4, 6, 8, 10):
            if horizontal_bank:
                collector_y = (
                    minimum_y - offset
                    if target.y <= (minimum_y + maximum_y) / 2
                    else maximum_y + offset
                )
                start = Position(minimum_x, collector_y)
                end = Position(maximum_x + 2, collector_y)
            else:
                collector_x = (
                    maximum_x + offset
                    if target.x >= (minimum_x + maximum_x) / 2
                    else minimum_x - offset
                )
                start = Position(collector_x, minimum_y)
                end = Position(collector_x, maximum_y + 2)
            blocked = (
                self.layout.draft.blocked_world
                | workspace.occupied
                | workspace.belt_tiles
                | foreign_halo
                | network.foreign_input_runways
                | workspace.egress_tiles
                | network.all_endpoint_escapes
            )
            route_limit = maximum_route_tiles(start, end)
            if position_tile(start) in blocked or position_tile(end) in blocked:
                continue
            path = bounded_path(start, end, blocked, route_limit)
            if path:
                return [
                    Position(math.floor(value.x) + 0.5, math.floor(value.y) + 0.5)
                    for value in path
                ]
        return []

    def _add_collector_network(
        self,
        item: str,
        item_endpoints: list[InputEndpoint],
        target: Position,
        belt_material: str,
        network: _RouteNetwork,
    ) -> None:
        network.collector_note = "no-clear-line"
        positions = self._collector_positions(
            item_endpoints, target, belt_material, network
        )
        if not positions:
            return
        exit_position = min(
            (positions[0], positions[-1]),
            key=lambda value: (
                distance_squared(value, target),
                value.y,
                value.x,
            ),
        )
        collector_tiles = {position_tile(value) for value in positions}
        workspace = self.workspace
        foreign_halo = {
            neighbor
            for tile, material in workspace.belt_items.items()
            if material != belt_material
            for neighbor in (
                tile,
                (tile[0] + 1, tile[1]),
                (tile[0] - 1, tile[1]),
                (tile[0], tile[1] + 1),
                (tile[0], tile[1] - 1),
            )
        }
        blocked = (
            self.layout.draft.blocked_world
            | workspace.occupied
            | workspace.belt_tiles
            | foreign_halo
            | network.foreign_input_runways
            | workspace.egress_tiles
            | network.all_endpoint_escapes
            | (collector_tiles - {position_tile(exit_position)})
        ) - {position_tile(target)}
        route = bounded_path(
            exit_position,
            target,
            blocked,
            maximum_route_tiles(exit_position, target),
        )
        if not route:
            network.collector_note = f"no-route-from-{position_tile(exit_position)}"
            return
        network.collector_note = (
            f"{position_tile(exit_position)}->{position_tile(target)}"
        )
        route_steps = tuple(
            BeltRouteStep(
                Position(math.floor(point.x) + 0.5, math.floor(point.y) + 0.5)
            )
            for point in route
        )
        suffix_ticks = belt_route_suffix_ticks(route_steps, self.catalog)
        previous = ""
        for path_index, point in enumerate(route[:-1]):
            following = route[path_index + 1]
            normalized = Position(math.floor(point.x) + 0.5, math.floor(point.y) + 0.5)
            previous = workspace.add_build(
                "transport-belt",
                normalized,
                direction_between(position_tile(point), position_tile(following)),
                f"collector-route:{belt_material}",
                f"collector-{item}",
                depends_on=((previous,) if previous else ()),
            )
        exit_tile = position_tile(exit_position)
        for route_index, route_step in enumerate(route_steps[:-1]):
            network.transit_ticks[position_tile(route_step.position)] = suffix_ticks[
                route_index
            ]
        exit_index = 0 if exit_position == positions[0] else len(positions) - 1
        for collector_index, position in enumerate(positions):
            tile = position_tile(position)
            if tile == exit_tile:
                continue
            next_position = positions[
                collector_index - 1 if exit_index == 0 else collector_index + 1
            ]
            workspace.add_build(
                "transport-belt",
                position,
                direction_between(tile, position_tile(next_position)),
                f"collector:{belt_material}",
                f"collector-{item}",
            )
            path_to_exit = (
                tuple(
                    BeltRouteStep(value)
                    for value in reversed(positions[: collector_index + 1])
                )
                if exit_index == 0
                else tuple(
                    BeltRouteStep(value) for value in positions[collector_index:]
                )
            )
            path_ticks = belt_route_suffix_ticks(path_to_exit, self.catalog)
            network.transit_ticks[tile] = (
                path_ticks[0] if path_ticks else 0
            ) + network.transit_ticks.get(exit_tile, 0)
        network.targets = [*positions, *route[:-1]]
        network.collector_active = True

    def _foreign_belt_discharge(
        self,
        belt_material: str,
    ) -> set[tuple[int, int]]:
        vectors = {
            Direction.NORTH: (0, -1),
            Direction.EAST: (1, 0),
            Direction.SOUTH: (0, 1),
            Direction.WEST: (-1, 0),
        }
        return {
            (tile[0] + vector[0], tile[1] + vector[1])
            for tile, material in self.workspace.belt_items.items()
            if material != belt_material
            for vector in (
                vectors.get(self.workspace.belt_directions.get(tile, -1), (0, 0)),
            )
        }

    def _source_choices(
        self,
        endpoint: InputEndpoint,
        foreign_discharge: set[tuple[int, int]],
        network: _RouteNetwork,
    ) -> tuple[tuple[Position, Position, int], ...]:
        generic = (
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
        specs = generic
        if (
            endpoint.egress_inserter_position is not None
            and endpoint.egress_belt_position is not None
        ):
            outward = (
                endpoint.egress_direction
                if endpoint.egress_direction is not None
                else endpoint.direction
            )
            contracted = (
                endpoint.egress_inserter_position,
                endpoint.egress_belt_position,
                {
                    Direction.NORTH: Direction.SOUTH,
                    Direction.EAST: Direction.WEST,
                    Direction.SOUTH: Direction.NORTH,
                    Direction.WEST: Direction.EAST,
                }.get(outward, Direction.WEST),
            )
            specs = (
                (contracted,) if self.endpoint_route_uses[endpoint.id] == 0 else generic
            )
        unavailable = (
            self.layout.draft.blocked_world
            | self.workspace.occupied
            | self.workspace.belt_tiles
            | foreign_discharge
            | network.foreign_input_runways
            | self.workspace.egress_tiles
        )
        return tuple(
            spec
            for spec in specs
            if position_tile(spec[0]) not in unavailable
            and position_tile(spec[1]) not in unavailable
        )

    def _safe_ingress_tiles(
        self,
        endpoint: InputEndpoint,
        merge_target: Position,
        inserter_position: Position,
        belt_material: str,
        network: _RouteNetwork,
    ) -> set[tuple[int, int]]:
        merge_tile = position_tile(merge_target)
        vectors = {
            Direction.NORTH: (0, -1),
            Direction.EAST: (1, 0),
            Direction.SOUTH: (0, 1),
            Direction.WEST: (-1, 0),
        }
        safe: set[tuple[int, int]] = set()
        for ingress in (
            (merge_tile[0] + 1, merge_tile[1]),
            (merge_tile[0], merge_tile[1] + 1),
            (merge_tile[0], merge_tile[1] - 1),
            (merge_tile[0] - 1, merge_tile[1]),
        ):
            if ingress in (
                self.layout.draft.blocked_world
                | self.workspace.occupied
                | self.workspace.belt_tiles
                | network.foreign_input_runways
                | self.workspace.egress_tiles
                | (network.all_endpoint_escapes - network.endpoint_escapes[endpoint.id])
                | {position_tile(inserter_position)}
            ):
                continue
            receives_foreign = any(
                self.workspace.belt_items.get(source_tile, belt_material)
                != belt_material
                and (
                    source_tile[0] + vector[0],
                    source_tile[1] + vector[1],
                )
                == ingress
                for source_tile in (
                    (ingress[0] + 1, ingress[1]),
                    (ingress[0] - 1, ingress[1]),
                    (ingress[0], ingress[1] + 1),
                    (ingress[0], ingress[1] - 1),
                )
                for vector in (
                    vectors.get(
                        self.workspace.belt_directions.get(source_tile, -1),
                        (0, 0),
                    ),
                )
            )
            if not receives_foreign:
                safe.add(ingress)
        return safe

    def _underground_route(
        self,
        start: Position,
        target: Position,
        blocked: set[tuple[int, int]],
        route_limit: int,
    ) -> tuple[BeltRouteStep, ...]:
        if (
            "underground-belt" not in self.capabilities.entities
            or self.catalog.entities.get("underground-belt") is None
        ):
            return ()
        underground_blocked = set(blocked)
        for _ in range(4):
            route = bounded_path_with_underground(
                start,
                target,
                underground_blocked,
                route_limit,
                tunnel_occupancy=self.workspace.underground_tunnels,
            )
            steps = route.steps if route is not None else ()
            conflicts: set[tuple[int, int]] = set()
            candidate_entities: dict[tuple[int, int], tuple[str, str]] = {}
            for step in steps[:-1]:
                tile = position_tile(step.position)
                candidate = (step.entity, step.belt_to_ground_type)
                existing_candidate = candidate_entities.get(tile)
                existing_entity = self.workspace.entity_at.get(tile)
                if (
                    existing_candidate is not None and existing_candidate != candidate
                ) or (
                    existing_entity is not None and existing_entity[0] != step.entity
                ):
                    conflicts.add(tile)
                candidate_entities[tile] = candidate
            if not conflicts:
                return tuple(steps)
            underground_blocked.update(conflicts)
        return ()

    def _route_blocked(
        self,
        endpoint: InputEndpoint,
        merge_target: Position,
        inserter_position: Position,
        foreign_discharge: set[tuple[int, int]],
        safe_ingress: set[tuple[int, int]],
        network: _RouteNetwork,
    ) -> set[tuple[int, int]]:
        return (
            (
                self.layout.draft.blocked_world
                | self.workspace.occupied
                | self.workspace.belt_tiles
                | foreign_discharge
                | network.foreign_input_runways
                | self.workspace.egress_tiles
                | (network.all_endpoint_escapes - network.endpoint_escapes[endpoint.id])
                | {position_tile(inserter_position)}
            )
            - {position_tile(merge_target)}
            - safe_ingress
        )

    def _diagnostic(
        self,
        endpoint: InputEndpoint,
        start: Position,
        merge_target: Position,
        inserter_position: Position,
        route_blocked: set[tuple[int, int]],
        route_limit: int,
        safe_ingress: set[tuple[int, int]],
        belt_material: str,
        foreign_discharge: set[tuple[int, int]],
        network: _RouteNetwork,
    ) -> str:
        foreign_halo = {
            neighbor
            for tile, material in self.workspace.belt_items.items()
            if material != belt_material
            for neighbor in (
                tile,
                (tile[0] + 1, tile[1]),
                (tile[0] - 1, tile[1]),
                (tile[0], tile[1] + 1),
                (tile[0], tile[1] - 1),
            )
        }
        unrestricted = bounded_path(start, merge_target, set(), route_limit)
        unrestricted_tiles = {position_tile(value) for value in unrestricted}
        groups = {
            "world": self.layout.draft.blocked_world,
            "machines": self.workspace.occupied,
            "belts": self.workspace.belt_tiles,
            "foreign-belt-halo": foreign_halo,
            "foreign-belt-discharge": foreign_discharge,
            "foreign-runways": network.foreign_input_runways,
            "output-egress": self.workspace.egress_tiles,
            "other-endpoint-egress": (
                network.all_endpoint_escapes - network.endpoint_escapes[endpoint.id]
            ),
            "source-inserter": {position_tile(inserter_position)},
        }
        goal_tile = position_tile(merge_target)
        goal_neighbors = (
            (goal_tile[0] + 1, goal_tile[1]),
            (goal_tile[0], goal_tile[1] + 1),
            (goal_tile[0], goal_tile[1] - 1),
            (goal_tile[0] - 1, goal_tile[1]),
        )
        start_tile = position_tile(start)
        start_neighbors = (
            (start_tile[0] + 1, start_tile[1]),
            (start_tile[0], start_tile[1] + 1),
            (start_tile[0], start_tile[1] - 1),
            (start_tile[0] - 1, start_tile[1]),
        )
        extended = bounded_path(start, merge_target, route_blocked, route_limit + 64)
        return (
            f"{position_tile(start)}->{position_tile(merge_target)} "
            f"limit={route_limit} direct-blockers="
            + ",".join(
                name for name, tiles in groups.items() if unrestricted_tiles & tiles
            )
            + " goal-neighbors="
            + ",".join(
                f"{neighbor}:"
                + "/".join(name for name, tiles in groups.items() if neighbor in tiles)
                for neighbor in goal_neighbors
            )
            + " start-neighbors="
            + ",".join(
                f"{neighbor}:"
                + "/".join(name for name, tiles in groups.items() if neighbor in tiles)
                for neighbor in start_neighbors
            )
            + " safe-ingress="
            + repr(sorted(safe_ingress))
            + " repairs="
            + ",".join(
                name
                for name, tiles in groups.items()
                if bounded_path(start, merge_target, route_blocked - tiles, route_limit)
            )
            + " extended-length="
            + str(len(extended))
        )

    def _select_endpoint_route(
        self,
        endpoint: InputEndpoint,
        item: str,
        belt_material: str,
        network: _RouteNetwork,
    ) -> tuple[_EndpointRoute | None, int, list[str]]:
        foreign_discharge = self._foreign_belt_discharge(belt_material)
        source_choices = self._source_choices(endpoint, foreign_discharge, network)
        diagnostics: list[str] = []
        for inserter_position, start, direction in source_choices:
            candidates = sorted(
                network.targets,
                key=lambda value: (
                    distance_squared(start, value),
                    value.y,
                    value.x,
                ),
            )
            for merge_target in candidates:
                safe_ingress = self._safe_ingress_tiles(
                    endpoint,
                    merge_target,
                    inserter_position,
                    belt_material,
                    network,
                )
                blocked = self._route_blocked(
                    endpoint,
                    merge_target,
                    inserter_position,
                    foreign_discharge,
                    safe_ingress,
                    network,
                )
                route_limit = maximum_route_tiles(start, merge_target)
                path = bounded_path(start, merge_target, blocked, route_limit)
                if not path and item == "coal" and len(network.targets) == 1:
                    path = bounded_outside_corridor_path(
                        start, merge_target, blocked, route_limit
                    )
                steps = tuple(BeltRouteStep(value) for value in path) if path else ()
                if not steps:
                    steps = self._underground_route(
                        start, merge_target, blocked, route_limit
                    )
                if steps and len(steps) <= route_limit:
                    return (
                        _EndpointRoute(
                            inserter_position,
                            direction,
                            steps,
                            merge_target,
                        ),
                        len(source_choices),
                        diagnostics,
                    )
                if len(diagnostics) < 4:
                    diagnostics.append(
                        self._diagnostic(
                            endpoint,
                            start,
                            merge_target,
                            inserter_position,
                            blocked,
                            route_limit,
                            safe_ingress,
                            belt_material,
                            foreign_discharge,
                            network,
                        )
                    )
        return None, len(source_choices), diagnostics

    def _emit_endpoint_route(
        self,
        endpoint: InputEndpoint,
        item: str,
        belt_material: str,
        source_inserter: str,
        route: _EndpointRoute,
        network: _RouteNetwork,
    ) -> None:
        suffix_ticks = belt_route_suffix_ticks(route.steps, self.catalog)
        downstream_ticks = network.transit_ticks.get(
            position_tile(route.merge_target), 0
        )
        if suffix_ticks:
            self.longest_input_transit_ticks = max(
                self.longest_input_transit_ticks,
                suffix_ticks[0] + downstream_ticks,
            )
        self.workspace.underground_tunnels.update(
            underground_tunnel_occupancy(route.steps)
        )
        source_action = self.workspace.add_build(
            source_inserter,
            route.inserter_position,
            route.direction,
            f"source:{item}",
            f"source-{endpoint.id}",
        )
        self.endpoint_route_uses[endpoint.id] += 1
        previous = source_action
        added_points: list[Position] = []
        for path_index, route_step in enumerate(route.steps[:-1]):
            following = route.steps[path_index + 1]
            point = route_step.position
            normalized = Position(math.floor(point.x) + 0.5, math.floor(point.y) + 0.5)
            belt_direction = (
                route_step.direction
                if route_step.direction is not None
                else direction_between(
                    position_tile(point), position_tile(following.position)
                )
            )
            previous = self.workspace.add_build(
                route_step.entity,
                normalized,
                belt_direction,
                f"route:{belt_material}",
                f"route-{endpoint.id}",
                depends_on=(previous,),
                belt_to_ground_type=route_step.belt_to_ground_type,
            )
            if route_step.entity == "transport-belt":
                added_points.append(normalized)
                network.transit_ticks[position_tile(normalized)] = (
                    suffix_ticks[path_index] + downstream_ticks
                )
        network.targets.extend(added_points)
        self.used_inputs.append(endpoint)

    def _route_inputs(
        self,
        item: str,
        item_endpoints: list[InputEndpoint],
        target: Position,
        belt_material: str,
        source_inserter: str,
    ) -> None:
        network = self._prepare_network(item, item_endpoints, target, belt_material)
        for endpoint in sorted(
            item_endpoints,
            key=lambda value: (
                distance_squared(value.position, target),
                value.position.y,
                value.position.x,
                value.id,
            ),
        ):
            route, source_count, diagnostics = self._select_endpoint_route(
                endpoint, item, belt_material, network
            )
            if source_count == 0:
                raise MissionStrategyRequired(
                    f"no extraction side is open on endpoint {endpoint.id}"
                )
            if route is None:
                raise MissionStrategyRequired(
                    "no crossing-free merge route connects endpoint "
                    f"{endpoint.id} at {position_tile(endpoint.position)} "
                    f"to {position_tile(target)}; collector="
                    f"{network.collector_active}:{network.collector_note}; "
                    f"network_tiles={len(network.targets)}; "
                    f"source_choices={source_count}; "
                    f"diagnostics={' | '.join(diagnostics)}"
                )
            self._emit_endpoint_route(
                endpoint,
                item,
                belt_material,
                source_inserter,
                route,
                network,
            )
