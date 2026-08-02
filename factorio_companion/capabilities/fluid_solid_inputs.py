from __future__ import annotations

import math
from collections.abc import Callable

from factorio_companion.capabilities.production_infrastructure import (
    ProductionInfrastructure,
)
from factorio_companion.capabilities.site_support import (
    distance_squared,
    position_tile,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.planning import InputAllocation
from factorio_companion.contracts.models.world import InputEndpoint
from factorio_companion.geometry.routing import (
    BeltRouteStep,
    bounded_path,
    bounded_path_with_underground,
    direction_between,
    emit_belt_route_steps,
    maximum_route_tiles,
    underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.types import MissingInputError

BuildEmitter = Callable[..., str]
RecipeResolver = Callable[[str], object | None]


class FluidSolidInputRouter:
    def __init__(
        self,
        infrastructure: ProductionInfrastructure,
        catalog: PrototypeCatalog,
        recipe_for_output: RecipeResolver,
        blocked_world: set[tuple[int, int]],
        occupied: set[tuple[int, int]],
        belt_tiles: set[tuple[int, int]],
        add_build: BuildEmitter,
        inserter_name: str,
        input_allocations: tuple[InputAllocation, ...],
        underground_tunnels: set[tuple[int, int, int]] | None,
    ) -> None:
        self.infrastructure = infrastructure
        self.catalog = catalog
        self.recipe_for_output = recipe_for_output
        self.blocked_world = blocked_world
        self.occupied = occupied
        self.belt_tiles = belt_tiles
        self.add_build = add_build
        self.inserter_name = inserter_name
        self.input_allocations = input_allocations
        self.underground_tunnels = underground_tunnels

    def route(
        self,
        requirements: dict[str, float],
        chemical_positions: dict[str, list[Position]],
        chemical_actions: dict[str, list[str]],
        *,
        route_sources: bool,
    ) -> list[InputEndpoint]:
        used: list[InputEndpoint] = []
        for item, required_rate in sorted(requirements.items()):
            consumers = self._consumers(
                item,
                chemical_positions,
                chemical_actions,
            )
            if not consumers:
                continue
            upstream = self._emit_local_trunk(item, consumers)
            if route_sources:
                used.extend(self._route_item_sources(item, required_rate, upstream))
        return used

    def _consumers(
        self,
        item: str,
        chemical_positions: dict[str, list[Position]],
        chemical_actions: dict[str, list[str]],
    ) -> list[tuple[Position, str, str]]:
        consumers: list[tuple[Position, str, str]] = []
        for output_item, positions in sorted(chemical_positions.items()):
            recipe = self.recipe_for_output(output_item)
            if recipe is None or not any(
                ingredient.name == item and ingredient.type == "item"
                for ingredient in recipe.ingredients
            ):
                continue
            consumers.extend(
                (position, chemical_actions[output_item][index], output_item)
                for index, position in enumerate(positions)
            )
        return consumers

    def _emit_local_trunk(
        self,
        item: str,
        consumers: list[tuple[Position, str, str]],
    ) -> Position:
        belt_x = math.floor(consumers[0][0].x) - 3
        minimum_y = math.floor(min(value[0].y for value in consumers))
        maximum_y = math.floor(max(value[0].y for value in consumers))
        endpoints = self.infrastructure.endpoints(item)
        north_end = Position(belt_x + 0.5, minimum_y + 0.5)
        south_end = Position(belt_x + 0.5, maximum_y + 0.5)
        upstream = min(
            (north_end, south_end),
            key=lambda candidate: (
                min(
                    (
                        distance_squared(endpoint.position, candidate)
                        for endpoint in endpoints
                    ),
                    default=math.inf,
                ),
                candidate.y,
                candidate.x,
            ),
        )
        belt_direction = Direction.SOUTH if upstream == north_end else Direction.NORTH
        local_actions: dict[tuple[int, int], str] = {}
        for y in range(minimum_y, maximum_y + 1):
            position = Position(belt_x + 0.5, y + 0.5)
            local_actions[(belt_x, y)] = self.add_build(
                "transport-belt",
                position,
                belt_direction,
                f"input:{item}",
                f"chemistry-input-{item}",
            )
        for position, machine_action, output_item in consumers:
            y = math.floor(position.y)
            self.add_build(
                self.inserter_name,
                Position(belt_x + 1.5, y + 0.5),
                Direction.WEST,
                f"feed:{item}",
                f"chemistry-{output_item}",
                depends_on=(machine_action, local_actions[(belt_x, y)]),
            )
        return upstream

    def _route_item_sources(
        self,
        item: str,
        required_rate: float,
        upstream: Position,
    ) -> list[InputEndpoint]:
        endpoints = self.infrastructure.endpoints(item)
        selected = self._allocated_endpoints(item, required_rate, endpoints)
        network_targets = [upstream]
        used: list[InputEndpoint] = []
        for endpoint in selected:
            selected_route = self._select_route(endpoint, network_targets)
            if selected_route is None:
                raise MissionStrategyRequired(
                    f"no crossing-free {item} route connects endpoint {endpoint.id}"
                )
            inserter_position, source_direction, route_steps = selected_route
            self._emit_source_route(
                item,
                endpoint,
                inserter_position,
                source_direction,
                route_steps,
            )
            network_targets.extend(
                Position(
                    math.floor(step.position.x) + 0.5,
                    math.floor(step.position.y) + 0.5,
                )
                for step in route_steps
                if step.entity == "transport-belt"
            )
            used.append(endpoint)
        return used

    def _allocated_endpoints(
        self,
        item: str,
        required_rate: float,
        endpoints: tuple[InputEndpoint, ...],
    ) -> list[InputEndpoint]:
        allocated_rates = {
            allocation.endpoint_id: allocation.allocated_rate_per_minute
            for allocation in self.input_allocations
            if allocation.item == item and allocation.allocated_rate_per_minute > 1e-6
        }
        if allocated_rates:
            selected = [
                endpoint for endpoint in endpoints if endpoint.id in allocated_rates
            ]
            supplied = sum(allocated_rates[endpoint.id] for endpoint in selected)
        else:
            selected = []
            supplied = 0.0
            for endpoint in sorted(
                endpoints,
                key=lambda value: (
                    -value.available_rate,
                    value.position.y,
                    value.position.x,
                    value.id,
                ),
            ):
                if endpoint.available_rate <= 1e-6:
                    continue
                selected.append(endpoint)
                supplied += endpoint.available_rate
                if supplied + 1e-6 >= required_rate:
                    break
        if supplied + 1e-6 < required_rate:
            raise MissingInputError(
                {item: required_rate},
                {
                    item: {
                        "required": required_rate,
                        "declared": sum(
                            endpoint.rate_per_minute
                            for endpoint in self.infrastructure.endpoints(item)
                        ),
                        "usable": sum(
                            min(120.0, endpoint.rate_per_minute)
                            for endpoint in self.infrastructure.endpoints(item)
                        ),
                        "missing": required_rate - supplied,
                    }
                },
            )
        return selected

    def _select_route(
        self,
        endpoint: InputEndpoint,
        network_targets: list[Position],
    ) -> tuple[Position, int, tuple[BeltRouteStep, ...]] | None:
        for inserter_position, start, source_direction in _source_choices(endpoint):
            if (
                position_tile(inserter_position)
                in self.blocked_world | self.occupied | self.belt_tiles
                or position_tile(start)
                in self.blocked_world | self.occupied | self.belt_tiles
            ):
                continue
            for target in sorted(
                network_targets,
                key=lambda value: (
                    distance_squared(start, value),
                    value.y,
                    value.x,
                ),
            ):
                route_steps = self._path_steps(
                    start,
                    target,
                    inserter_position,
                )
                if route_steps:
                    return inserter_position, source_direction, route_steps
        return None

    def _path_steps(
        self,
        start: Position,
        target: Position,
        inserter_position: Position,
    ) -> tuple[BeltRouteStep, ...]:
        route_blocked = (self.blocked_world | self.occupied | self.belt_tiles) - {
            position_tile(target)
        }
        route_blocked.add(position_tile(inserter_position))
        route_limit = maximum_route_tiles(start, target)
        path = bounded_path(start, target, route_blocked, route_limit)
        if path and len(path) <= route_limit:
            return tuple(BeltRouteStep(point) for point in path)
        underground_entity = self.catalog.entities.get("underground-belt")
        underground_route = None
        if (
            underground_entity is not None
            and underground_entity.available
            and "underground-belt" in self.catalog.items
        ):
            underground_route = bounded_path_with_underground(
                start,
                target,
                route_blocked,
                route_limit,
                tunnel_occupancy=(self.underground_tunnels or set()),
            )
        if underground_route is not None and any(
            position_tile(step.position) in (self.blocked_world | self.occupied)
            or (
                position_tile(step.position) in self.belt_tiles
                and position_tile(step.position) != position_tile(target)
            )
            for step in underground_route.steps
        ):
            underground_route = None
        return underground_route.steps if underground_route is not None else ()

    def _emit_source_route(
        self,
        item: str,
        endpoint: InputEndpoint,
        inserter_position: Position,
        source_direction: int,
        route_steps: tuple[BeltRouteStep, ...],
    ) -> None:
        previous = self.add_build(
            self.inserter_name,
            inserter_position,
            source_direction,
            f"source:{item}",
            f"source-{endpoint.id}",
        )

        def emit_route_step(
            step: BeltRouteStep,
            belt_direction: int,
            dependencies: tuple[str, ...],
        ) -> str:
            return self.add_build(
                step.entity,
                Position(
                    math.floor(step.position.x) + 0.5,
                    math.floor(step.position.y) + 0.5,
                ),
                belt_direction,
                f"route:{item}",
                f"route-{endpoint.id}",
                depends_on=dependencies,
                belt_to_ground_type=step.belt_to_ground_type,
            )

        emit_belt_route_steps(
            route_steps,
            emit_route_step,
            initial_dependency=previous,
        )
        if self.underground_tunnels is not None:
            self.underground_tunnels.update(underground_tunnel_occupancy(route_steps))


def _source_choices(
    endpoint: InputEndpoint,
) -> tuple[tuple[Position, Position, int], ...]:
    if (
        endpoint.egress_inserter_position is not None
        and endpoint.egress_belt_position is not None
    ):
        return (
            (
                endpoint.egress_inserter_position,
                endpoint.egress_belt_position,
                direction_between(
                    position_tile(endpoint.egress_inserter_position),
                    position_tile(endpoint.position),
                ),
            ),
        )
    return (
        (
            endpoint.position.offset(1, 0),
            endpoint.position.offset(2, 0),
            Direction.WEST,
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
        (
            endpoint.position.offset(-1, 0),
            endpoint.position.offset(-2, 0),
            Direction.EAST,
        ),
    )
