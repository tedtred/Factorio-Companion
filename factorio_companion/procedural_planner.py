from __future__ import annotations

import math
import re
import heapq
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable

from .copilot_models import (
    GoalSpec,
    InputAllocation,
    InputEndpoint,
    MaterialFlow,
    PlanAction,
    PlanRevision,
    ProductionBlock,
    RiskAssessment,
    RiskLevel,
    VerificationSpec,
    VerificationTarget,
    WorkPackage,
)
from .models import Direction, Position, WorldSnapshot


@dataclass(frozen=True)
class RecipeIngredient:
    name: str
    amount: float
    type: str = "item"
    fluidbox_index: int = 0
    minimum_temperature: float | None = None
    maximum_temperature: float | None = None
    catalyst_amount: float = 0.0


@dataclass(frozen=True)
class RecipeProduct:
    name: str
    amount: float
    type: str = "item"
    probability: float = 1.0
    fluidbox_index: int = 0
    temperature: float | None = None
    catalyst_amount: float = 0.0


@dataclass(frozen=True)
class RecipeSpec:
    name: str
    energy: float
    category: str
    ingredients: tuple[RecipeIngredient, ...]
    products: tuple[RecipeProduct, ...]
    enabled: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RecipeSpec":
        categories = data.get("categories") or [data.get("category", "crafting")]
        return cls(
            name=str(data["name"]),
            energy=max(0.001, float(data.get("energy", 0.5))),
            category=str(categories[0] if categories else "crafting"),
            ingredients=tuple(
                RecipeIngredient(
                    name=str(item.get("name", "")),
                    amount=float(item.get("amount", 1)),
                    type=str(item.get("type", "item")),
                    fluidbox_index=int(item.get("fluidbox_index", 0) or 0),
                    minimum_temperature=(
                        float(item["minimum_temperature"])
                        if item.get("minimum_temperature") is not None
                        else None
                    ),
                    maximum_temperature=(
                        float(item["maximum_temperature"])
                        if item.get("maximum_temperature") is not None
                        else None
                    ),
                    catalyst_amount=float(
                        item.get("catalyst_amount", 0) or 0
                    ),
                )
                for item in data.get("ingredients", [])
                if item.get("name")
            ),
            products=tuple(
                RecipeProduct(
                    name=str(item.get("name", "")),
                    amount=float(item.get("amount", item.get("amount_min", 1))),
                    type=str(item.get("type", "item")),
                    probability=float(item.get("probability", 1)),
                    fluidbox_index=int(item.get("fluidbox_index", 0) or 0),
                    temperature=(
                        float(item["temperature"])
                        if item.get("temperature") is not None
                        else None
                    ),
                    catalyst_amount=float(
                        item.get("catalyst_amount", 0) or 0
                    ),
                )
                for item in data.get("products", [])
                if item.get("name")
            ),
            enabled=bool(data.get("enabled", True)),
        )


@dataclass(frozen=True)
class MachineSpec:
    name: str
    item: str
    crafting_speed: float
    categories: tuple[str, ...]
    width: int = 3
    height: int = 3
    energy_usage_kw: float = 0.0
    available: bool = True
    entity_type: str = "assembling-machine"
    fluidboxes: tuple["FluidBoxSpec", ...] = ()
    rocket_parts_required: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MachineSpec":
        collision = data.get("collision_box") or {}
        left_top = collision.get("left_top") or collision.get("left-top") or {"x": -1.4, "y": -1.4}
        right_bottom = collision.get("right_bottom") or collision.get("right-bottom") or {"x": 1.4, "y": 1.4}
        width = max(1, math.ceil(float(right_bottom.get("x", 1.4)) - float(left_top.get("x", -1.4))))
        height = max(1, math.ceil(float(right_bottom.get("y", 1.4)) - float(left_top.get("y", -1.4))))
        return cls(
            name=str(data["name"]),
            item=str(data.get("item") or data.get("place_item") or data["name"]),
            crafting_speed=max(0.01, float(data.get("crafting_speed", 1))),
            categories=tuple(str(value) for value in data.get("categories", ["crafting"])),
            width=width,
            height=height,
            energy_usage_kw=float(data.get("energy_usage_kw", 0)),
            available=bool(data.get("available", True)),
            entity_type=str(data.get("entity_type", data.get("type", "assembling-machine"))),
            fluidboxes=tuple(
                FluidBoxSpec.from_dict(value)
                for value in data.get("fluidboxes", [])
            ),
            rocket_parts_required=max(
                0,
                int(data.get("rocket_parts_required", 0) or 0),
            ),
        )


@dataclass(frozen=True)
class ItemSpec:
    name: str
    stack_size: int = 100
    available: bool = True
    spoil_ticks: int = 0
    spoil_result: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ItemSpec":
        return cls(
            name=str(data["name"]),
            stack_size=max(1, int(data.get("stack_size", 100))),
            available=bool(data.get("available", True)),
            spoil_ticks=max(0, int(data.get("spoil_ticks", 0) or 0)),
            spoil_result=str(data.get("spoil_result", "") or ""),
        )


@dataclass(frozen=True)
class FluidConnectionSpec:
    positions: tuple[Position, ...]
    connection_type: str = "normal"
    flow_direction: str = "input-output"
    direction: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FluidConnectionSpec":
        return cls(
            positions=tuple(
                Position.from_dict(value) for value in data.get("positions", [])
            ),
            connection_type=str(data.get("connection_type", "normal")),
            flow_direction=str(data.get("flow_direction", "input-output")),
            direction=int(data.get("direction", 0)),
        )


@dataclass(frozen=True)
class FluidBoxSpec:
    index: int
    production_type: str
    filter: str = ""
    pipe_connections: tuple[FluidConnectionSpec, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FluidBoxSpec":
        return cls(
            index=int(data.get("index", 0)),
            production_type=str(data.get("production_type", "input-output")),
            filter=str(data.get("filter", "")),
            pipe_connections=tuple(
                FluidConnectionSpec.from_dict(value)
                for value in data.get("pipe_connections", [])
            ),
        )


@dataclass(frozen=True)
class EntitySpec:
    name: str
    item: str
    type: str
    available: bool = True
    supply_area_distance: float = 0.0
    max_wire_distance: float = 0.0
    belt_speed: float = 0.0
    inserter_rotation_speed: float = 0.0
    inserter_extension_speed: float = 0.0
    mining_speed: float = 0.0
    fluidboxes: tuple[FluidBoxSpec, ...] = ()
    width: int = 1
    height: int = 1

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EntitySpec":
        collision = data.get("collision_box") or {}
        left_top = (
            collision.get("left_top")
            or collision.get("left-top")
            or {"x": -0.4, "y": -0.4}
        )
        right_bottom = (
            collision.get("right_bottom")
            or collision.get("right-bottom")
            or {"x": 0.4, "y": 0.4}
        )
        return cls(
            name=str(data["name"]),
            item=str(data.get("item") or data["name"]),
            type=str(data.get("type", "")),
            available=bool(data.get("available", True)),
            supply_area_distance=float(data.get("supply_area_distance", 0)),
            max_wire_distance=float(data.get("max_wire_distance", 0)),
            belt_speed=float(data.get("belt_speed", 0)),
            inserter_rotation_speed=float(data.get("inserter_rotation_speed", 0)),
            inserter_extension_speed=float(data.get("inserter_extension_speed", 0)),
            mining_speed=float(data.get("mining_speed", 0)),
            fluidboxes=tuple(
                FluidBoxSpec.from_dict(value)
                for value in data.get("fluidboxes", [])
            ),
            width=max(
                1,
                math.ceil(
                    float(right_bottom.get("x", 0.4))
                    - float(left_top.get("x", -0.4))
                ),
            ),
            height=max(
                1,
                math.ceil(
                    float(right_bottom.get("y", 0.4))
                    - float(left_top.get("y", -0.4))
                ),
            ),
        )


def fluid_connection_positions(
    entity: EntitySpec | MachineSpec,
    position: Position,
    *,
    direction: int = 0,
    production_type: str = "",
    fluidbox_index: int = 0,
) -> tuple[Position, ...]:
    return tuple(
        point
        for point, _ in fluid_connection_points(
            entity,
            position,
            direction=direction,
            production_type=production_type,
            fluidbox_index=fluidbox_index,
        )
    )


def fluid_connection_points(
    entity: EntitySpec | MachineSpec,
    position: Position,
    *,
    direction: int = 0,
    production_type: str = "",
    fluidbox_index: int = 0,
) -> tuple[tuple[Position, int], ...]:
    orientation = (int(direction) // 4) % 4
    result: list[tuple[Position, int]] = []
    for fluidbox in entity.fluidboxes:
        if production_type and fluidbox.production_type != production_type:
            continue
        if fluidbox_index and fluidbox.index != fluidbox_index:
            continue
        for connection in fluidbox.pipe_connections:
            if not connection.positions:
                continue
            relative = connection.positions[
                min(orientation, len(connection.positions) - 1)
            ]
            connection_direction = (int(connection.direction) + int(direction)) % 16
            offset = _belt_direction_offset(connection_direction)
            if offset is None:
                continue
            result.append(
                (
                    Position(
                        position.x + relative.x + offset[0],
                        position.y + relative.y + offset[1],
                    ),
                    connection_direction,
                )
            )
    return tuple(result)


@dataclass(frozen=True)
class FluidRouteRequest:
    id: str
    fluid: str
    source: Position
    target: Position
    source_dependency: str = ""
    target_dependency: str = ""
    block_id: str = ""
    source_clearance: tuple[Position, ...] = ()
    target_clearance: tuple[Position, ...] = ()


def compile_fluid_pipe_routes(
    routes: Iterable[FluidRouteRequest],
    *,
    blocked_tiles: Iterable[tuple[int, int]] = (),
    underground_crossing_tiles: Iterable[tuple[int, int]] = (),
    max_underground_distance: int = 10,
    owner_player: int = 0,
    idempotency_prefix: str = "fluid-route",
    action_id_prefix: str = "pipe",
    fluid_priority: tuple[str, ...] = (),
    compact_straight_runs: bool = False,
    grow_from_existing_network: bool = False,
) -> tuple[tuple[PlanAction, ...], dict[str, tuple[str, ...]]]:
    occupied = set(blocked_tiles)
    crossing_tiles = set(underground_crossing_tiles)
    pipe_fluid_by_tile: dict[tuple[int, int], str] = {}
    pipe_action_by_tile: dict[tuple[int, int], str] = {}
    pipe_entity_by_tile: dict[tuple[int, int], str] = {}
    pipe_direction_by_tile: dict[tuple[int, int], int] = {}
    actions: list[PlanAction] = []
    action_ids_by_route: dict[str, tuple[str, ...]] = {}
    priority = {
        fluid: index
        for index, fluid in enumerate(fluid_priority)
    }
    ordered_routes = sorted(
        routes,
        key=lambda value: (
            priority.get(value.fluid, len(priority))
            if priority
            else 0,
            abs(_tile(value.source)[0] - _tile(value.target)[0])
            + abs(_tile(value.source)[1] - _tile(value.target)[1]),
            value.fluid,
            _tile(value.source),
            _tile(value.target),
            value.id,
        ),
    )
    port_fluid_by_tile: dict[tuple[int, int], str] = {}
    for route in ordered_routes:
        for tile in (
            _tile(position)
            for position in (
                route.source,
                route.target,
                *route.source_clearance,
                *route.target_clearance,
            )
        ):
            existing = port_fluid_by_tile.get(tile)
            if existing is not None and existing != route.fluid:
                raise ValueError(
                    f"fluid port {tile[0]},{tile[1]} is assigned to both "
                    f"{existing} and {route.fluid}"
                )
            port_fluid_by_tile[tile] = route.fluid
    for tile, fluid in port_fluid_by_tile.items():
        for other, other_fluid in port_fluid_by_tile.items():
            if fluid != other_fluid and (
                abs(tile[0] - other[0]) + abs(tile[1] - other[1]) <= 1
            ):
                raise ValueError(
                    f"{fluid} port {tile[0]},{tile[1]} touches "
                    f"{other_fluid} port {other[0]},{other[1]}"
                )

    for route in ordered_routes:
        if not route.id or not route.fluid:
            raise ValueError("fluid routes require nonempty IDs and fluid names")
        declared_start = _tile(route.source)
        target = _tile(route.target)
        start = declared_start
        source_clearance = route.source_clearance
        source_dependency = route.source_dependency
        network_starts = [
            tile
            for tile, fluid in pipe_fluid_by_tile.items()
            if grow_from_existing_network
            and fluid == route.fluid
            and pipe_entity_by_tile.get(tile) == "pipe"
            and any(
                (
                    (tile[0] + dx, tile[1] + dy) not in occupied
                    or (tile[0] + dx, tile[1] + dy) == target
                )
                for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0))
            )
        ]
        network_starts.sort(
            key=lambda tile: (
                abs(tile[0] - target[0]) + abs(tile[1] - target[1]),
                tile[1],
                tile[0],
            )
        )
        incompatible = {
            (tile[0] + dx, tile[1] + dy)
            for tile, fluid in pipe_fluid_by_tile.items()
            if fluid != route.fluid
            for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))
        }
        incompatible.update(
            (tile[0] + dx, tile[1] + dy)
            for tile, fluid in port_fluid_by_tile.items()
            if fluid != route.fluid
            for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))
        )
        if start in incompatible or target in incompatible:
            raise ValueError(
                f"{route.fluid} port for {route.id} touches an incompatible "
                "planned fluid network"
            )
        target_leg = [
            target,
            *(_tile(position) for position in route.target_clearance),
        ]
        existing_underground_tiles = {
            tile
            for tile, entity_name in pipe_entity_by_tile.items()
            if entity_name == "pipe-to-ground"
        }
        declared_distance = abs(declared_start[0] - target[0]) + abs(
            declared_start[1] - target[1]
        )
        for network_start in network_starts[:64]:
            network_distance = abs(network_start[0] - target[0]) + abs(
                network_start[1] - target[1]
            )
            if network_distance >= declared_distance:
                continue
            forced_candidate = {network_start, *target_leg}
            candidate_blocked = (
                occupied
                | incompatible
                | existing_underground_tiles
            ) - forced_candidate
            if not _bounded_path(
                Position(network_start[0] + 0.5, network_start[1] + 0.5),
                Position(target_leg[-1][0] + 0.5, target_leg[-1][1] + 0.5),
                candidate_blocked,
                2000,
            ):
                continue
            start = network_start
            source_clearance = ()
            source_dependency = pipe_action_by_tile[network_start]
            break
        source_leg = [
            start,
            *(_tile(position) for position in source_clearance),
        ]
        for leg in (source_leg, target_leg):
            for left, right in zip(leg, leg[1:]):
                if abs(left[0] - right[0]) + abs(left[1] - right[1]) != 1:
                    raise ValueError(
                        f"fluid route {route.id} has non-adjacent port clearance"
                    )
        main_start = source_leg[-1]
        main_target = target_leg[-1]
        forced_tiles = set(source_leg) | set(target_leg)
        path_blocked = (
            occupied
            | incompatible
            | existing_underground_tiles
        ) - forced_tiles
        surface_path_blocked = set(path_blocked)
        path: list[Position] = []
        underground_edges: set[
            tuple[tuple[int, int], tuple[int, int]]
        ] = set()
        underground_direction_by_tile: dict[
            tuple[int, int],
            int,
        ] = {}
        geometry_conflicts: set[tuple[int, int]] = set()
        for _ in range(9):
            path, underground_edges = _bounded_pipe_path(
                Position(main_start[0] + 0.5, main_start[1] + 0.5),
                Position(main_target[0] + 0.5, main_target[1] + 0.5),
                path_blocked,
                crossing_tiles - incompatible - forced_tiles,
                2000,
                max_underground_distance=max_underground_distance,
                underground_mouth_blocked={
                    tile
                    for tile, entity_name in pipe_entity_by_tile.items()
                    if entity_name != "pipe-to-ground"
                },
            )
            if not path:
                break
            underground_direction_by_tile = {}
            geometry_conflicts = set()
            for left, right in sorted(underground_edges):
                for tile, direction in (
                    (left, _direction_between(right, left)),
                    (right, _direction_between(left, right)),
                ):
                    existing_direction = (
                        underground_direction_by_tile.get(tile)
                    )
                    if (
                        existing_direction is not None
                        and existing_direction != direction
                    ):
                        geometry_conflicts.add(tile)
                    underground_direction_by_tile[tile] = direction
            for tile, direction in underground_direction_by_tile.items():
                if tile not in pipe_fluid_by_tile:
                    continue
                if (
                    pipe_entity_by_tile.get(tile) != "pipe-to-ground"
                    or pipe_direction_by_tile.get(tile) != direction
                ):
                    geometry_conflicts.add(tile)
            candidate_tiles = [
                *source_leg[:-1],
                *(_tile(position) for position in path),
                *reversed(target_leg[:-1]),
            ]
            for tile in candidate_tiles:
                if tile not in pipe_fluid_by_tile:
                    continue
                expected_entity = (
                    "pipe-to-ground"
                    if tile in underground_direction_by_tile
                    else "pipe"
                )
                expected_direction = underground_direction_by_tile.get(
                    tile,
                    int(Direction.NORTH),
                )
                if (
                    pipe_entity_by_tile.get(tile) != expected_entity
                    or pipe_direction_by_tile.get(tile)
                    != expected_direction
                ):
                    geometry_conflicts.add(tile)
            for index, tile in enumerate(candidate_tiles):
                entity_name = (
                    "pipe-to-ground"
                    if tile in underground_direction_by_tile
                    else pipe_entity_by_tile.get(tile, "pipe")
                )
                if entity_name != "pipe-to-ground":
                    continue
                direction = underground_direction_by_tile.get(
                    tile,
                    pipe_direction_by_tile.get(
                        tile,
                        int(Direction.NORTH),
                    ),
                )
                offset = _belt_direction_offset(direction)
                if offset is None:
                    geometry_conflicts.add(tile)
                    continue
                surface_neighbor = (
                    tile[0] + offset[0],
                    tile[1] + offset[1],
                )
                for neighbor_index in (index - 1, index + 1):
                    if not 0 <= neighbor_index < len(candidate_tiles):
                        continue
                    neighbor = candidate_tiles[neighbor_index]
                    if (
                        abs(neighbor[0] - tile[0])
                        + abs(neighbor[1] - tile[1])
                        == 1
                        and neighbor != surface_neighbor
                    ):
                        geometry_conflicts.add(tile)
            if not geometry_conflicts:
                break
            path_blocked.update(geometry_conflicts)
        if not path:
            path = _bounded_path(
                Position(main_start[0] + 0.5, main_start[1] + 0.5),
                Position(main_target[0] + 0.5, main_target[1] + 0.5),
                surface_path_blocked,
                2000,
            )
            underground_edges = set()
            underground_direction_by_tile = {}
            geometry_conflicts = set()
        if path and geometry_conflicts:
            raise ValueError(
                f"fluid route {route.id} has no reusable underground "
                "endpoint geometry"
            )
        if not path:
            neighbor_state = {
                f"{start[0] + dx},{start[1] + dy}": {
                    "occupied": (start[0] + dx, start[1] + dy) in occupied,
                    "incompatible": (
                        start[0] + dx,
                        start[1] + dy,
                    )
                    in incompatible,
                }
                for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0))
            }
            target_neighbor_state = {
                f"{target[0] + dx},{target[1] + dy}": {
                    "occupied": (target[0] + dx, target[1] + dy) in occupied,
                    "incompatible": (
                        target[0] + dx,
                        target[1] + dy,
                    )
                    in incompatible,
                }
                for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0))
            }
            direct_blockers: list[
                tuple[tuple[int, int], bool, bool]
            ] = []
            if main_start[0] == main_target[0]:
                direct_tiles = (
                    (main_start[0], y)
                    for y in range(
                        min(main_start[1], main_target[1]),
                        max(main_start[1], main_target[1]) + 1,
                    )
                )
            elif main_start[1] == main_target[1]:
                direct_tiles = (
                    (x, main_start[1])
                    for x in range(
                        min(main_start[0], main_target[0]),
                        max(main_start[0], main_target[0]) + 1,
                    )
                )
            else:
                direct_tiles = ()
            for tile in direct_tiles:
                if tile in path_blocked:
                    direct_blockers.append(
                        (tile, tile in occupied, tile in incompatible)
                    )
            raise ValueError(
                f"could not route {route.fluid} pipe {route.id} "
                f"from {main_start} to {main_target}; "
                f"source neighbors={neighbor_state}; "
                f"target neighbors={target_neighbor_state}; "
                f"direct blockers={direct_blockers[:32]}"
            )
        path_tiles = [
            *source_leg[:-1],
            *(_tile(position) for position in path),
            *reversed(target_leg[:-1]),
        ]
        path_tiles = [
            tile
            for index, tile in enumerate(path_tiles)
            if index == 0 or tile != path_tiles[index - 1]
        ]
        route_goal = target
        route_goal_position = Position(
            route_goal[0] + 0.5,
            route_goal[1] + 0.5,
        )
        route_distance = sum(
            abs(left[0] - right[0]) + abs(left[1] - right[1])
            for left, right in zip(path_tiles, path_tiles[1:])
        ) + 1
        if route_distance > _maximum_fluid_route_tiles(
            route.source,
            route_goal_position,
        ):
            route_bounds = [
                (
                    tile,
                    tile in occupied,
                    tile in incompatible,
                )
                for tile in (
                    (x, y)
                    for x in range(
                        min(main_start[0], main_target[0]),
                        max(main_start[0], main_target[0]) + 1,
                    )
                    for y in range(
                        min(main_start[1], main_target[1]),
                        max(main_start[1], main_target[1]) + 1,
                    )
                )
                if tile in occupied or tile in incompatible
            ][:24]
            raise ValueError(
                f"fluid route {route.id} uses {len(path_tiles)} pipes for a "
                f"{route_distance} routed tiles, a disproportionately long "
                f"detour from {start} to "
                f"{route_goal} (limit "
                f"{_maximum_fluid_route_tiles(route.source, route_goal_position)}); "
                f"first direct-bounds blockers={route_bounds}"
            )

        route_actions: list[str] = []
        previous = source_dependency
        for tile in path_tiles:
            position = Position(tile[0] + 0.5, tile[1] + 0.5)
            entity_name = (
                "pipe-to-ground"
                if tile in underground_direction_by_tile
                else "pipe"
            )
            entity_direction = underground_direction_by_tile.get(
                tile,
                int(Direction.NORTH),
            )
            existing_fluid = pipe_fluid_by_tile.get(tile)
            if existing_fluid is not None:
                if existing_fluid != route.fluid:
                    raise ValueError(
                        f"pipe tile {tile[0]},{tile[1]} mixes "
                        f"{existing_fluid} with {route.fluid}"
                    )
                if (
                    pipe_entity_by_tile.get(tile) != entity_name
                    or pipe_direction_by_tile.get(tile)
                    != entity_direction
                ):
                    raise ValueError(
                        f"fluid route {route.id} reuses {tile[0]},{tile[1]} "
                        "with incompatible underground geometry"
                    )
                previous = pipe_action_by_tile[tile]
                route_actions.append(previous)
                continue
            action_id = (
                f"{action_id_prefix}-{len(actions):04d}-{route.fluid}"
            )
            dependencies = tuple(
                dict.fromkeys(
                    value
                    for value in (
                        previous,
                        route.target_dependency,
                    )
                    if value
                )
            )
            actions.append(
                PlanAction(
                    id=action_id,
                    type="build",
                    description=(
                        f"Build dedicated {route.fluid} {entity_name}."
                    ),
                    payload={
                        "entity": entity_name,
                        "item": entity_name,
                        "position": position.to_dict(),
                        "direction": entity_direction,
                        "owner_player": owner_player,
                        "fluid": route.fluid,
                        "flow_id": route.id,
                        "block_id": route.block_id,
                    },
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    depends_on=dependencies,
                    idempotency_key=(
                        f"{idempotency_prefix}:{route.id}:{tile[0]}:{tile[1]}"
                    ),
                )
            )
            pipe_fluid_by_tile[tile] = route.fluid
            pipe_action_by_tile[tile] = action_id
            pipe_entity_by_tile[tile] = entity_name
            pipe_direction_by_tile[tile] = entity_direction
            route_actions.append(action_id)
            previous = action_id
        _validate_fluid_route_connectivity(
            route.id,
            route_actions,
            actions,
            max_underground_distance=max_underground_distance,
        )
        action_ids_by_route[route.id] = tuple(route_actions)

    if compact_straight_runs:
        actions, action_ids_by_route = _compact_fluid_pipe_actions(
            actions,
            action_ids_by_route,
            max_underground_distance=max_underground_distance,
        )
        for route_id, route_action_ids in action_ids_by_route.items():
            _validate_fluid_route_connectivity(
                route_id,
                route_action_ids,
                actions,
                max_underground_distance=max_underground_distance,
            )
    return tuple(actions), action_ids_by_route


def _compact_fluid_pipe_actions(
    actions: Iterable[PlanAction],
    action_ids_by_route: dict[str, tuple[str, ...]],
    *,
    max_underground_distance: int,
) -> tuple[list[PlanAction], dict[str, tuple[str, ...]]]:
    action_list = list(actions)
    action_by_id = {action.id: action for action in action_list}
    tile_by_id = {
        action.id: _tile(Position.from_dict(action.payload["position"]))
        for action in action_list
    }
    normal_id_by_fluid_tile = {
        (
            str(action.payload.get("fluid", "")),
            tile_by_id[action.id],
        ): action.id
        for action in action_list
        if str(action.payload.get("entity", "")) == "pipe"
    }
    route_usage: Counter[str] = Counter()
    protected: set[str] = set()
    for route_ids in action_ids_by_route.values():
        unique_ids = tuple(dict.fromkeys(route_ids))
        route_usage.update(unique_ids)
        if unique_ids:
            protected.update((unique_ids[0], unique_ids[-1]))

    neighbors_by_id: dict[str, tuple[str, ...]] = {}
    for action in action_list:
        if str(action.payload.get("entity", "")) != "pipe":
            protected.add(action.id)
            continue
        tile = tile_by_id[action.id]
        fluid = str(action.payload.get("fluid", ""))
        neighbors = tuple(
            normal_id_by_fluid_tile[(fluid, neighbor)]
            for neighbor in (
                (tile[0] + 1, tile[1]),
                (tile[0], tile[1] + 1),
                (tile[0], tile[1] - 1),
                (tile[0] - 1, tile[1]),
            )
            if (fluid, neighbor) in normal_id_by_fluid_tile
        )
        neighbors_by_id[action.id] = neighbors
        if len(neighbors) != 2 or route_usage[action.id] > 1:
            protected.add(action.id)
            continue
        left = tile_by_id[neighbors[0]]
        right = tile_by_id[neighbors[1]]
        if left[0] != right[0] and left[1] != right[1]:
            protected.add(action.id)

    removed: set[str] = set()
    converted_directions: dict[str, int] = {}
    visited_edges: set[tuple[str, str]] = set()
    for start_id in sorted(protected):
        if start_id not in neighbors_by_id:
            continue
        for neighbor_id in neighbors_by_id[start_id]:
            first_edge = tuple(sorted((start_id, neighbor_id)))
            if first_edge in visited_edges:
                continue
            chain = [start_id, neighbor_id]
            visited_edges.add(first_edge)
            previous_id = start_id
            current_id = neighbor_id
            while current_id not in protected:
                candidates = [
                    value
                    for value in neighbors_by_id.get(current_id, ())
                    if value != previous_id
                ]
                if len(candidates) != 1:
                    break
                next_id = candidates[0]
                visited_edges.add(tuple(sorted((current_id, next_id))))
                chain.append(next_id)
                previous_id, current_id = current_id, next_id
            if chain[-1] not in protected or len(chain) < 4:
                continue
            left_index = 1
            final_interior = len(chain) - 2
            while left_index + 2 <= final_interior:
                right_index = min(
                    left_index + max_underground_distance,
                    final_interior,
                )
                if right_index - left_index < 2:
                    break
                left_id = chain[left_index]
                right_id = chain[right_index]
                converted_directions[left_id] = _direction_between(
                    tile_by_id[left_id],
                    tile_by_id[chain[left_index - 1]],
                )
                converted_directions[right_id] = _direction_between(
                    tile_by_id[right_id],
                    tile_by_id[chain[right_index + 1]],
                )
                removed.update(chain[left_index + 1 : right_index])
                left_index = right_index + 2

    def expanded_dependencies(
        action_id: str,
        visiting: frozenset[str] = frozenset(),
    ) -> tuple[str, ...]:
        if action_id not in removed:
            return (action_id,)
        if action_id in visiting:
            raise ValueError("fluid compaction found a dependency cycle")
        action = action_by_id[action_id]
        expanded: list[str] = []
        for dependency in action.depends_on:
            expanded.extend(
                expanded_dependencies(
                    dependency,
                    visiting | {action_id},
                )
            )
        return tuple(dict.fromkeys(expanded))

    compacted: list[PlanAction] = []
    for action in action_list:
        if action.id in removed:
            continue
        dependencies = tuple(
            dict.fromkeys(
                expanded
                for dependency in action.depends_on
                for expanded in expanded_dependencies(dependency)
            )
        )
        direction = converted_directions.get(action.id)
        if direction is None:
            compacted.append(replace(action, depends_on=dependencies))
            continue
        payload = dict(action.payload)
        payload["entity"] = "pipe-to-ground"
        payload["item"] = "pipe-to-ground"
        payload["direction"] = direction
        compacted.append(
            replace(
                action,
                description=(
                    f"Build dedicated {payload.get('fluid', '')} "
                    "pipe-to-ground."
                ),
                payload=payload,
                depends_on=dependencies,
            )
        )

    compacted_routes: dict[str, tuple[str, ...]] = {}
    for route_id, route_ids in action_ids_by_route.items():
        retained: list[str] = []
        for action_id in route_ids:
            if action_id in removed:
                continue
            if not retained or retained[-1] != action_id:
                retained.append(action_id)
        compacted_routes[route_id] = tuple(retained)
    return compacted, compacted_routes


def _validate_fluid_route_connectivity(
    route_id: str,
    action_ids: Iterable[str],
    actions: Iterable[PlanAction],
    *,
    max_underground_distance: int,
) -> None:
    action_by_id = {action.id: action for action in actions}
    route_actions = [action_by_id[action_id] for action_id in action_ids]
    for left, right in zip(route_actions, route_actions[1:]):
        left_position = _tile(
            Position.from_dict(left.payload["position"])
        )
        right_position = _tile(
            Position.from_dict(right.payload["position"])
        )
        delta_x = right_position[0] - left_position[0]
        delta_y = right_position[1] - left_position[1]
        distance = abs(delta_x) + abs(delta_y)
        left_entity = str(left.payload.get("entity", ""))
        right_entity = str(right.payload.get("entity", ""))
        if distance == 1:
            for action, position, other_position in (
                (left, left_position, right_position),
                (right, right_position, left_position),
            ):
                if action.payload.get("entity") != "pipe-to-ground":
                    continue
                offset = _belt_direction_offset(
                    int(action.payload.get("direction", Direction.NORTH))
                )
                if (
                    offset is None
                    or (
                        position[0] + offset[0],
                        position[1] + offset[1],
                    )
                    != other_position
                ):
                    raise ValueError(
                        f"fluid route {route_id} connects "
                        f"{action.id} from the closed side"
                    )
            continue
        if (
            distance < 2
            or distance > max_underground_distance
            or left_entity != "pipe-to-ground"
            or right_entity != "pipe-to-ground"
            or (delta_x != 0 and delta_y != 0)
        ):
            raise ValueError(
                f"fluid route {route_id} has disconnected actions "
                f"{left.id} and {right.id}"
            )
        expected_left = _direction_between(
            right_position,
            left_position,
        )
        expected_right = _direction_between(
            left_position,
            right_position,
        )
        if (
            int(left.payload.get("direction", -1)) != expected_left
            or int(right.payload.get("direction", -1)) != expected_right
        ):
            raise ValueError(
                f"fluid route {route_id} has misoriented underground pair "
                f"{left.id} and {right.id}"
            )


@dataclass(frozen=True)
class ResourceSpec:
    name: str
    mining_time: float
    products: tuple[RecipeProduct, ...]
    category: str = "basic-solid"
    required_fluid: str = ""
    fluid_amount: float = 0.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ResourceSpec":
        return cls(
            name=str(data["name"]),
            mining_time=max(0.001, float(data.get("mining_time", 1))),
            products=tuple(
                RecipeProduct(
                    name=str(value.get("name", "")),
                    amount=float(
                        value.get("amount", value.get("amount_min", 1))
                    ),
                    type=str(value.get("type", "item")),
                    probability=float(value.get("probability", 1)),
                    fluidbox_index=int(value.get("fluidbox_index", 0) or 0),
                )
                for value in data.get("products", [])
                if value.get("name")
            ),
            category=str(data.get("category", "basic-solid")),
            required_fluid=str(data.get("required_fluid", "")),
            fluid_amount=max(0.0, float(data.get("fluid_amount", 0) or 0)),
        )


@dataclass
class PrototypeCatalog:
    recipes: dict[str, RecipeSpec] = field(default_factory=dict)
    machines: dict[str, MachineSpec] = field(default_factory=dict)
    items: dict[str, ItemSpec] = field(default_factory=dict)
    entities: dict[str, EntitySpec] = field(default_factory=dict)
    resources: dict[str, ResourceSpec] = field(default_factory=dict)
    strict_machines: bool = False
    strict_entities: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "PrototypeCatalog":
        data = data or {}
        recipes = {
            recipe.name: recipe
            for recipe in (RecipeSpec.from_dict(item) for item in data.get("recipes", []))
        }
        machines = {
            machine.name: machine
            for machine in (MachineSpec.from_dict(item) for item in data.get("machines", []))
        }
        items = {
            item.name: item
            for item in (ItemSpec.from_dict(value) for value in data.get("items", []))
        }
        entities = {
            entity.name: entity
            for entity in (EntitySpec.from_dict(value) for value in data.get("entities", []))
        }
        resources = {
            resource.name: resource
            for resource in (
                ResourceSpec.from_dict(value)
                for value in data.get("resources", [])
            )
        }
        catalog = cls(
            recipes=recipes,
            machines=machines,
            items=items,
            entities=entities,
            resources=resources,
            strict_machines=bool(data.get("machines")),
            strict_entities=bool(data.get("entities")),
        )
        if not catalog.strict_machines:
            catalog._add_fallbacks()
        return catalog

    def recipe_for_product(self, product: str) -> RecipeSpec | None:
        candidates = [
            recipe
            for recipe in self.recipes.values()
            if recipe.enabled and any(item.name == product for item in recipe.products)
        ]
        candidates.sort(key=lambda recipe: (recipe.name != product, recipe.energy, recipe.name))
        return candidates[0] if candidates else None

    def machines_for_category(
        self,
        category: str,
        surface: str,
    ) -> tuple[MachineSpec, ...]:
        candidates = [
            machine
            for machine in self.machines.values()
            if machine.available and machine.name != "character" and category in machine.categories
        ]
        if "platform" in surface:
            platform_candidates = [machine for machine in candidates if "space" in machine.name or "crusher" in machine.name]
            if platform_candidates:
                candidates = platform_candidates
        candidates.sort(key=lambda machine: machine.name)
        if candidates:
            return tuple(candidates)
        if self.strict_machines:
            raise ValueError(f"no currently available machine can craft category {category}")
        return (
            MachineSpec(
                "assembling-machine-2",
                "assembling-machine-2",
                0.75,
                (category,),
            ),
        )

    def machine_for_category(self, category: str, surface: str) -> MachineSpec:
        candidates = list(self.machines_for_category(category, surface))
        candidates.sort(key=lambda machine: (-machine.crafting_speed, machine.energy_usage_kw, machine.name))
        return candidates[0]

    def _add_fallbacks(self) -> None:
        fallback_machines = [
            MachineSpec("assembling-machine-2", "assembling-machine-2", 0.75, ("crafting", "advanced-crafting")),
            MachineSpec("electric-furnace", "electric-furnace", 2.0, ("smelting",), 3, 3, 180),
            MachineSpec("chemical-plant", "chemical-plant", 1.0, ("chemistry",), 3, 3, 210),
            MachineSpec("biochamber", "biochamber", 2.0, ("organic", "organic-or-assembling"), 5, 5, 500),
            MachineSpec("crusher", "crusher", 1.0, ("crushing",), 4, 4, 500),
        ]
        for machine in fallback_machines:
            self.machines.setdefault(machine.name, machine)

    def stack_size(self, item: str) -> int:
        return self.items.get(item, ItemSpec(item)).stack_size


class MissingInputError(ValueError):
    def __init__(
        self,
        requirements: dict[str, float],
        diagnostics: dict[str, dict[str, float]] | None = None,
    ):
        self.requirements = requirements
        self.diagnostics = diagnostics or {
            name: {
                "required": rate,
                "declared": 0.0,
                "usable": 0.0,
                "missing": rate,
            }
            for name, rate in requirements.items()
        }
        detail = ", ".join(
            (
                f"{name}: required {values['required']:g}, "
                f"declared {values['declared']:g}, usable {values['usable']:g}, "
                f"missing {values['missing']:g}/min"
            )
            for name, values in sorted(self.diagnostics.items())
            if values["missing"] > 0
        )
        super().__init__(f"registered input endpoints are required for {detail}")


class LayoutTopologyError(ValueError):
    """A placement-relative layout error that no anchor or route seed can fix."""


@dataclass(frozen=True)
class ProductionNode:
    recipe: RecipeSpec
    machine: MachineSpec
    crafts_per_minute: float
    machine_count: int


@dataclass(frozen=True)
class BeltRouteStep:
    position: Position
    entity: str = "transport-belt"
    belt_to_ground_type: str = ""
    direction: int | None = None


@dataclass(frozen=True)
class UndergroundRoute:
    steps: tuple[BeltRouteStep, ...]


def emit_belt_route_steps(
    route: Iterable[BeltRouteStep],
    emit: Callable[
        [BeltRouteStep, int, tuple[str, ...]],
        str,
    ],
    *,
    initial_dependency: str = "",
) -> tuple[str, ...]:
    """Emit a deterministic surface/underground belt action chain."""
    steps = tuple(route)
    action_ids: list[str] = []
    previous_action = initial_dependency
    for index, step in enumerate(steps):
        direction = step.direction
        if direction is None and index + 1 < len(steps):
            direction = _direction_between(
                _tile(step.position),
                _tile(steps[index + 1].position),
            )
        if direction is None and index > 0:
            direction = _direction_between(
                _tile(steps[index - 1].position),
                _tile(step.position),
            )
        if direction is None:
            direction = Direction.EAST
        dependencies = (
            (previous_action,) if previous_action else ()
        )
        previous_action = emit(step, int(direction), dependencies)
        action_ids.append(previous_action)
    return tuple(action_ids)


class ProceduralPlanner:
    def __init__(self, catalog: PrototypeCatalog | None = None):
        self.catalog = catalog or PrototypeCatalog.from_dict(None)

    def plan(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog | None = None,
        revision: int = 1,
    ) -> PlanRevision:
        active_catalog = catalog or self.catalog
        target_item = goal.target_item or _infer_target_item(goal.text)
        target_rate = goal.target_rate or _infer_target_rate(goal.text) or 60.0
        anchor = _select_anchor(goal, snapshot)
        if goal.surface == "nauvis":
            connected = self._connected_solid_item_plan(
                goal,
                snapshot,
                active_catalog,
                [],
                anchor,
                revision,
                target_rate,
            )
            if connected is not None:
                return connected

        nodes = self._production_graph(active_catalog, target_item, target_rate, goal.surface)
        if not nodes:
            return self._fallback_plan(goal, anchor, revision, target_item, target_rate)

        placements = self._layout_nodes(nodes, anchor, goal.surface)
        actions, previews, required_items = self._actions_for_layout(goal, placements)
        estimated_power = sum(node.machine_count * node.machine.energy_usage_kw for node in nodes)
        risks = self._assess_risk(goal, placements, estimated_power)
        title = goal.title or f"Produce {target_item}"
        summary = (
            f"Procedural {goal.surface} layout for {target_rate:g} {target_item} per minute "
            f"using {sum(node.machine_count for node in nodes)} production machines."
        )
        return PlanRevision(
            plan_id=f"fc-plan-{goal.created_event_id or goal.id}",
            revision=revision,
            goal=GoalSpec(
                **{
                    **goal.to_dict(),
                    "target_item": target_item,
                    "target_rate": target_rate,
                }
            ),
            title=title,
            summary=summary,
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required_items),
            acceptance_criteria=(
                f"All planned entities for {target_item} exist.",
                f"Configured production target is {target_rate:g} per minute.",
                "The plan area has no unresolved placement conflicts.",
            ),
            risk=risks,
            anchor=anchor,
            expected_metrics={target_item: target_rate, "estimated_power_kw": estimated_power},
        )

    def _connected_solid_item_plan(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        nodes: list[ProductionNode],
        anchor: Position,
        revision: int,
        target_rate: float,
    ) -> PlanRevision | None:
        target_item = goal.target_item or _infer_target_item(goal.text)
        endpoints = tuple(
            sorted(
                (
                    endpoint
                    for value in snapshot.input_endpoints
                    for endpoint in (
                        value
                        if isinstance(value, InputEndpoint)
                        else InputEndpoint.from_dict(value),
                    )
                    if endpoint.force == goal.force
                    and endpoint.surface == goal.surface
                    and endpoint.item != target_item
                ),
                key=lambda endpoint: (
                    endpoint.item,
                    endpoint.position.x,
                    endpoint.position.y,
                    endpoint.id,
                ),
            )
        )
        if not endpoints and not goal.constraints.get("require_input_endpoints"):
            return None
        terminals = {endpoint.item for endpoint in endpoints}
        requirements = self._external_requirements(
            catalog,
            target_item,
            target_rate,
            terminal_items=terminals,
        )
        allocations = self._allocate_inputs(endpoints, requirements)

        nodes = self._production_graph(
            catalog,
            target_item,
            target_rate,
            goal.surface,
            terminal_items=terminals,
        )
        return self._connected_general_solid_plan(
            goal,
            snapshot,
            catalog,
            anchor,
            revision,
            target_item,
            target_rate,
            endpoints,
            allocations,
            nodes,
        )

    @staticmethod
    def _allocate_inputs(
        endpoints: tuple[InputEndpoint, ...],
        requirements: dict[str, float],
    ) -> tuple[InputAllocation, ...]:
        allocations: list[InputAllocation] = []
        diagnostics: dict[str, dict[str, float]] = {}
        missing: dict[str, float] = {}
        for item, required in sorted(requirements.items()):
            matching = sorted(
                (endpoint for endpoint in endpoints if endpoint.item == item),
                key=lambda endpoint: (
                    endpoint.available_rate
                    < min(120.0, max(0.0, endpoint.rate_per_minute)) - 1e-6,
                    endpoint.position.y,
                    endpoint.position.x,
                    endpoint.id,
                ),
            )
            declared = sum(max(0.0, endpoint.rate_per_minute) for endpoint in matching)
            usable = sum(
                endpoint.available_rate
                for endpoint in matching
            )
            remaining = required
            for endpoint in matching:
                endpoint_usable = endpoint.available_rate
                allocated = min(endpoint_usable, max(0.0, remaining))
                allocations.append(
                    InputAllocation(
                        endpoint.id,
                        item,
                        endpoint.rate_per_minute,
                        endpoint_usable,
                        allocated,
                    )
                )
                remaining -= allocated
            diagnostics[item] = {
                "required": required,
                "declared": declared,
                "usable": usable,
                "missing": max(0.0, remaining),
            }
            if remaining > 1e-6:
                missing[item] = required
        if missing:
            raise MissingInputError(missing, diagnostics)
        return tuple(allocations)

    @staticmethod
    def _metadata_blocks(
        nodes: list[ProductionNode],
        actions: tuple[PlanAction, ...],
        fallback_anchor: Position,
        target_item: str,
        target_rate: float,
    ) -> tuple[ProductionBlock, ...]:
        node_by_product = {
            product.name: node
            for node in nodes
            for product in node.recipe.products
        }
        depths: dict[str, int] = {}

        def depth(node: ProductionNode, path: frozenset[str] = frozenset()) -> int:
            if node.recipe.name in depths:
                return depths[node.recipe.name]
            if node.recipe.name in path:
                raise ValueError(f"cyclic recipe dependency at {node.recipe.name}")
            upstream = [
                node_by_product[ingredient.name]
                for ingredient in node.recipe.ingredients
                if ingredient.name in node_by_product
            ]
            value = 0 if not upstream else 1 + max(
                depth(item, path | {node.recipe.name}) for item in upstream
            )
            depths[node.recipe.name] = value
            return value

        machine_actions: dict[str, list[PlanAction]] = defaultdict(list)
        for action in actions:
            recipe = str(action.payload.get("recipe", ""))
            if recipe:
                machine_actions[recipe].append(action)

        pending: list[tuple[ProductionNode, int, Position]] = []
        for node in nodes:
            matching = machine_actions.get(node.recipe.name, [])
            anchor = (
                Position.from_dict(matching[0].payload.get("position"))
                if matching
                else fallback_anchor
            )
            pending.append((node, depth(node), anchor))
        pending.sort(key=lambda value: (value[1], value[0].recipe.name))

        block_ids = {
            node.recipe.name: f"block-{graph_depth:02d}-{node.recipe.name}"
            for node, graph_depth, _ in pending
        }
        positions_by_block: dict[str, list[Position]] = defaultdict(list)
        action_ids_by_block: dict[str, list[str]] = defaultdict(list)
        for action in actions:
            position = Position.from_dict(action.payload.get("position"))
            nearest = min(
                pending,
                key=lambda value: (
                    _distance(position, value[2]),
                    block_ids[value[0].recipe.name],
                ),
            )
            block_id = block_ids[nearest[0].recipe.name]
            positions_by_block[block_id].append(position)
            action_ids_by_block[block_id].append(action.id)

        blocks: list[ProductionBlock] = []
        for node, graph_depth, anchor in pending:
            block_id = block_ids[node.recipe.name]
            input_rates = {
                ingredient.name: node.crafts_per_minute * ingredient.amount
                for ingredient in node.recipe.ingredients
            }
            output_rates = {
                product.name: node.crafts_per_minute * product.amount
                for product in node.recipe.products
            }
            ports = tuple(
                {
                    "id": f"{block_id}-port-{index + 1}",
                    "item": ingredient.name,
                    "rate_per_minute": input_rates[ingredient.name],
                    "kind": (
                        "north-near"
                        if index == 0
                        else "north-far"
                        if index == 1
                        else "south"
                    ),
                }
                for index, ingredient in enumerate(
                    sorted(
                        node.recipe.ingredients,
                        key=lambda item: (
                            -input_rates[item.name],
                            item.name,
                        ),
                    )
                )
            )
            positions = positions_by_block.get(block_id) or [anchor]
            blocks.append(
                ProductionBlock(
                    block_id,
                    node.recipe.name,
                    node.machine.name,
                    node.machine_count,
                    graph_depth,
                    anchor,
                    input_rates,
                    output_rates,
                    ports,
                    tuple(action_ids_by_block.get(block_id, [])),
                    {
                        "left_top_x": min(item.x for item in positions) - 1,
                        "left_top_y": min(item.y for item in positions) - 1,
                        "right_bottom_x": max(item.x for item in positions) + 1,
                        "right_bottom_y": max(item.y for item in positions) + 1,
                    },
                )
            )
        return tuple(blocks)

    @staticmethod
    def _metadata_flows(
        nodes: list[ProductionNode],
        blocks: tuple[ProductionBlock, ...],
        endpoints: tuple[InputEndpoint, ...],
    ) -> tuple[MaterialFlow, ...]:
        block_by_recipe = {block.recipe: block for block in blocks}
        source_by_item = {
            product.name: block_by_recipe[node.recipe.name]
            for node in nodes
            for product in node.recipe.products
            if node.recipe.name in block_by_recipe
        }
        endpoint_by_item = {
            endpoint.item: endpoint
            for endpoint in sorted(
                endpoints,
                key=lambda item: (
                    item.item,
                    item.position.x,
                    item.position.y,
                    item.id,
                ),
            )
        }
        flows: list[MaterialFlow] = []
        for node in nodes:
            target = block_by_recipe[node.recipe.name]
            ports = {str(port["item"]): str(port["id"]) for port in target.port_assignments}
            for ingredient in sorted(node.recipe.ingredients, key=lambda item: item.name):
                source_block = source_by_item.get(ingredient.name)
                source_endpoint = endpoint_by_item.get(ingredient.name)
                flows.append(
                    MaterialFlow(
                        id=f"flow-{len(flows) + 1:03d}-{ingredient.name}",
                        item=ingredient.name,
                        rate_per_minute=node.crafts_per_minute * ingredient.amount,
                        source_endpoint_id=source_endpoint.id if source_endpoint else "",
                        source_block_id=source_block.id if source_block else "",
                        target_block_id=target.id,
                        ingredient_port_id=ports[ingredient.name],
                    )
                )
        flows.sort(
            key=lambda flow: (
                0 if flow.source_block_id else 1,
                next(
                    block.graph_depth
                    for block in blocks
                    if block.id == flow.target_block_id
                ),
                flow.item,
                flow.source_endpoint_id or flow.source_block_id,
                flow.target_block_id,
            )
        )
        return tuple(replace(flow, id=f"flow-{index + 1:03d}-{flow.item}") for index, flow in enumerate(flows))

    @staticmethod
    def _annotate_actions(
        actions: tuple[PlanAction, ...],
        blocks: tuple[ProductionBlock, ...],
    ) -> tuple[PlanAction, ...]:
        annotated: list[PlanAction] = []
        for action in actions:
            position = Position.from_dict(action.payload.get("position"))
            block = min(
                blocks,
                key=lambda item: (_distance(position, item.anchor), item.id),
            )
            payload = {**action.payload, "block_id": block.id}
            annotated.append(replace(action, payload=payload))
        return tuple(annotated)

    def _connected_red_science_plan(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        nodes: list[ProductionNode],
        anchor: Position,
        revision: int,
        target_rate: float,
    ) -> PlanRevision | None:
        endpoints = [
            endpoint
            for value in snapshot.input_endpoints
            for endpoint in (
                value
                if isinstance(value, InputEndpoint)
                else InputEndpoint.from_dict(value),
            )
            if endpoint.force == goal.force
            and endpoint.surface == goal.surface
        ]
        requirements = self._external_requirements(
            catalog,
            "automation-science-pack",
            target_rate,
            terminal_items={endpoint.item for endpoint in endpoints},
        )
        nodes = self._production_graph(
            catalog,
            "automation-science-pack",
            target_rate,
            goal.surface,
            terminal_items={endpoint.item for endpoint in endpoints},
        )
        selected: dict[str, InputEndpoint] = {}
        missing: dict[str, float] = {}
        for item, rate in sorted(requirements.items()):
            matches = [
                endpoint
                for endpoint in endpoints
                if endpoint.item == item and endpoint.rate_per_minute >= rate
            ]
            matches.sort(key=lambda endpoint: (endpoint.position.x, endpoint.position.y, endpoint.id))
            if matches:
                selected[item] = matches[0]
            else:
                missing[item] = rate
        if missing:
            if goal.constraints.get("require_input_endpoints"):
                raise MissingInputError(missing)
            return None

        power_poles = list((snapshot.site_context or {}).get("power_poles", []))
        if not power_poles:
            if goal.constraints.get("require_input_endpoints"):
                raise ValueError("a reachable existing electric pole is required near the plan site")
            return None
        candidate_offsets = (
            (0, 0),
            (0, 24),
            (0, -24),
            (24, 0),
            (-24, 0),
            (24, 24),
            (-24, 24),
            (24, -24),
            (-24, -24),
        )
        last_layout_error: ValueError | None = None
        selected_anchor = anchor
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required_items: Counter[str] = Counter()
        for offset_x, offset_y in candidate_offsets:
            candidate = anchor.offset(offset_x, offset_y)
            power_poles.sort(
                key=lambda pole: (
                    _distance(candidate, Position.from_dict(pole.get("position"))),
                    str(pole.get("name", "")),
                )
            )
            try:
                fast_inserter = catalog.entities.get("fast-inserter")
                standard_inserter = catalog.entities.get("inserter")
                if fast_inserter is not None and fast_inserter.available:
                    inserter_name = "fast-inserter"
                elif not catalog.strict_entities or (
                    standard_inserter is not None and standard_inserter.available
                ):
                    inserter_name = "inserter"
                else:
                    raise ValueError("no currently placeable inserter is available")
                if catalog.strict_entities:
                    for entity_name in (
                        "transport-belt",
                        "steel-chest",
                        "medium-electric-pole",
                    ):
                        entity = catalog.entities.get(entity_name)
                        if entity is None or not entity.available:
                            raise ValueError(
                                f"{entity_name} is not currently placeable"
                            )
                actions, previews, required_items = self._connected_red_science_actions(
                    goal,
                    nodes,
                    candidate,
                    selected,
                    Position.from_dict(power_poles[0].get("position")),
                    inserter_name,
                )
                selected_anchor = candidate
                break
            except ValueError as exc:
                last_layout_error = exc
        else:
            raise ValueError(
                f"no connected layout candidate could be routed: {last_layout_error}"
            )

        packages = _make_work_packages(actions, catalog, selected_anchor, package_count=2)
        estimated_power = sum(node.machine_count * node.machine.energy_usage_kw for node in nodes)
        verification = VerificationSpec(
            target_item="automation-science-pack",
            target_rate_per_minute=target_rate,
            minimum_rate_per_minute=target_rate * 0.9,
        )
        return PlanRevision(
            plan_id=f"fc-plan-{goal.created_event_id or goal.id}",
            revision=revision,
            goal=GoalSpec(
                **{
                    **goal.to_dict(),
                    "target_item": "automation-science-pack",
                    "target_rate": target_rate,
                }
            ),
            title=goal.title or "Produce automation science",
            summary=(
                f"Connected Nauvis belt layout for {target_rate:g} automation science per minute "
                f"from registered iron and copper inputs using two worker packages."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required_items),
            acceptance_criteria=(
                "All approved entities, recipes, inserters, belts, and power poles exist.",
                f"Measured automation science production remains at or above {target_rate * 0.9:g} per minute.",
                "Both work packages finish without duplicate mutations.",
            ),
            risk=self._assess_risk(goal, [(node, selected_anchor, 0) for node in nodes], estimated_power),
            anchor=selected_anchor,
            expected_metrics={
                "automation-science-pack": target_rate,
                "minimum_automation_science_per_minute": target_rate * 0.9,
                "estimated_power_kw": estimated_power,
            },
            planner_version="nauvis-belt-v2",
            input_endpoints=tuple(selected[name] for name in sorted(selected)),
            work_packages=tuple(packages),
            verification=verification,
        )

    def _connected_general_solid_plan(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        anchor: Position,
        revision: int,
        target_item: str,
        target_rate: float,
        endpoints: tuple[InputEndpoint, ...],
        allocations: tuple[InputAllocation, ...],
        nodes: list[ProductionNode],
    ) -> PlanRevision:
        power_poles = sorted(
            list((snapshot.site_context or {}).get("power_poles", [])),
            key=lambda pole: (
                _distance(anchor, Position.from_dict(pole.get("position"))),
                str(pole.get("name", "")),
            ),
        )
        if not power_poles:
            raise ValueError("a reachable existing electric pole is required near the plan site")
        self._require_solid_entities(catalog, nodes)

        compact_supported = all(
            len(node.recipe.ingredients)
            == sum(
                1
                for ingredient in node.recipe.ingredients
                if ingredient.type == "item"
            )
            and 1 <= len(node.recipe.ingredients) <= 3
            for node in nodes
        )
        if (
            not goal.constraints.get("legacy_coordinate_planner")
            and compact_supported
        ):
            from .compact_production import (
                CompactSolidProductionCompiler,
            )

            compiled_goal = GoalSpec(
                **{
                    **goal.to_dict(),
                    "target_item": target_item,
                    "target_rate": target_rate,
                }
            )
            estimated_power = sum(
                node.machine_count * node.machine.energy_usage_kw
                for node in nodes
            )
            return CompactSolidProductionCompiler().compile(
                compiled_goal,
                snapshot,
                catalog,
                nodes,
                endpoints,
                allocations,
                anchor,
                revision,
                verification_targets=self._verification_targets(
                    target_item,
                    target_rate,
                    nodes,
                ),
                risk=self._assess_risk(
                    compiled_goal,
                    [(node, anchor, 0) for node in nodes],
                    estimated_power,
                ),
                planner_workers=goal.constraints.get(
                    "planner_workers"
                ),
            )

        construction_bounds = goal.constraints.get("construction_bounds")
        site_blocker_values = tuple(
            goal.constraints.get("site_blockers") or ()
        )
        site_blocked = _site_blocker_tiles(site_blocker_values)
        site_blocked.update(
            _site_belt_exit_tiles(site_blocker_values)
        )
        site_blocked.update(
            _construction_boundary_tiles(construction_bounds)
        )
        existing_underground_tunnels = frozenset(
            (tile[0], tile[1], axis)
            for value in site_blocker_values
            if str(value.get("name", "")) == "underground-belt"
            for tile in (
                _tile(Position.from_dict(value.get("position"))),
            )
            for axis in (0, 1)
        )
        last_error: ValueError | None = None
        compiled = None
        for spacing in (16, 24, 32):
            spacing_invalid = False
            candidates = _solid_candidate_anchors(
                goal,
                anchor,
                nodes,
                endpoints,
                allocations,
                spacing,
                Position.from_dict(power_poles[0].get("position")),
            )
            if goal.constraints.get("site_blockers"):
                candidate_budget = 12
            elif len(nodes) > 2:
                candidate_budget = 8
            else:
                candidate_budget = 4
            candidates = candidates[:candidate_budget]
            for candidate in candidates:
                for route_variant in range(2):
                    try:
                        ordered_power_poles = sorted(
                            power_poles,
                            key=lambda pole: (
                                pole.get("electric_network_id") is None,
                                _distance(
                                    candidate,
                                    Position.from_dict(
                                        pole.get("position")
                                    ),
                                ),
                                str(pole.get("name", "")),
                            ),
                        )
                        selected_power_pole = ordered_power_poles[0]
                        selected_network_id = selected_power_pole.get(
                            "electric_network_id"
                        )
                        if selected_network_id is None:
                            existing_power_anchors = (
                                Position.from_dict(
                                    selected_power_pole.get("position")
                                ),
                            )
                        else:
                            existing_power_anchors = tuple(
                                Position.from_dict(pole.get("position"))
                                for pole in ordered_power_poles
                                if pole.get("electric_network_id")
                                == selected_network_id
                            )
                        candidate_layout = self._compile_solid_layout(
                            goal,
                            nodes,
                            candidate,
                            spacing,
                            endpoints,
                            allocations,
                            existing_power_anchors[0],
                            catalog,
                            route_variant,
                            existing_power_anchors=existing_power_anchors,
                            site_blocked=site_blocked,
                            existing_underground_tunnels=(
                                existing_underground_tunnels
                            ),
                        )
                        _validate_actions_in_bounds(
                            candidate_layout[1],
                            construction_bounds,
                        )
                        _validate_action_dependencies(candidate_layout[1])
                        _validate_material_flows(
                            candidate_layout[1],
                            candidate_layout[5],
                        )
                        compiled = candidate_layout
                        break
                    except ValueError as exc:
                        last_error = exc
                        if isinstance(exc, LayoutTopologyError):
                            spacing_invalid = True
                            break
                if compiled is not None:
                    break
                if spacing_invalid:
                    break
            if compiled is not None:
                break
        if compiled is None:
            raise ValueError(f"no connected solid-item layout could be routed: {last_error}")

        (
            selected_anchor,
            actions,
            previews,
            required_items,
            blocks,
            flows,
        ) = compiled
        _validate_action_dependencies(actions)
        _validate_material_flows(actions, flows)
        packages = _make_work_packages(
            list(actions),
            catalog,
            selected_anchor,
            package_count=2,
        )
        targets = self._verification_targets(target_item, target_rate, nodes)
        verification_warmup, verification_deadline = (
            _material_flow_verification_timing(
                actions,
                flows,
                catalog,
            )
        )
        estimated_power = sum(
            node.machine_count * node.machine.energy_usage_kw for node in nodes
        )
        return PlanRevision(
            plan_id=f"fc-plan-{goal.created_event_id or goal.id}",
            revision=revision,
            goal=GoalSpec(
                **{
                    **goal.to_dict(),
                    "target_item": target_item,
                    "target_rate": target_rate,
                }
            ),
            title=goal.title or f"Produce {target_item}",
            summary=(
                f"General Nauvis solid-item layout for {target_rate:g} {target_item} "
                f"per minute using {len(blocks)} production blocks and two worker packages."
            ),
            actions=actions,
            entity_previews=previews,
            required_items=dict(required_items),
            acceptance_criteria=(
                "All approved blocks, dedicated material flows, recipes, and power connections exist.",
                f"Measured {target_item} production remains at or above {target_rate * 0.9:g} per minute.",
                "Every critical intermediate remains at or above 80 percent of its calculated rate.",
                "Both workers commit construction actions without duplicate mutations.",
            ),
            risk=self._assess_risk(
                goal,
                [
                    (node, block.anchor, 0)
                    for node, block in zip(
                        sorted(nodes, key=lambda item: item.recipe.name),
                        sorted(blocks, key=lambda item: item.recipe),
                    )
                ],
                estimated_power,
            ),
            anchor=selected_anchor,
            expected_metrics={
                target.item: target.target_rate_per_minute for target in targets
            }
            | {"estimated_power_kw": estimated_power},
            planner_version="nauvis-solid-v3",
            input_endpoints=tuple(
                endpoint
                for endpoint in endpoints
                if any(
                    allocation.endpoint_id == endpoint.id
                    and allocation.allocated_rate_per_minute > 0
                    for allocation in allocations
                )
            ),
            work_packages=tuple(packages),
            verification=VerificationSpec(
                target_item,
                target_rate,
                target_rate * 0.9,
                warmup_ticks=verification_warmup,
                deadline_ticks=verification_deadline,
                targets=targets,
            ),
            revision_schema=2,
            production_blocks=blocks,
            material_flows=flows,
            input_allocations=allocations,
        )

    @staticmethod
    def _verification_targets(
        target_item: str,
        target_rate: float,
        nodes: Iterable[ProductionNode],
    ) -> tuple[VerificationTarget, ...]:
        output_rates = {
            product.name: node.crafts_per_minute * product.amount
            for node in nodes
            for product in node.recipe.products
        }
        if target_item == "logistic-science-pack":
            order = (
                "logistic-science-pack",
                "iron-gear-wheel",
                "copper-cable",
                "electronic-circuit",
                "transport-belt",
                "inserter",
            )
        elif target_item == "automation-science-pack":
            order = ("automation-science-pack", "iron-gear-wheel")
        else:
            order = (target_item,) + tuple(
                sorted(item for item in output_rates if item != target_item)
            )
        return tuple(
            VerificationTarget(
                item,
                target_rate if item == target_item else output_rates[item],
                (
                    target_rate * 0.9
                    if item == target_item
                    else output_rates[item] * 0.8
                ),
                "final" if item == target_item else "intermediate",
            )
            for item in order
            if item == target_item or item in output_rates
        )

    @staticmethod
    def _require_solid_entities(
        catalog: PrototypeCatalog,
        nodes: Iterable[ProductionNode],
    ) -> None:
        if not catalog.strict_entities:
            return
        alternatives = {
            "transport belt": ("transport-belt",),
            "solid-item inserter": (
                "fast-inserter",
                "bulk-inserter",
                "inserter",
            ),
            "output chest": (
                "steel-chest",
                "iron-chest",
                "wooden-chest",
            ),
            "compact electric pole": (
                "medium-electric-pole",
                "small-electric-pole",
            ),
        }
        if any(len(node.recipe.ingredients) >= 2 for node in nodes):
            alternatives["long-handed inserter"] = (
                "long-handed-inserter",
            )
        missing = [
            role
            for role, names in alternatives.items()
            if not any(
                name in catalog.entities
                and catalog.entities[name].available
                for name in names
            )
        ]
        if missing:
            raise ValueError(
                "the solid-item compiler has no currently placeable "
                + ", ".join(missing)
            )

    def _compile_solid_layout(
        self,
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
            site_blocked = _site_blocker_tiles(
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
        ) = _solid_depth_layout(nodes, column_spacing)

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
            key = _tile(position)
            material_item = (
                role.split(":", 1)[1]
                if entity in {"transport-belt", "underground-belt"}
                and role.startswith(("input:", "route:"))
                and ":" in role
                else ""
            )
            belt_exit_tile: tuple[int, int] | None = None
            if entity == "transport-belt" and material_item:
                offset = _belt_direction_offset(direction)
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
            node: ProductionNode = spec["node"]
            block_id = str(spec["id"])
            centers: list[Position] = spec["centers"]
            machine_actions: list[str] = []
            for center in centers:
                machine_actions.append(
                    add(
                        node.machine.name,
                        node.machine.item,
                        center,
                        0,
                        f"machine:{recipe_name}",
                        recipe=recipe_name,
                        block_id=block_id,
                    )
                )

            input_rates = {
                ingredient.name: node.crafts_per_minute * ingredient.amount
                for ingredient in node.recipe.ingredients
            }
            output_rate = sum(
                node.crafts_per_minute * product.amount
                for product in node.recipe.products
            )
            ordered_ingredients = sorted(
                node.recipe.ingredients,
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
                            _tile(Position(round(center.x) - 3, round(center.y)))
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
                per_machine_rate = input_rates[ingredient.name] / node.machine_count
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
                            _tile(Position(round(center.x) + offset, belt_y))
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

        _validate_dedicated_belt_connections(actions)

        routing_blocked = {
            _tile(Position.from_dict(preview.get("position")))
            for preview in previews
        }
        machine_footprint_tiles: set[tuple[int, int]] = set()
        for preview in previews:
            if str(preview.get("role", "")).startswith("machine:"):
                position = Position.from_dict(preview.get("position"))
                center_x, center_y = _tile(position)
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
                offset = _belt_direction_offset(
                    endpoint.egress_direction
                    if endpoint.egress_direction is not None
                    else endpoint.direction
                )
                source_reservations[endpoint.id] = (
                    {
                        _tile(
                            endpoint.position.offset(
                                offset[0] * distance,
                                offset[1] * distance,
                            )
                        )
                        for distance in range(1, 7)
                    }
                    if offset is not None
                    else {
                        _tile(endpoint.egress_inserter_position),
                        _tile(endpoint.egress_belt_position),
                    }
                )
                if offset is not None:
                    mergeable_endpoint_reservations[endpoint.item].update(
                        _tile(
                            endpoint.position.offset(
                                offset[0] * distance,
                                offset[1] * distance,
                            )
                        )
                        for distance in range(3, 7)
                    )
            else:
                source_reservations[endpoint.id] = {
                    _tile(endpoint.position.offset(dx, dy))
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
                    _tile(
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
                position: Position = port["position"]
                target_reservations[str(port["id"])] = {
                    _tile(position.offset(-distance, 0))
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
            node: ProductionNode = target_spec["node"]
            ports = {
                str(port["item"]): port for port in target_spec["ports"]
            }
            for ingredient in sorted(node.recipe.ingredients, key=lambda item: item.name):
                rate = node.crafts_per_minute * ingredient.amount
                source_node = product_node.get(ingredient.name)
                if source_node is not None:
                    source_spec = block_specs[source_node.recipe.name]
                    target_position = ports[ingredient.name]["position"]
                    output_chests = tuple(
                        sorted(
                            source_spec["output_chests"],
                            key=lambda chest: (
                                _distance(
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
                    _distance(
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
                    _distance(source.position, flow["port"]["position"]),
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
            endpoint: InputEndpoint = flow["source"]
            if (
                endpoint.egress_direction == Direction.SOUTH
                and endpoint.egress_inserter_position is not None
                and endpoint.egress_belt_position is not None
            ):
                fixed_flows_by_item[str(flow["item"])].append(flow)

        for item, item_flows in sorted(fixed_flows_by_item.items()):
            item_endpoints = {
                str(flow["source_endpoint"]): flow["source"]
                for flow in item_flows
            }
            endpoint_rows = {
                _tile(endpoint.position)[1]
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
                endpoint_id: _tile(endpoint.position)
                for endpoint_id, endpoint in item_endpoints.items()
            }
            minimum_x = min(tile[0] for tile in endpoint_tiles.values())
            maximum_x = max(tile[0] for tile in endpoint_tiles.values())
            bus_y = max(
                _tile(endpoint.egress_belt_position)[1]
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
                source_x, source_y = _tile(endpoint.egress_belt_position)
                proposed_tiles.add(_tile(endpoint.egress_inserter_position))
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
                source_x, source_y = _tile(endpoint.egress_belt_position)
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
                        _distance(value["position"], target),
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
                        _tile(value[0].offset(dx, dy)) not in occupied
                        and _tile(value[0].offset(dx * 2, dy * 2)) not in occupied
                        and _tile(value[0].offset(dx * 2, dy * 2))
                        not in routing_blocked
                        for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0))
                    )
                ]
                source_position, source_dependency = min(
                    branch_candidates or source_route_sources[source_key],
                    key=lambda value: (
                        _distance(value[0], target),
                        value[0].x,
                        value[0].y,
                        value[1],
                    ),
                )
                branched_source = True
            choices = (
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
                            _distance(source_position, item[1][0]),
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
                        _tile(approach) not in occupied
                        and _tile(approach) not in routing_blocked
                    ):
                        target_candidates.append((approach, belt_target))
                if not terminal_network:
                    target_candidates.append((belt_target, belt_target))
            target_candidates = sorted(
                {
                    (
                        _tile(candidate_target),
                        _tile(belt_target),
                    ): (candidate_target, belt_target)
                    for candidate_target, belt_target in target_candidates
                }.values(),
                key=lambda value: (
                    _distance(source_position, value[0]),
                    _distance(value[0], value[1]),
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
                        _tile(candidate_target) == _tile(inserter_position)
                        or _tile(belt_target) == _tile(inserter_position)
                        or _tile(inserter_position) in occupied
                        or _tile(start) in occupied
                        or _tile(inserter_position) in site_blocked
                        or _tile(start) in site_blocked
                        or _tile(candidate_target) in site_blocked
                        or _tile(start) in incompatible_belt_exits
                        or _tile(candidate_target)
                        in incompatible_belt_exits
                        or (
                            _tile(inserter_position) in routing_blocked
                            and _tile(inserter_position) not in own_reserved
                        )
                        or (
                            _tile(start) in routing_blocked
                            and _tile(start) not in own_reserved
                        )
                    ):
                        route_attempts.append(
                            {
                                "target": _tile(candidate_target),
                                "inserter": _tile(inserter_position),
                                "start": _tile(start),
                                "blocked": True,
                            }
                        )
                        continue
                    source_tile = _tile(source_position)
                    start_tile = _tile(start)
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
                                _tile(candidate_target),
                                _tile(start),
                            }
                        )
                        | {_tile(inserter_position)}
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
                        preferred_variants = (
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
                    route_limit = _maximum_route_tiles(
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
                        candidate_path = _bounded_path_via(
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
                        direct_path = _bounded_path(
                            start,
                            candidate_target,
                            set(),
                            route_limit,
                            prefer_goal=True,
                        )
                        if all(
                            (
                                entity_by_position.get(_tile(position)) is None
                                or _tile(position) == _tile(candidate_target)
                            )
                            and _tile(position) not in machine_footprint_tiles
                            and _tile(position) not in site_blocked
                            and _tile(position) != _tile(inserter_position)
                            and _tile(position) not in incompatible_belt_exits
                            and (
                                _tile(position) not in all_source_reserved
                                or _tile(position) in allowed_escape
                                or _tile(position) in usable_source_reservation
                                or _tile(position)
                                in compatible_source_reservation
                            )
                            and (
                                _tile(position) not in all_target_reserved
                                or _tile(position) in own_target_reserved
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
                            _bounded_path_with_underground(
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
                                "target": _tile(candidate_target),
                                "inserter": _tile(inserter_position),
                                "start": _tile(start),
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
                            _tile(belt_target),
                            (belt_target, ()),
                        )[1]
                    )
                    candidate_score = (
                        route_step_count + downstream_action_count,
                        route_step_count,
                        _tile(candidate_target)[1],
                        _tile(candidate_target)[0],
                        _tile(inserter_position)[1],
                        _tile(inserter_position)[0],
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
                        (_tile(target)[0] + 1, _tile(target)[1]),
                        (_tile(target)[0] - 1, _tile(target)[1]),
                        (_tile(target)[0], _tile(target)[1] + 1),
                        (_tile(target)[0], _tile(target)[1] - 1),
                    )
                }
                raise ValueError(
                    f"could not route {flow['item']} from {source_key} "
                    f"to {flow['target_block']} at {_tile(target)}; "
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
                    _underground_tunnel_occupancy(
                        underground_route.steps
                    )
                )
            selected_downstream = (
                terminal_network.get(_tile(target), (target, ()))[1]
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
                    belt_direction = _direction_between(
                        _tile(position),
                        _tile(route_steps[path_index + 1].position),
                    )
                elif _tile(position) != _tile(target):
                    belt_direction = _direction_between(
                        _tile(position),
                        _tile(target),
                    )
                elif path_index > 0:
                    belt_direction = _direction_between(
                        _tile(route_steps[path_index - 1].position),
                        _tile(position),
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
            target_action = action_by_position.get(_tile(target))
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
                        _tile(target),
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
                    terminal_network[_tile(position)] = (
                        position,
                        tuple(new_action_ids[source_index:])
                        + tuple(downstream),
                    )
            routing_blocked.add(_tile(inserter_position))
            routing_blocked.update(
                _tile(step.position)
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
                        _distance(consumer[0], pole)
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
                        _distance(candidate, pole)
                        for pole in network_positions
                    ),
                    _distance(candidate, target),
                    candidate.y,
                    candidate.x,
                )
            )
            selected_path: list[Position] = []
            for candidate in candidates:
                sources = sorted(
                    network_positions,
                    key=lambda source: (
                        _distance(source, candidate),
                        source.y,
                        source.x,
                    ),
                )[:8]
                for source in sources:
                    source_tile = _tile(source)
                    candidate_tile = _tile(candidate)
                    margin = math.ceil(wire_distance * 2)
                    bounds = (
                        min(source_tile[0], candidate_tile[0]) - margin,
                        min(source_tile[1], candidate_tile[1]) - margin,
                        max(source_tile[0], candidate_tile[0]) + margin,
                        max(source_tile[1], candidate_tile[1]) + margin,
                    )
                    selected_path = _bounded_wire_path(
                        source,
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
                _tile(selected_path[0]),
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
                routing_blocked.add(_tile(placed))
                planned_pole_action_by_tile[_tile(placed)] = pole_action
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
            node: ProductionNode = spec["node"]
            block_id = str(spec["id"])
            positions = [
                Position.from_dict(action.payload.get("position"))
                for action in actions
                if action.payload.get("block_id") == block_id
            ]
            input_rates = {
                ingredient.name: node.crafts_per_minute * ingredient.amount
                for ingredient in node.recipe.ingredients
            }
            output_rates = {
                product.name: node.crafts_per_minute * product.amount
                for product in node.recipe.products
            }
            blocks.append(
                ProductionBlock(
                    block_id,
                    recipe_name,
                    node.machine.name,
                    node.machine_count,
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
        _validate_dedicated_belt_connections(actions)
        return (
            anchor,
            tuple(actions),
            tuple(previews),
            required,
            tuple(blocks),
            tuple(material_flows),
        )

    def _external_requirements(
        self,
        catalog: PrototypeCatalog,
        target_item: str,
        target_rate: float,
        terminal_items: set[str] | None = None,
    ) -> dict[str, float]:
        external: dict[str, float] = defaultdict(float)
        terminals = terminal_items or set()

        def expand(item: str, rate: float, path: frozenset[str]) -> None:
            if item in path:
                return
            if item in terminals:
                external[item] += rate
                return
            recipe = catalog.recipe_for_product(item)
            if recipe is None:
                external[item] += rate
                return
            output = sum(
                product.amount * product.probability
                for product in recipe.products
                if product.name == item
            )
            if output <= 0:
                external[item] += rate
                return
            crafts = rate / output
            for ingredient in recipe.ingredients:
                if ingredient.type != "item":
                    raise ValueError("the Nauvis vertical slice does not support fluid ingredients")
                expand(ingredient.name, crafts * ingredient.amount, path | {item})

        expand(target_item, target_rate, frozenset())
        return dict(external)

    def _connected_red_science_actions(
        self,
        goal: GoalSpec,
        nodes: list[ProductionNode],
        anchor: Position,
        endpoints: dict[str, InputEndpoint],
        power_anchor: Position,
        inserter_name: str,
    ) -> tuple[list[PlanAction], list[dict[str, Any]], Counter[str]]:
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        action_by_position: dict[tuple[int, int], str] = {}
        entity_by_position: dict[tuple[int, int], str] = {}

        def add(
            entity: str,
            item: str,
            position: Position,
            direction: int,
            role: str,
            recipe: str = "",
            depends_on: Iterable[str] = (),
        ) -> str:
            position = Position(math.floor(position.x) + 0.5, math.floor(position.y) + 0.5)
            key = _tile(position)
            if key in occupied:
                if entity_by_position[key] != entity:
                    raise ValueError(
                        f"layout collision at {key[0]},{key[1]}: "
                        f"{entity_by_position[key]} conflicts with {entity}"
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
            actions.append(
                PlanAction(
                    id=action_id,
                    type="build",
                    description=f"Build {entity}" + (f" for {recipe}." if recipe else "."),
                    payload=payload,
                    preconditions=("approved_revision", "reserved_area", "reserved_item"),
                    depends_on=tuple(depends_on),
                    idempotency_key=f"{goal.id}:{action_id}",
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": direction,
                    "role": role,
                }
            )
            required[item] += 1
            occupied.add(key)
            action_by_position[key] = action_id
            entity_by_position[key] = entity
            return action_id

        node_by_recipe = {node.recipe.name: node for node in nodes}
        gear_node = node_by_recipe.get("iron-gear-wheel")
        science_node = node_by_recipe.get("automation-science-pack")
        if gear_node is None or science_node is None:
            raise ValueError("automation science graph is missing its gear or science recipe")
        gear_center = Position(round(anchor.x), round(anchor.y))
        science_y = round(anchor.y) + 12
        science_centers = [
            Position(round(anchor.x) + index * 7, science_y)
            for index in range(science_node.machine_count)
        ]

        gear_machine = add(
            gear_node.machine.name,
            gear_node.machine.item,
            gear_center,
            0,
            "machine:iron-gear-wheel",
            "iron-gear-wheel",
        )
        gear_input = gear_center.offset(0, -3)
        add("transport-belt", "transport-belt", gear_input, Direction.EAST, "input:iron-plate")
        add(
            inserter_name,
            inserter_name,
            gear_center.offset(0, -2),
            Direction.NORTH,
            "feed:iron-gear-wheel",
            depends_on=(gear_machine,),
        )
        gear_output_inserter = add(
            inserter_name,
            inserter_name,
            gear_center.offset(0, 2),
            Direction.NORTH,
            "output:iron-gear-wheel",
            depends_on=(gear_machine,),
        )
        gear_chest = add(
            "steel-chest",
            "steel-chest",
            gear_center.offset(0, 3),
            0,
            "buffer:iron-gear-wheel",
            depends_on=(gear_output_inserter,),
        )
        gear_feed_inserter = add(
            inserter_name,
            inserter_name,
            gear_center.offset(0, 4),
            Direction.NORTH,
            "source:iron-gear-wheel",
            depends_on=(gear_chest,),
        )

        last_science_x = science_centers[-1].x
        for center in science_centers:
            machine = add(
                science_node.machine.name,
                science_node.machine.item,
                center,
                0,
                "machine:automation-science-pack",
                "automation-science-pack",
            )
            add(
                "transport-belt",
                "transport-belt",
                center.offset(0, -3),
                Direction.EAST,
                "input:iron-gear-wheel",
            )
            add(
                "transport-belt",
                "transport-belt",
                center.offset(0, 3),
                Direction.EAST,
                "input:copper-plate",
            )
            add(
                inserter_name,
                inserter_name,
                center.offset(0, -2),
                Direction.NORTH,
                "feed:iron-gear-wheel",
                depends_on=(machine,),
            )
            add(
                inserter_name,
                inserter_name,
                center.offset(0, 2),
                Direction.SOUTH,
                "feed:copper-plate",
                depends_on=(machine,),
            )
            output = add(
                inserter_name,
                inserter_name,
                center.offset(2, 0),
                Direction.WEST,
                "output:automation-science-pack",
                depends_on=(machine,),
            )
            add(
                "steel-chest",
                "steel-chest",
                center.offset(3, 0),
                0,
                "output-buffer:automation-science-pack",
                depends_on=(output,),
            )
        for x in range(round(science_centers[0].x), round(last_science_x) + 1):
            add(
                "transport-belt",
                "transport-belt",
                Position(x, science_y - 3),
                Direction.EAST,
                "input:iron-gear-wheel",
            )
            add(
                "transport-belt",
                "transport-belt",
                Position(x, science_y + 3),
                Direction.EAST,
                "input:copper-plate",
            )

        blocked = _site_blocker_tiles(
            goal.constraints.get("site_blockers") or []
        )
        blocked.update(occupied)
        iron_source = self._add_endpoint_route(
            add,
            endpoints["iron-plate"],
            gear_input,
            "iron-plate",
            blocked,
            inserter_name,
        )
        self._add_planned_chest_route(
            add,
            gear_center.offset(0, 3),
            gear_center.offset(0, 5),
            Position(science_centers[0].x, science_y - 3),
            "iron-gear-wheel",
            blocked,
            gear_feed_inserter,
        )
        copper_source = self._add_endpoint_route(
            add,
            endpoints["copper-plate"],
            Position(science_centers[0].x, science_y + 3),
            "copper-plate",
            blocked,
            inserter_name,
        )

        def add_pole_chain(target: Position) -> None:
            for point in _straight_pole_chain(power_anchor, target, 6):
                placed = False
                for offset_x, offset_y in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
                    try:
                        add(
                            "medium-electric-pole",
                            "medium-electric-pole",
                            point.offset(offset_x, offset_y),
                            0,
                            "power",
                        )
                        placed = True
                        break
                    except ValueError:
                        continue
                if not placed:
                    raise ValueError(
                        f"could not place a collision-free power pole near {point.x},{point.y}"
                    )

        add_pole_chain(gear_center.offset(3, 1))
        add_pole_chain(iron_source.offset(0, -2))
        add_pole_chain(copper_source.offset(0, 2))
        add_pole_chain(science_centers[0].offset(-3, 0))
        for center in science_centers:
            add("medium-electric-pole", "medium-electric-pole", center.offset(-3, 0), 0, "power")
        add(
            "medium-electric-pole",
            "medium-electric-pole",
            science_centers[-1].offset(4, 0),
            0,
            "power",
        )
        return actions, previews, required

    @staticmethod
    def _add_endpoint_route(
        add,
        endpoint: InputEndpoint,
        goal: Position,
        item: str,
        blocked: set[tuple[int, int]],
        inserter_name: str,
    ) -> Position:
        source = endpoint.position
        choices = [
            (
                Position(source.x + 1, source.y),
                Position(source.x + 2, source.y),
                Direction.WEST,
            ),
            (
                Position(source.x - 1, source.y),
                Position(source.x - 2, source.y),
                Direction.EAST,
            ),
            (
                Position(source.x, source.y + 1),
                Position(source.x, source.y + 2),
                Direction.NORTH,
            ),
            (
                Position(source.x, source.y - 1),
                Position(source.x, source.y - 2),
                Direction.SOUTH,
            ),
        ]
        for inserter_position, start, direction in choices:
            if _tile(inserter_position) in blocked or _tile(start) in blocked:
                continue
            path = _bounded_path(start, goal, blocked - {_tile(goal)}, 160)
            if path:
                source_action = add(
                    inserter_name,
                    inserter_name,
                    inserter_position,
                    direction,
                    f"endpoint:{item}",
                )
                _add_belt_path(add, path, f"route:{item}", source_action)
                blocked.add(_tile(inserter_position))
                blocked.update(_tile(position) for position in path)
                return Position(
                    math.floor(inserter_position.x) + 0.5,
                    math.floor(inserter_position.y) + 0.5,
                )
        raise ValueError(f"could not route {item} from registered endpoint {endpoint.id}")

    @staticmethod
    def _add_planned_chest_route(
        add,
        chest: Position,
        start: Position,
        goal: Position,
        item: str,
        blocked: set[tuple[int, int]],
        source_action: str,
    ) -> None:
        path = _bounded_path(start, goal, blocked - {_tile(goal), _tile(start)}, 160)
        if not path:
            raise ValueError(f"could not route intermediate {item}")
        _add_belt_path(add, path, f"route:{item}", source_action)
        blocked.update(_tile(position) for position in path)

    def _production_graph(
        self,
        catalog: PrototypeCatalog,
        target_item: str,
        target_rate: float,
        surface: str,
        terminal_items: set[str] | None = None,
    ) -> list[ProductionNode]:
        recipes_by_name: dict[str, RecipeSpec] = {}
        crafts_by_recipe: dict[str, float] = defaultdict(float)
        expansion_order: list[str] = []
        terminals = terminal_items or set()

        def expand(item_name: str, amount_per_minute: float, depth: int, path: frozenset[str]) -> None:
            if depth > 16:
                raise ValueError(f"recipe graph exceeds the supported depth at {item_name}")
            if item_name in path:
                raise ValueError(f"cyclic recipe dependency at {item_name}")
            if item_name in terminals:
                return
            recipe = catalog.recipe_for_product(item_name)
            if recipe is None:
                return
            if recipe.category in {
                "smelting",
                "chemistry",
                "oil-processing",
                "recycling",
                "metallurgy",
            }:
                raise ValueError(
                    f"{recipe.name} uses unsupported recipe category {recipe.category}"
                )
            if len(recipe.ingredients) > 8:
                raise ValueError(
                    f"{recipe.name} has {len(recipe.ingredients)} ingredients; "
                    "at most eight are supported"
                )
            if any(ingredient.type != "item" for ingredient in recipe.ingredients):
                raise ValueError(f"{recipe.name} has fluid ingredients")
            if len(recipe.products) != 1:
                raise ValueError(f"{recipe.name} has byproducts")
            if (
                recipe.products[0].type != "item"
                or recipe.products[0].probability != 1.0
            ):
                raise ValueError(f"{recipe.name} has a probabilistic or non-item product")
            if any(token in recipe.name for token in ("recycling", "scrap-recycling")):
                raise ValueError(f"{recipe.name} is a recycling recipe")
            output = sum(
                product.amount * product.probability
                for product in recipe.products
                if product.name == item_name
            )
            if output <= 0:
                return
            crafts_per_minute = amount_per_minute / output
            if recipe.name not in recipes_by_name:
                recipes_by_name[recipe.name] = recipe
                expansion_order.append(recipe.name)
            crafts_by_recipe[recipe.name] += crafts_per_minute
            next_path = path | {item_name}
            for ingredient in recipe.ingredients:
                ingredient_rate = crafts_per_minute * ingredient.amount
                expand(ingredient.name, ingredient_rate, depth + 1, next_path)

        expand(target_item, target_rate, 0, frozenset())
        nodes: list[ProductionNode] = []
        for recipe_name in reversed(expansion_order):
            recipe = recipes_by_name[recipe_name]
            crafts_per_minute = crafts_by_recipe[recipe_name]
            ingredient_rates = sorted(
                (crafts_per_minute * ingredient.amount for ingredient in recipe.ingredients),
                reverse=True,
            )
            port_capacities = (
                (120.0,) * len(ingredient_rates)
                if len(ingredient_rates) > 5
                else (
                    120.0 * 2,
                    60.0,
                    120.0 * 2,
                    60.0,
                    120.0,
                )
            )
            handling_count = max(
                (
                    math.ceil(rate / port_capacities[index])
                    for index, rate in enumerate(ingredient_rates)
                ),
                default=1,
            )
            output_rate = crafts_per_minute * recipe.products[0].amount
            handling_count = max(handling_count, math.ceil(output_rate / (120.0 * 3)))
            machine_options = [
                machine
                for machine in catalog.machines_for_category(
                    recipe.category,
                    surface,
                )
                if machine.entity_type in {"assembling-machine", ""}
            ]
            if not machine_options:
                raise ValueError(
                    f"{recipe.name} requires an unsupported machine type"
                )
            machine, machine_count = min(
                (
                    (
                        machine,
                        max(
                            1,
                            handling_count,
                            math.ceil(
                                crafts_per_minute
                                * recipe.energy
                                / (60 * machine.crafting_speed)
                            ),
                        ),
                    )
                    for machine in machine_options
                ),
                key=lambda value: (
                    round(
                        value[1]
                        * 60
                        * value[0].crafting_speed
                        / recipe.energy
                        * recipe.products[0].amount
                        - output_rate,
                        9,
                    ),
                    value[1],
                    value[1] * value[0].energy_usage_kw,
                    value[0].name,
                ),
            )
            if len(recipe.ingredients) >= 2 and catalog.strict_entities:
                long_inserter = catalog.entities.get("long-handed-inserter")
                if long_inserter is None or not long_inserter.available:
                    raise ValueError(
                        f"{recipe.name} requires a currently placeable long-handed inserter"
                    )
            nodes.append(ProductionNode(recipe, machine, crafts_per_minute, machine_count))
        return nodes

    @staticmethod
    def _layout_nodes(
        nodes: list[ProductionNode],
        anchor: Position,
        surface: str,
    ) -> list[tuple[ProductionNode, Position, int]]:
        placements: list[tuple[ProductionNode, Position, int]] = []
        cursor_y = anchor.y
        platform = "platform" in surface
        row_gap = 2 if platform else 4
        for node in nodes:
            columns = min(8, max(1, math.ceil(math.sqrt(node.machine_count))))
            for index in range(node.machine_count):
                column = index % columns
                row = index // columns
                x = anchor.x + column * (node.machine.width + 3)
                y = cursor_y + row * (node.machine.height + row_gap)
                placements.append((node, Position(x, y), 0))
            rows = math.ceil(node.machine_count / columns)
            cursor_y += rows * (node.machine.height + row_gap) + 5
        return placements

    @staticmethod
    def _actions_for_layout(
        goal: GoalSpec,
        placements: list[tuple[ProductionNode, Position, int]],
    ) -> tuple[list[PlanAction], list[dict[str, Any]], Counter[str]]:
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required_items: Counter[str] = Counter()
        occupied: set[tuple[float, float]] = set()

        def add_build(
            entity: str,
            item: str,
            position: Position,
            direction: int,
            role: str,
            recipe: str = "",
        ) -> None:
            key = (position.x, position.y)
            if key in occupied:
                return
            occupied.add(key)
            index = len(actions)
            build_id = f"build-{index}-{entity}"
            required_items[item] += 1
            payload: dict[str, Any] = {
                "entity": entity,
                "item": item,
                "position": position.to_dict(),
                "direction": direction,
                "owner_player": goal.player_index,
            }
            if recipe:
                payload["recipe"] = recipe
            actions.append(
                PlanAction(
                    id=build_id,
                    type="build",
                    description=f"Build {entity}" + (f" for {recipe}." if recipe else "."),
                    payload=payload,
                    preconditions=("approved_revision", "reserved_area", "reserved_item"),
                    idempotency_key=f"{goal.id}:{build_id}",
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": direction,
                    "role": role,
                }
            )

        for index, (node, position, direction) in enumerate(placements):
            add_build(
                node.machine.name,
                node.machine.item,
                position,
                direction,
                f"recipe:{node.recipe.name}",
                node.recipe.name,
            )
            edge = math.ceil(node.machine.height / 2)
            has_fluids = any(item.type == "fluid" for item in node.recipe.ingredients) or any(
                item.type == "fluid" for item in node.recipe.products
            )
            if has_fluids:
                add_build("pipe", "pipe", position.offset(0, edge + 1), 0, "fluid-routing")
                add_build("pipe", "pipe", position.offset(1, edge + 1), 0, "fluid-routing")
            else:
                input_belt = position.offset(0, edge + 2)
                output_belt = position.offset(0, -(edge + 2))
                add_build(
                    "transport-belt",
                    "transport-belt",
                    input_belt,
                    Direction.EAST,
                    "input-belt",
                )
                add_build(
                    "transport-belt",
                    "transport-belt",
                    output_belt,
                    Direction.EAST,
                    "output-belt",
                )
                add_build("inserter", "inserter", position.offset(0, edge + 1), 0, "input-inserter")
                add_build(
                    "inserter",
                    "inserter",
                    position.offset(0, -(edge + 1)),
                    Direction.SOUTH,
                    "output-inserter",
                )
            if "platform" not in goal.surface and index % 2 == 0:
                add_build(
                    "small-electric-pole",
                    "small-electric-pole",
                    position.offset(math.ceil(node.machine.width / 2) + 1, 0),
                    0,
                    "power",
                )
        rows: dict[tuple[str, float], list[tuple[ProductionNode, Position]]] = defaultdict(list)
        for node, position, _ in placements:
            rows[(node.recipe.name, position.y)].append((node, position))
        for row in rows.values():
            if len(row) < 2:
                continue
            row.sort(key=lambda value: value[1].x)
            node = row[0][0]
            left = math.floor(row[0][1].x)
            right = math.ceil(row[-1][1].x)
            edge = math.ceil(node.machine.height / 2)
            has_fluids = any(item.type == "fluid" for item in node.recipe.ingredients) or any(
                item.type == "fluid" for item in node.recipe.products
            )
            for x in range(left, right + 1):
                if has_fluids:
                    add_build("pipe", "pipe", Position(x, row[0][1].y + edge + 1), 0, "fluid-routing")
                else:
                    add_build(
                        "transport-belt",
                        "transport-belt",
                        Position(x, row[0][1].y + edge + 2),
                        2,
                        "input-belt",
                    )
                    add_build(
                        "transport-belt",
                        "transport-belt",
                        Position(x, row[0][1].y - edge - 2),
                        2,
                        "output-belt",
                    )
        return actions, previews, required_items

    @staticmethod
    def _assess_risk(
        goal: GoalSpec,
        placements: list[tuple[ProductionNode, Position, int]],
        estimated_power: float,
    ) -> RiskAssessment:
        reasons: list[str] = []
        level = RiskLevel.LOW
        if len(placements) > 50:
            level = RiskLevel.MEDIUM
            reasons.append("The plan places more than 50 production entities.")
        if estimated_power > 20_000:
            level = RiskLevel.MEDIUM
            reasons.append("Estimated power demand exceeds 20 MW.")
        if goal.constraints.get("allow_deconstruction"):
            level = RiskLevel.HIGH
            reasons.append("The goal permits deconstruction or replacement.")
        if goal.constraints.get("cross_surface"):
            level = RiskLevel.HIGH
            reasons.append("The goal changes inter-surface logistics.")
        return RiskAssessment(
            level=level,
            reasons=tuple(reasons),
            requires_reapproval=level in {RiskLevel.HIGH, RiskLevel.CRITICAL},
        )

    @staticmethod
    def _fallback_plan(
        goal: GoalSpec,
        anchor: Position,
        revision: int,
        target_item: str,
        target_rate: float,
    ) -> PlanRevision:
        entity = _fallback_entity(target_item, goal.surface)
        previews: list[dict[str, Any]] = []
        actions: list[PlanAction] = []
        for index in range(2):
            position = anchor.offset(index * 4, 0)
            action_id = f"build-{index}-{entity}"
            previews.append({"name": entity, "position": position.to_dict(), "direction": 0, "role": "fallback"})
            actions.append(
                PlanAction(
                    id=action_id,
                    type="build",
                    description=f"Build {entity} for {target_item}.",
                    payload={
                        "entity": entity,
                        "item": entity,
                        "position": position.to_dict(),
                        "direction": 0,
                        "owner_player": goal.player_index,
                    },
                    idempotency_key=f"{goal.id}:{action_id}",
                )
            )
        return PlanRevision(
            plan_id=f"fc-plan-{goal.created_event_id or goal.id}",
            revision=revision,
            goal=GoalSpec(**{**goal.to_dict(), "target_item": target_item, "target_rate": target_rate}),
            title=goal.title or f"Build capacity for {target_item}",
            summary="The live prototype catalog did not contain the complete recipe chain; this is a bounded starter layout.",
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items={entity: 2},
            acceptance_criteria=(f"Two {entity} entities are placed and available for configuration.",),
            risk=RiskAssessment(RiskLevel.MEDIUM, ("Recipe-chain data was incomplete.",), False),
            anchor=anchor,
            expected_metrics={target_item: target_rate},
        )


def _tile(position: Position) -> tuple[int, int]:
    return math.floor(position.x), math.floor(position.y)


def _site_blocker_tiles(
    values: Iterable[dict[str, Any]],
) -> set[tuple[int, int]]:
    blocked: set[tuple[int, int]] = set()
    for value in values:
        position = Position.from_dict(value.get("position"))
        box = value.get("bounding_box") or {}
        left_top = box.get("left_top") or box.get("left-top")
        right_bottom = box.get("right_bottom") or box.get("right-bottom")
        if not isinstance(left_top, dict) or not isinstance(
            right_bottom,
            dict,
        ):
            blocked.add(_tile(position))
            continue
        minimum_x = math.floor(float(left_top.get("x", position.x)))
        minimum_y = math.floor(float(left_top.get("y", position.y)))
        maximum_x = math.ceil(
            float(right_bottom.get("x", position.x))
        ) - 1
        maximum_y = math.ceil(
            float(right_bottom.get("y", position.y))
        ) - 1
        blocked.update(
            (x, y)
            for x in range(minimum_x, maximum_x + 1)
            for y in range(minimum_y, maximum_y + 1)
        )
    return blocked


def _site_belt_exit_tiles(
    values: Iterable[dict[str, Any]],
) -> set[tuple[int, int]]:
    exits: set[tuple[int, int]] = set()
    for value in values:
        if str(value.get("type", "")) not in {
            "transport-belt",
            "underground-belt",
            "loader",
            "loader-1x1",
            "splitter",
        }:
            continue
        offset = _belt_direction_offset(
            int(value.get("direction", Direction.NORTH))
        )
        if offset is None:
            continue
        for tile in _site_blocker_tiles((value,)):
            exits.add((tile[0] + offset[0], tile[1] + offset[1]))
    return exits


def _distance(left: Position, right: Position) -> float:
    return math.hypot(left.x - right.x, left.y - right.y)


def _direction_between(left: tuple[int, int], right: tuple[int, int]) -> int:
    dx = right[0] - left[0]
    dy = right[1] - left[1]
    if dx > 0:
        return Direction.EAST
    if dx < 0:
        return Direction.WEST
    if dy > 0:
        return Direction.SOUTH
    return Direction.NORTH


def _material_flow_verification_timing(
    actions: Iterable[PlanAction],
    flows: Iterable[MaterialFlow],
    catalog: PrototypeCatalog,
) -> tuple[int, int]:
    action_by_id = {action.id: action for action in actions}
    default_belt_speed = 0.03125
    transport_belt = catalog.entities.get("transport-belt")
    if transport_belt is not None and transport_belt.belt_speed > 0:
        default_belt_speed = transport_belt.belt_speed
    longest_transit_ticks = 0
    for flow in flows:
        belt_steps: list[tuple[Position, float]] = []
        for action_id in flow.action_ids:
            action = action_by_id.get(action_id)
            if action is None:
                continue
            entity_name = str(action.payload.get("entity", ""))
            entity = catalog.entities.get(entity_name)
            entity_type = entity.type if entity is not None else entity_name
            if entity_type not in {
                "transport-belt",
                "underground-belt",
                "loader",
                "loader-1x1",
            }:
                continue
            speed = (
                entity.belt_speed
                if entity is not None and entity.belt_speed > 0
                else default_belt_speed
            )
            belt_steps.append(
                (
                    Position.from_dict(action.payload.get("position")),
                    speed,
                )
            )
        if not belt_steps:
            continue
        transit_ticks = math.ceil(1 / belt_steps[0][1])
        for (left, left_speed), (right, right_speed) in zip(
            belt_steps,
            belt_steps[1:],
        ):
            distance_tiles = max(
                abs(right.x - left.x),
                abs(right.y - left.y),
            )
            transit_ticks += math.ceil(
                distance_tiles / min(left_speed, right_speed)
            )
        longest_transit_ticks = max(longest_transit_ticks, transit_ticks)
    warmup_ticks = max(3600, longest_transit_ticks + 600)
    window_ticks = 7200
    deadline_ticks = max(21600, warmup_ticks + window_ticks * 2)
    return warmup_ticks, deadline_ticks


def _maximum_route_tiles(start: Position, goal: Position) -> int:
    start_tile = _tile(start)
    goal_tile = _tile(goal)
    manhattan = abs(goal_tile[0] - start_tile[0]) + abs(
        goal_tile[1] - start_tile[1]
    )
    return max(manhattan + 24, math.ceil(manhattan * 2.0) + 1)


def _maximum_fluid_route_tiles(start: Position, goal: Position) -> int:
    start_tile = _tile(start)
    goal_tile = _tile(goal)
    manhattan = abs(goal_tile[0] - start_tile[0]) + abs(
        goal_tile[1] - start_tile[1]
    )
    return max(manhattan + 24, math.ceil(manhattan * 2.25) + 1)


def _route_search_margin(
    start_tile: tuple[int, int],
    goal_tile: tuple[int, int],
    max_length: int,
) -> int:
    direct_steps = abs(goal_tile[0] - start_tile[0]) + abs(
        goal_tile[1] - start_tile[1]
    )
    detour_steps = max(0, max_length - direct_steps - 1)
    return max(64, min(192, detour_steps // 2 + 16))


def _bounded_pipe_path(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    underground_crossings: set[tuple[int, int]],
    max_length: int,
    *,
    max_underground_distance: int,
    underground_mouth_blocked: set[tuple[int, int]] | None = None,
) -> tuple[
    list[Position],
    set[tuple[tuple[int, int], tuple[int, int]]],
]:
    start_tile = _tile(start)
    goal_tile = _tile(goal)
    forbidden_mouths = underground_mouth_blocked or set()
    if not underground_crossings:
        return (
            _bounded_path(start, goal, blocked, max_length),
            set(),
        )
    if start_tile == goal_tile:
        return [Position(*start_tile)], set()
    margin = _route_search_margin(
        start_tile,
        goal_tile,
        max_length,
    )
    min_x = min(start_tile[0], goal_tile[0]) - margin
    max_x = max(start_tile[0], goal_tile[0]) + margin
    min_y = min(start_tile[1], goal_tile[1]) - margin
    max_y = max(start_tile[1], goal_tile[1]) + margin

    def in_bounds(tile: tuple[int, int]) -> bool:
        return (
            min_x <= tile[0] <= max_x
            and min_y <= tile[1] <= max_y
        )

    def heuristic(tile: tuple[int, int]) -> int:
        return abs(goal_tile[0] - tile[0]) + abs(
            goal_tile[1] - tile[1]
        )

    queue: list[tuple[int, int, int, int]] = [
        (heuristic(start_tile), 0, *start_tile)
    ]
    costs = {start_tile: 0}
    previous: dict[
        tuple[int, int],
        tuple[
            tuple[int, int],
            tuple[tuple[int, int], ...],
            tuple[tuple[int, int], tuple[int, int]] | None,
        ],
    ] = {}
    directions = ((1, 0), (0, 1), (0, -1), (-1, 0))
    while queue:
        _, cost, x, y = heapq.heappop(queue)
        current = (x, y)
        if current == goal_tile:
            segments: list[
                tuple[
                    tuple[int, int],
                    tuple[tuple[int, int], ...],
                    tuple[
                        tuple[int, int],
                        tuple[int, int],
                    ]
                    | None,
                ]
            ] = []
            cursor = current
            while cursor != start_tile:
                prior, segment, underground = previous[cursor]
                segments.append((prior, segment, underground))
                cursor = prior
            segments.reverse()
            tiles = [start_tile]
            underground_edges: set[
                tuple[tuple[int, int], tuple[int, int]]
            ] = set()
            for _, segment, underground in segments:
                tiles.extend(segment)
                if underground is not None:
                    underground_edges.add(underground)
            return (
                [Position(px, py) for px, py in tiles],
                underground_edges,
            )
        if cost != costs.get(current):
            continue
        for dx, dy in directions:
            adjacent = (x + dx, y + dy)
            candidates: list[
                tuple[
                    tuple[int, int],
                    int,
                    tuple[tuple[int, int], ...],
                    tuple[
                        tuple[int, int],
                        tuple[int, int],
                    ]
                    | None,
                ]
            ] = []
            if adjacent not in blocked or adjacent == goal_tile:
                candidates.append(
                    (adjacent, 1, (adjacent,), None)
                )

            first_crossing = (x + dx * 2, y + dy * 2)
            if (
                adjacent not in blocked
                and adjacent not in forbidden_mouths
                and first_crossing in underground_crossings
            ):
                for crossing_distance in range(
                    2,
                    max_underground_distance + 2,
                ):
                    crossing_tile = (
                        x + dx * crossing_distance,
                        y + dy * crossing_distance,
                    )
                    if not in_bounds(crossing_tile):
                        break
                    if crossing_tile in underground_crossings:
                        continue
                    right_mouth = crossing_tile
                    mouth_distance = crossing_distance - 1
                    departure = (
                        right_mouth[0] + dx,
                        right_mouth[1] + dy,
                    )
                    if (
                        mouth_distance > max_underground_distance
                        or right_mouth in blocked
                        or right_mouth in forbidden_mouths
                        or departure in blocked
                        or not in_bounds(departure)
                    ):
                        break
                    candidates.append(
                        (
                            departure,
                            crossing_distance + 1,
                            (
                                adjacent,
                                right_mouth,
                                departure,
                            ),
                            (adjacent, right_mouth),
                        )
                    )
                    break
            for candidate, edge_cost, segment, underground in candidates:
                if not in_bounds(candidate):
                    continue
                next_cost = cost + edge_cost
                if next_cost > max_length:
                    continue
                if next_cost >= costs.get(candidate, max_length + 1):
                    continue
                costs[candidate] = next_cost
                if underground is not None:
                    left_mouth, right_mouth = underground
                    costs[left_mouth] = min(
                        costs.get(left_mouth, max_length + 1),
                        cost + 1,
                    )
                    costs[right_mouth] = min(
                        costs.get(right_mouth, max_length + 1),
                        next_cost - 1,
                    )
                previous[candidate] = (
                    current,
                    segment,
                    underground,
                )
                heapq.heappush(
                    queue,
                    (
                        next_cost + heuristic(candidate),
                        next_cost,
                        candidate[0],
                        candidate[1],
                    ),
                )
    return [], set()


def _bounded_path(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    max_length: int,
    *,
    prefer_goal: bool = False,
) -> list[Position]:
    start_tile = _tile(start)
    goal_tile = _tile(goal)
    if start_tile == goal_tile:
        return [Position(*start_tile)]
    direct_steps = abs(goal_tile[0] - start_tile[0]) + abs(
        goal_tile[1] - start_tile[1]
    )
    if direct_steps + 1 > max_length:
        return []
    margin = _route_search_margin(
        start_tile,
        goal_tile,
        max_length,
    )
    min_x = min(start_tile[0], goal_tile[0]) - margin
    max_x = max(start_tile[0], goal_tile[0]) + margin
    min_y = min(start_tile[1], goal_tile[1]) - margin
    max_y = max(start_tile[1], goal_tile[1]) + margin
    start_heuristic = abs(goal_tile[0] - start_tile[0]) + abs(
        goal_tile[1] - start_tile[1]
    )
    queue: list[tuple[int, int, int, int, int]] = [
        (
            start_heuristic,
            start_heuristic if prefer_goal else 0,
            0,
            *start_tile,
        )
    ]
    costs = {start_tile: 0}
    previous: dict[tuple[int, int], tuple[int, int]] = {}
    expansions = 0
    max_expansions = (
        max(4096, min(32768, max_length * 48))
        if prefer_goal
        else None
    )
    while queue:
        _, _, cost, x, y = heapq.heappop(queue)
        current = (x, y)
        if current == goal_tile:
            path = [current]
            while path[-1] != start_tile:
                path.append(previous[path[-1]])
            path.reverse()
            if len(path) > max_length:
                return []
            return [Position(px, py) for px, py in path]
        if cost != costs.get(current):
            continue
        expansions += 1
        if max_expansions is not None and expansions > max_expansions:
            return []
        for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0)):
            candidate = (x + dx, y + dy)
            if not (min_x <= candidate[0] <= max_x and min_y <= candidate[1] <= max_y):
                continue
            if candidate in blocked and candidate != goal_tile:
                continue
            next_cost = cost + 1
            if next_cost + 1 > max_length:
                continue
            heuristic = abs(goal_tile[0] - candidate[0]) + abs(
                goal_tile[1] - candidate[1]
            )
            if next_cost + heuristic + 1 > max_length:
                continue
            if next_cost >= costs.get(candidate, max_length + margin * 4):
                continue
            costs[candidate] = next_cost
            previous[candidate] = current
            heapq.heappush(
                queue,
                (
                    next_cost + heuristic,
                    heuristic if prefer_goal else next_cost,
                    next_cost,
                    candidate[0],
                    candidate[1],
                ),
            )
    return []


def _bounded_path_with_underground_once(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    max_length: int,
    max_span: int = 5,
    tunnel_occupancy: set[tuple[int, int, int]] | None = None,
    endpoint_occupancy: set[tuple[int, int, int]] | None = None,
    goal_tiles: set[tuple[int, int]] | None = None,
) -> UndergroundRoute | None:
    start_tile = _tile(start)
    targets = set(goal_tiles or {_tile(goal)})
    if not targets:
        return None
    occupied_tunnels = tunnel_occupancy or set()
    occupied_endpoints = endpoint_occupancy or set()
    margin = 64
    minimum_x = min(start_tile[0], *(tile[0] for tile in targets)) - margin
    maximum_x = max(start_tile[0], *(tile[0] for tile in targets)) + margin
    minimum_y = min(start_tile[1], *(tile[1] for tile in targets)) - margin
    maximum_y = max(start_tile[1], *(tile[1] for tile in targets)) + margin
    goal_min_x = min(tile[0] for tile in targets)
    goal_max_x = max(tile[0] for tile in targets)
    goal_min_y = min(tile[1] for tile in targets)
    goal_max_y = max(tile[1] for tile in targets)
    direction_specs = (
        (1, 0, Direction.EAST),
        (0, 1, Direction.SOUTH),
        (0, -1, Direction.NORTH),
        (-1, 0, Direction.WEST),
    )

    # The third state value is the direction of an underground output. Values
    # above 100 retain that direction for one more surface step so consecutive
    # endpoints cannot pair ambiguously or immediately double back.
    start_state = (start_tile[0], start_tile[1], -1)
    costs = {start_state: 0}
    previous: dict[
        tuple[int, int, int],
        tuple[tuple[int, int, int], str, int | None],
    ] = {}

    def heuristic(tile: tuple[int, int]) -> int:
        delta_x = max(goal_min_x - tile[0], 0, tile[0] - goal_max_x)
        delta_y = max(goal_min_y - tile[1], 0, tile[1] - goal_max_y)
        manhattan = delta_x + delta_y
        return math.ceil((2 * manhattan) / max_span)

    start_heuristic = heuristic(start_tile)
    queue: list[tuple[int, int, int, int, int, int]] = [
        (
            start_heuristic,
            start_heuristic,
            0,
            start_tile[0],
            start_tile[1],
            -1,
        )
    ]

    def tunnel_conflicts(
        state: tuple[int, int, int],
        entrance: tuple[int, int],
        exit_tile: tuple[int, int],
    ) -> bool:
        axis = 0 if entrance[1] == exit_tile[1] else 1
        minimum = min(entrance[axis], exit_tile[axis])
        maximum = max(entrance[axis], exit_tile[axis])
        fixed = entrance[1 - axis]
        candidate_tiles = {
            (
                value if axis == 0 else fixed,
                fixed if axis == 0 else value,
                axis,
            )
            for value in range(minimum, maximum + 1)
        }
        if candidate_tiles & occupied_tunnels:
            return True
        return False

    goal_state: tuple[int, int, int] | None = None
    expansions = 0
    max_expansions = max(
        4096,
        min(131072, max_length * 192),
    )
    while queue:
        _, _, cost, x, y, forced_direction = heapq.heappop(queue)
        current = (x, y, forced_direction)
        if cost != costs.get(current):
            continue
        expansions += 1
        if expansions > max_expansions:
            return None
        if (x, y) in targets:
            goal_state = current
            break
        if cost >= max_length:
            continue

        normal_specs = direction_specs
        cooling_down = forced_direction >= 100
        output_direction = (
            forced_direction - 100
            if cooling_down
            else forced_direction
        )
        if cooling_down:
            reverse_direction = (output_direction + 8) % 16
            normal_specs = tuple(
                spec
                for spec in direction_specs
                if int(spec[2]) != reverse_direction
            )
        elif forced_direction >= 0:
            normal_specs = tuple(
                spec
                for spec in direction_specs
                if int(spec[2]) == forced_direction
            )
        for dx, dy, _ in normal_specs:
            candidate_tile = (x + dx, y + dy)
            parent_record = previous.get(current)
            if (
                parent_record is not None
                and candidate_tile
                == (parent_record[0][0], parent_record[0][1])
            ):
                continue
            if not (
                minimum_x <= candidate_tile[0] <= maximum_x
                and minimum_y <= candidate_tile[1] <= maximum_y
            ):
                continue
            if candidate_tile in blocked and candidate_tile not in targets:
                continue
            candidate = (
                candidate_tile[0],
                candidate_tile[1],
                100 + forced_direction
                if forced_direction >= 0 and not cooling_down
                else -1,
            )
            next_cost = cost + 1
            if next_cost >= costs.get(candidate, max_length + 1):
                continue
            costs[candidate] = next_cost
            previous[candidate] = (current, "surface", None)
            heapq.heappush(
                queue,
                (
                    next_cost + heuristic(candidate_tile),
                    heuristic(candidate_tile),
                    next_cost,
                    candidate_tile[0],
                    candidate_tile[1],
                    candidate[2],
                ),
            )

        if forced_direction != -1:
            continue
        for dx, dy, direction in direction_specs:
            parent_record = previous.get(current)
            if (x, y) != start_tile:
                if parent_record is None:
                    continue
                parent = parent_record[0]
                if (parent[0], parent[1]) != (x - dx, y - dy):
                    continue
            for span in range(2, max_span + 1):
                exit_tile = (x + dx * span, y + dy * span)
                axis = 0 if dy == 0 else 1
                if not (
                    minimum_x <= exit_tile[0] <= maximum_x
                    and minimum_y <= exit_tile[1] <= maximum_y
                ):
                    continue
                if exit_tile in targets:
                    continue
                if exit_tile in blocked and exit_tile not in targets:
                    continue
                if (
                    (x, y, axis) in occupied_endpoints
                    or (exit_tile[0], exit_tile[1], axis)
                    in occupied_endpoints
                ):
                    continue
                if tunnel_conflicts(current, (x, y), exit_tile):
                    continue
                tunnel_tiles = {
                    (x + dx * distance, y + dy * distance)
                    for distance in range(1, span)
                }
                if not (tunnel_tiles & blocked):
                    continue
                candidate = (
                    exit_tile[0],
                    exit_tile[1],
                    int(direction),
                )
                next_cost = cost + 2
                if (
                    next_cost > max_length
                    or next_cost >= costs.get(candidate, max_length + 1)
                ):
                    continue
                costs[candidate] = next_cost
                previous[candidate] = (
                    current,
                    "underground",
                    int(direction),
                )
                heapq.heappush(
                    queue,
                    (
                        next_cost + heuristic(exit_tile),
                        heuristic(exit_tile),
                        next_cost,
                        exit_tile[0],
                        exit_tile[1],
                        int(direction),
                    ),
                )

    if goal_state is None:
        return None
    states = [goal_state]
    transitions: list[tuple[str, int | None]] = []
    while states[-1] != start_state:
        parent, transition, direction = previous[states[-1]]
        transitions.append((transition, direction))
        states.append(parent)
    states.reverse()
    transitions.reverse()

    steps = [
        BeltRouteStep(Position(state[0], state[1]))
        for state in states
    ]
    for index, (transition, direction) in enumerate(transitions):
        if transition != "underground":
            continue
        steps[index] = BeltRouteStep(
            steps[index].position,
            "underground-belt",
            "input",
            direction,
        )
        steps[index + 1] = BeltRouteStep(
            steps[index + 1].position,
            "underground-belt",
            "output",
            direction,
        )
    return UndergroundRoute(tuple(steps))


def _bounded_path_with_underground(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    max_length: int,
    max_span: int = 5,
    tunnel_occupancy: set[tuple[int, int, int]] | None = None,
    endpoint_occupancy: set[tuple[int, int, int]] | None = None,
) -> UndergroundRoute | None:
    return _bounded_path_with_underground_targets(
        start,
        {_tile(goal)},
        blocked,
        max_length,
        max_span=max_span,
        tunnel_occupancy=tunnel_occupancy,
        endpoint_occupancy=endpoint_occupancy,
    )


def _bounded_path_with_underground_to_any(
    start: Position,
    goals: set[tuple[int, int]],
    blocked: set[tuple[int, int]],
    max_length: int,
    max_span: int = 5,
    tunnel_occupancy: set[tuple[int, int, int]] | None = None,
    endpoint_occupancy: set[tuple[int, int, int]] | None = None,
) -> UndergroundRoute | None:
    return _bounded_path_with_underground_targets(
        start,
        goals,
        blocked,
        max_length,
        max_span=max_span,
        tunnel_occupancy=tunnel_occupancy,
        endpoint_occupancy=endpoint_occupancy,
    )


def _bounded_path_with_underground_targets(
    start: Position,
    goals: set[tuple[int, int]],
    blocked: set[tuple[int, int]],
    max_length: int,
    *,
    max_span: int,
    tunnel_occupancy: set[tuple[int, int, int]] | None,
    endpoint_occupancy: set[tuple[int, int, int]] | None,
) -> UndergroundRoute | None:
    targets = set(goals)
    if not targets:
        return None
    retry_blocked = set(blocked)
    start_tile = _tile(start)
    representative = Position(*min(targets, key=lambda tile: (tile[1], tile[0])))

    for _ in range(8):
        route = _bounded_path_with_underground_once(
            start,
            representative,
            retry_blocked,
            max_length,
            max_span=max_span,
            tunnel_occupancy=tunnel_occupancy,
            endpoint_occupancy=endpoint_occupancy,
            goal_tiles=targets,
        )
        if route is None:
            return None

        positions = tuple(_tile(step.position) for step in route.steps)
        first_index: dict[tuple[int, int], int] = {}
        loop: tuple[int, int] | None = None
        for index, position in enumerate(positions):
            if position in first_index:
                loop = (first_index[position], index)
                break
            first_index[position] = index
        if loop is None:
            return route

        counts: dict[tuple[int, int], int] = {}
        for position in positions:
            counts[position] = counts.get(position, 0) + 1
        loop_start, loop_end = loop
        candidates = [
            _tile(step.position)
            for step in route.steps[loop_start + 1 : loop_end]
            if step.entity == "transport-belt"
            and _tile(step.position) != start_tile
            and _tile(step.position) not in targets
            and counts[_tile(step.position)] == 1
        ]
        if not candidates:
            candidates = [
                position
                for position in positions[loop_start + 1 : loop_end]
                if position != start_tile and position not in targets
            ]
        if not candidates:
            return None
        retry_blocked.add(candidates[len(candidates) // 2])

    return None


def _underground_tunnel_occupancy(
    steps: Iterable[BeltRouteStep],
) -> set[tuple[int, int, int]]:
    result: set[tuple[int, int, int]] = set()
    values = tuple(steps)
    for current, following in zip(values, values[1:]):
        if (
            current.entity != "underground-belt"
            or following.entity != "underground-belt"
            or current.belt_to_ground_type != "input"
            or following.belt_to_ground_type != "output"
        ):
            continue
        current_tile = _tile(current.position)
        following_tile = _tile(following.position)
        axis = 0 if current_tile[1] == following_tile[1] else 1
        minimum = min(current_tile[axis], following_tile[axis])
        maximum = max(current_tile[axis], following_tile[axis])
        fixed = current_tile[1 - axis]
        result.update(
            (
                value if axis == 0 else fixed,
                fixed if axis == 0 else value,
                axis,
            )
            for value in range(minimum, maximum + 1)
        )
    return result


def _bounded_path_to_any(
    start: Position,
    goals: set[tuple[int, int]],
    blocked: set[tuple[int, int]],
    max_length: int,
) -> list[Position]:
    if not goals:
        return []
    start_tile = _tile(start)
    if start_tile in goals:
        return [Position(*start_tile)]
    margin = 64
    min_x = min(start_tile[0], *(tile[0] for tile in goals)) - margin
    max_x = max(start_tile[0], *(tile[0] for tile in goals)) + margin
    min_y = min(start_tile[1], *(tile[1] for tile in goals)) - margin
    max_y = max(start_tile[1], *(tile[1] for tile in goals)) + margin

    goal_min_x = min(tile[0] for tile in goals)
    goal_max_x = max(tile[0] for tile in goals)
    goal_min_y = min(tile[1] for tile in goals)
    goal_max_y = max(tile[1] for tile in goals)

    def heuristic(tile: tuple[int, int]) -> int:
        delta_x = max(goal_min_x - tile[0], 0, tile[0] - goal_max_x)
        delta_y = max(goal_min_y - tile[1], 0, tile[1] - goal_max_y)
        return delta_x + delta_y

    queue: list[tuple[int, int, int, int]] = [
        (heuristic(start_tile), 0, *start_tile)
    ]
    costs = {start_tile: 0}
    previous: dict[tuple[int, int], tuple[int, int]] = {}
    while queue:
        _, cost, x, y = heapq.heappop(queue)
        current = (x, y)
        if current in goals:
            path = [current]
            while path[-1] != start_tile:
                path.append(previous[path[-1]])
            path.reverse()
            if len(path) > max_length:
                return []
            return [Position(px, py) for px, py in path]
        if cost != costs.get(current):
            continue
        for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0)):
            candidate = (x + dx, y + dy)
            if not (
                min_x <= candidate[0] <= max_x
                and min_y <= candidate[1] <= max_y
            ):
                continue
            if candidate in blocked and candidate not in goals:
                continue
            next_cost = cost + 1
            if next_cost >= costs.get(
                candidate,
                max_length + margin * 4,
            ):
                continue
            costs[candidate] = next_cost
            previous[candidate] = current
            heapq.heappush(
                queue,
                (
                    next_cost + heuristic(candidate),
                    next_cost,
                    candidate[0],
                    candidate[1],
                ),
            )
    return []


def _bounded_path_via(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    max_length: int,
    variant: int,
    *,
    prefer_goal: bool = False,
) -> list[Position]:
    if variant == 0:
        return _bounded_path(
            start,
            goal,
            blocked,
            max_length,
            prefer_goal=prefer_goal,
        )

    start_x, start_y = _tile(start)
    goal_x, goal_y = _tile(goal)
    sign_x = 1 if goal_x >= start_x else -1
    sign_y = 1 if goal_y >= start_y else -1
    mid_x = (start_x + goal_x) // 2
    mid_y = (start_y + goal_y) // 2
    direct_steps = abs(goal_x - start_x) + abs(goal_y - start_y)
    detour_budget = max(0, max_length - direct_steps - 1)
    perimeter_offset = max(
        1,
        min(
            _route_search_margin(
                (start_x, start_y),
                (goal_x, goal_y),
                max_length,
            )
            - 16,
            detour_budget // 2,
        ),
    )
    waypoints = {
        1: (goal_x - sign_x * 8, start_y),
        2: (start_x, goal_y - sign_y * 8),
        3: (
            mid_x,
            min(start_y, goal_y) - perimeter_offset,
        ),
        4: (
            mid_x,
            max(start_y, goal_y) + perimeter_offset,
        ),
        5: (
            min(start_x, goal_x) - perimeter_offset,
            mid_y,
        ),
        6: (
            max(start_x, goal_x) + perimeter_offset,
            mid_y,
        ),
    }
    waypoint = waypoints[variant]
    if waypoint in blocked:
        return []
    first = _bounded_path(
        start,
        Position(*waypoint),
        blocked,
        max_length,
        prefer_goal=prefer_goal,
    )
    if not first:
        return []
    first_tiles = {_tile(position) for position in first[:-1]}
    second = _bounded_path(
        Position(*waypoint),
        goal,
        blocked | first_tiles,
        max_length - len(first) + 1,
        prefer_goal=prefer_goal,
    )
    if not second:
        return []
    path = first + second[1:]
    return path if len(path) <= max_length else []


def _add_belt_path(add, path: list[Position], role: str, source_action: str) -> None:
    previous_action = source_action
    for index, position in enumerate(path):
        if index + 1 < len(path):
            direction = _direction_between(_tile(position), _tile(path[index + 1]))
        elif index > 0:
            direction = _direction_between(_tile(path[index - 1]), _tile(position))
        else:
            direction = Direction.EAST
        previous_action = add(
            "transport-belt",
            "transport-belt",
            position,
            direction,
            role,
            depends_on=(previous_action,),
        )


def _bounded_wire_path(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    max_wire_distance: float,
    bounds: tuple[int, int, int, int],
) -> list[Position]:
    start_tile = _tile(start)
    goal_tile = _tile(goal)
    left, top, right, bottom = bounds
    if max_wire_distance < 1:
        return []
    maximum_offset = math.floor(max_wire_distance)
    offsets = sorted(
        (
            (dx, dy)
            for dx in range(-maximum_offset, maximum_offset + 1)
            for dy in range(-maximum_offset, maximum_offset + 1)
            if (dx or dy)
            and math.hypot(dx, dy) <= max_wire_distance
        ),
        key=lambda value: (
            math.hypot(value[0], value[1]),
            value[1],
            value[0],
        ),
    )
    costs = {start_tile: 0}
    previous: dict[tuple[int, int], tuple[int, int]] = {}

    def heuristic(tile: tuple[int, int]) -> int:
        return math.ceil(
            math.hypot(
                goal_tile[0] - tile[0],
                goal_tile[1] - tile[1],
            )
            / max_wire_distance
        )

    queue: list[tuple[int, int, int, int]] = [
        (heuristic(start_tile), 0, start_tile[1], start_tile[0])
    ]
    while queue:
        _, cost, y, x = heapq.heappop(queue)
        current = (x, y)
        if cost != costs.get(current):
            continue
        if current == goal_tile:
            path = [current]
            while path[-1] != start_tile:
                path.append(previous[path[-1]])
            path.reverse()
            return [Position(px, py) for px, py in path]
        for dx, dy in offsets:
            candidate = (x + dx, y + dy)
            if not (
                left <= candidate[0] <= right
                and top <= candidate[1] <= bottom
            ):
                continue
            if candidate in blocked and candidate != goal_tile:
                continue
            next_cost = cost + 1
            if next_cost >= costs.get(candidate, math.inf):
                continue
            costs[candidate] = next_cost
            previous[candidate] = current
            heapq.heappush(
                queue,
                (
                    next_cost + heuristic(candidate),
                    next_cost,
                    candidate[1],
                    candidate[0],
                ),
            )
    return []


def _straight_pole_chain(start: Position, goal: Position, spacing: float) -> list[Position]:
    distance = _distance(start, goal)
    if distance <= spacing:
        return [goal]
    count = math.ceil(distance / spacing)
    return [
        Position(
            round(start.x + (goal.x - start.x) * index / count),
            round(start.y + (goal.y - start.y) * index / count),
        )
        for index in range(1, count + 1)
    ]


def _make_work_packages(
    actions: list[PlanAction],
    catalog: PrototypeCatalog,
    origin: Position,
    package_count: int,
) -> list[WorkPackage]:
    _validate_action_dependencies(actions)
    dependency_depths = {action.id: 0 for action in actions}
    remaining_dependencies = {
        action.id: len(action.depends_on)
        for action in actions
    }
    dependents: dict[str, list[str]] = defaultdict(list)
    for action in actions:
        for dependency in action.depends_on:
            dependents[dependency].append(action.id)
    ready_ids = sorted(
        action_id
        for action_id, count in remaining_dependencies.items()
        if count == 0
    )
    while ready_ids:
        next_ready_ids: list[str] = []
        for action_id in ready_ids:
            for dependent_id in sorted(dependents[action_id]):
                dependency_depths[dependent_id] = max(
                    dependency_depths[dependent_id],
                    dependency_depths[action_id] + 1,
                )
                remaining_dependencies[dependent_id] -= 1
                if remaining_dependencies[dependent_id] == 0:
                    next_ready_ids.append(dependent_id)
        ready_ids = sorted(next_ready_ids)

    anchor_actions = [
        action
        for action in actions
        if action.type in {"build", "launch_rocket"}
        and action.payload.get("position")
    ]
    if not anchor_actions:
        return []
    positioned_actions = [
        action
        for action in actions
        if action.type in {
            "build",
            "set_recipe",
            "gather_resource",
            "register_input",
            "register_supply",
            "set_station_name",
            "fuel_train",
            "configure_train",
            "launch_rocket",
        }
        and action.payload.get("position")
    ]
    positions = [
        Position.from_dict(action.payload.get("position"))
        for action in anchor_actions
    ]
    span_x = max(position.x for position in positions) - min(position.x for position in positions)
    span_y = max(position.y for position in positions) - min(position.y for position in positions)
    count = min(max(1, package_count), len(anchor_actions))
    block_groups: dict[str, list[PlanAction]] = defaultdict(list)
    unassigned: list[PlanAction] = []
    for action in positioned_actions:
        block_id = str(action.payload.get("block_id", ""))
        if block_id:
            block_groups[block_id].append(action)
        else:
            unassigned.append(action)

    if block_groups and len(block_groups) < count:
        block_groups = {}
        unassigned = []
    if block_groups:
        count = min(count, len(block_groups))
    groups: list[list[PlanAction]] = [[] for _ in range(count)]
    if block_groups:
        ordered_blocks = sorted(
            block_groups,
            key=lambda block_id: (
                sum(
                    (
                        Position.from_dict(action.payload["position"]).x
                        if span_x >= span_y
                        else Position.from_dict(action.payload["position"]).y
                    )
                    for action in block_groups[block_id]
                )
                / len(block_groups[block_id]),
                block_id,
            ),
        )
        prefix_weights = [0]
        for block_id in ordered_blocks:
            prefix_weights.append(
                prefix_weights[-1] + len(block_groups[block_id])
            )
        boundaries = [0]
        for package_index in range(count):
            start = boundaries[-1]
            if package_index == count - 1:
                end = len(ordered_blocks)
            else:
                remaining_packages = count - package_index - 1
                minimum_end = start + 1
                maximum_end = len(ordered_blocks) - remaining_packages
                target_weight = (
                    prefix_weights[-1]
                    * (package_index + 1)
                    / count
                )
                end = min(
                    range(minimum_end, maximum_end + 1),
                    key=lambda candidate: (
                        abs(
                            prefix_weights[candidate]
                            - target_weight
                        ),
                        candidate,
                    ),
                )
            boundaries.append(end)
            for block_id in ordered_blocks[start:end]:
                groups[package_index].extend(block_groups[block_id])
        for action in unassigned:
            position = Position.from_dict(action.payload["position"])
            package_index = min(
                range(count),
                key=lambda index: (
                    min(
                        (
                            _distance(
                                position,
                                Position.from_dict(value.payload["position"]),
                            )
                            for value in groups[index]
                        ),
                        default=math.inf,
                    ),
                    index,
                ),
            )
            groups[package_index].append(action)
    else:
        positioned_actions.sort(
            key=lambda action: (
                Position.from_dict(action.payload["position"]).x
                if span_x >= span_y
                else Position.from_dict(action.payload["position"]).y,
                Position.from_dict(action.payload["position"]).y
                if span_x >= span_y
                else Position.from_dict(action.payload["position"]).x,
                action.id,
            )
        )
        for index in range(count):
            start = math.floor(index * len(positioned_actions) / count)
            end = math.floor((index + 1) * len(positioned_actions) / count)
            groups[index].extend(positioned_actions[start:end])

    packages: list[WorkPackage] = []
    dependent_counts: Counter[str] = Counter(
        dependency
        for action in positioned_actions
        for dependency in action.depends_on
    )
    for index, group in enumerate(groups, start=1):
        ordered: list[PlanAction] = []
        remaining = list(group)
        group_ids = {action.id for action in group}
        completed_ids: set[str] = set()
        cursor = origin
        while remaining:
            ready = [
                action
                for action in remaining
                if all(
                    dependency not in group_ids or dependency in completed_ids
                    for dependency in action.depends_on
                )
            ]
            if not ready:
                raise ValueError(
                    f"package-{index} contains an unsatisfied dependency cycle"
                )
            ready.sort(
                key=lambda action: (
                    dependency_depths[action.id],
                    sum(
                        dependency not in group_ids
                        for dependency in action.depends_on
                    ),
                    -dependent_counts[action.id],
                    int(action.payload.get("graph_depth", 0)),
                    _distance(cursor, Position.from_dict(action.payload["position"])),
                    action.id,
                )
            )
            action = ready[0]
            remaining.remove(action)
            ordered.append(action)
            completed_ids.add(action.id)
            cursor = Position.from_dict(action.payload["position"])
        manifest: Counter[str] = Counter()
        for action in ordered:
            if action.type == "build":
                item = str(
                    action.payload.get("item") or action.payload.get("entity")
                )
                manifest[item] += 1
            elif action.type == "fuel_train":
                item = str(action.payload.get("item") or "coal")
                manifest[item] += max(
                    1,
                    int(action.payload.get("count") or 100),
                )
        batches: list[tuple[str, ...]] = []
        current: list[str] = []
        current_counts: Counter[str] = Counter()
        current_requires_external_dependencies = False
        for action in ordered:
            external_dependencies = tuple(
                sorted(
                    dependency
                    for dependency in action.depends_on
                    if dependency not in group_ids
                )
            )
            requires_external_dependencies = bool(external_dependencies)
            if (
                current
                and requires_external_dependencies
                != current_requires_external_dependencies
            ):
                batches.append(tuple(current))
                current = []
                current_counts.clear()
            if not current:
                current_requires_external_dependencies = (
                    requires_external_dependencies
                )
            item = str(action.payload.get("item") or action.payload.get("entity"))
            candidate_counts = current_counts.copy()
            if action.type == "build":
                candidate_counts[item] += 1
            elif action.type == "fuel_train":
                item = str(action.payload.get("item") or "coal")
                candidate_counts[item] += max(
                    1,
                    int(action.payload.get("count") or 100),
                )
            slots = sum(
                math.ceil(amount / catalog.stack_size(name))
                for name, amount in candidate_counts.items()
            )
            if current and slots > 40:
                batches.append(tuple(current))
                current = []
                current_counts.clear()
                current_requires_external_dependencies = (
                    requires_external_dependencies
                )
            current.append(action.id)
            if action.type == "build":
                current_counts[item] += 1
            elif action.type == "fuel_train":
                current_counts[item] += max(
                    1,
                    int(action.payload.get("count") or 100),
                )
        if current:
            batches.append(tuple(current))
        packages.append(
            WorkPackage(
                id=f"package-{index}",
                action_ids=tuple(action.id for action in ordered),
                required_items=dict(manifest),
                supply_batches=tuple(batches),
            )
        )
    return packages


def _validate_action_dependencies(actions: Iterable[PlanAction]) -> None:
    action_list = list(actions)
    action_by_id = {action.id: action for action in action_list}
    if len(action_by_id) != len(action_list):
        raise ValueError("plan action IDs must be unique")
    missing = sorted(
        {
            dependency
            for action in action_by_id.values()
            for dependency in action.depends_on
            if dependency not in action_by_id
        }
    )
    if missing:
        raise ValueError(
            "plan action dependencies reference missing IDs: " + ", ".join(missing)
        )
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(action_id: str) -> None:
        if action_id in visited:
            return
        if action_id in visiting:
            raise ValueError(f"plan action dependency cycle includes {action_id}")
        visiting.add(action_id)
        for dependency in action_by_id[action_id].depends_on:
            visit(dependency)
        visiting.remove(action_id)
        visited.add(action_id)

    for action_id in sorted(action_by_id):
        visit(action_id)


def _validate_material_flows(
    actions: Iterable[PlanAction],
    flows: Iterable[MaterialFlow],
) -> None:
    action_by_id = {action.id: action for action in actions}
    material_by_belt_tile: dict[tuple[int, int], str] = {}
    for flow in flows:
        ordered_belts: list[PlanAction] = []
        for action_id in flow.action_ids:
            action = action_by_id.get(action_id)
            if action is None:
                raise ValueError(
                    f"material flow {flow.id} references missing action {action_id}"
                )
            if action.payload.get("entity") in {
                "transport-belt",
                "underground-belt",
            }:
                ordered_belts.append(action)
        if not ordered_belts:
            raise ValueError(f"material flow {flow.id} has no transport belt actions")
        inter_port_belts = [
            action
            for action in ordered_belts
            if action.payload.get("template_role")
            == "inter-port-route"
            and ":internal:" not in str(
                action.payload.get("flow_id", "")
            )
        ]
        route_groups: dict[str, list[PlanAction]] = {}
        for action in inter_port_belts:
            route_groups.setdefault(
                str(action.payload.get("flow_id", "")),
                [],
            ).append(action)
        bounded_routes = tuple(route_groups.values()) or (ordered_belts,)
        for detour_belts in bounded_routes:
            route_start = Position.from_dict(
                detour_belts[0].payload.get("position")
            )
            route_end = Position.from_dict(
                detour_belts[-1].payload.get("position")
            )
            if len(detour_belts) > _maximum_route_tiles(
                route_start,
                route_end,
            ):
                raise ValueError(
                    f"material flow {flow.id} route "
                    f"{detour_belts[0].payload.get('flow_id', '')} uses "
                    f"{len(detour_belts)} belts for a disproportionately "
                    "long detour"
                )
        for belt in ordered_belts:
            tile = _tile(Position.from_dict(belt.payload.get("position")))
            existing_item = material_by_belt_tile.get(tile)
            if existing_item is not None and existing_item != flow.item:
                raise ValueError(
                    f"belt tile {tile[0]},{tile[1]} mixes "
                    f"{existing_item} with {flow.item}"
                )
            material_by_belt_tile[tile] = flow.item
        for current, following in zip(ordered_belts, ordered_belts[1:]):
            current_tile = _tile(Position.from_dict(current.payload.get("position")))
            following_tile = _tile(Position.from_dict(following.payload.get("position")))
            current_entity = str(current.payload.get("entity", ""))
            following_entity = str(following.payload.get("entity", ""))
            if (
                current_entity == "underground-belt"
                and following_entity == "underground-belt"
                and current.payload.get("belt_to_ground_type") == "input"
                and following.payload.get("belt_to_ground_type") == "output"
            ):
                expected_direction = int(
                    current.payload.get("direction", Direction.NORTH)
                )
                actual_direction = int(
                    following.payload.get("direction", Direction.NORTH)
                )
                delta_x = following_tile[0] - current_tile[0]
                delta_y = following_tile[1] - current_tile[1]
                distance_tiles = abs(delta_x) + abs(delta_y)
                if (
                    expected_direction != actual_direction
                    or distance_tiles < 2
                    or distance_tiles > 5
                    or _direction_between(
                        current_tile,
                        following_tile,
                    )
                    != expected_direction
                ):
                    raise ValueError(
                        f"material flow {flow.id} has an invalid "
                        "underground-belt pair"
                    )
                continue
            if (
                abs(current_tile[0] - following_tile[0])
                + abs(current_tile[1] - following_tile[1])
                != 1
            ):
                raise ValueError(
                    f"material flow {flow.id} has non-adjacent belt actions "
                    f"{current.id} and {following.id}"
                )
            expected_direction = _direction_between(current_tile, following_tile)
            actual_direction = int(current.payload.get("direction", Direction.NORTH))
            if actual_direction != expected_direction:
                raise ValueError(
                    f"material flow {flow.id} belt {current.id} points "
                    f"{actual_direction}, expected {expected_direction}"
                )


def _validate_dedicated_belt_connections(actions: Iterable[PlanAction]) -> None:
    belt_by_tile = {
        _tile(Position.from_dict(action.payload.get("position"))): action
        for action in actions
        if action.payload.get("entity")
        in {"transport-belt", "underground-belt"}
    }
    for tile, action in belt_by_tile.items():
        material = str(action.payload.get("material_item", ""))
        if (
            action.payload.get("entity") == "underground-belt"
            and action.payload.get("belt_to_ground_type") == "input"
        ):
            continue
        offset = _belt_direction_offset(
            int(action.payload.get("direction", Direction.NORTH))
        )
        if not material or offset is None:
            continue
        following = belt_by_tile.get((tile[0] + offset[0], tile[1] + offset[1]))
        if following is None:
            continue
        following_material = str(following.payload.get("material_item", ""))
        if following_material and following_material != material:
            raise LayoutTopologyError(
                f"belt connection {action.id} -> {following.id} mixes "
                f"{material} with {following_material}"
            )


def _belt_direction_offset(direction: int) -> tuple[int, int] | None:
    return {
        int(Direction.NORTH): (0, -1),
        int(Direction.EAST): (1, 0),
        int(Direction.SOUTH): (0, 1),
        int(Direction.WEST): (-1, 0),
    }.get(direction)


def measured_rate_per_minute(
    start_count: float,
    end_count: float,
    elapsed_ticks: int,
) -> float:
    if elapsed_ticks <= 0:
        return 0.0
    return max(0.0, end_count - start_count) * 3600 / elapsed_ticks


def _infer_target_item(text: str) -> str:
    normalized = text.lower()
    aliases = {
        "red science": "automation-science-pack",
        "automation science": "automation-science-pack",
        "green science": "logistic-science-pack",
        "logistic science": "logistic-science-pack",
        "blue science": "chemical-science-pack",
        "chemical science": "chemical-science-pack",
        "purple science": "production-science-pack",
        "production science": "production-science-pack",
        "yellow science": "utility-science-pack",
        "utility science": "utility-science-pack",
        "space science": "space-science-pack",
        "metallurgic science": "metallurgic-science-pack",
        "electromagnetic science": "electromagnetic-science-pack",
        "agricultural science": "agricultural-science-pack",
        "cryogenic science": "cryogenic-science-pack",
        "promethium science": "promethium-science-pack",
        "iron plate": "iron-plate",
        "copper plate": "copper-plate",
        "steel": "steel-plate",
        "processing unit": "processing-unit",
        "low density structure": "low-density-structure",
        "rocket fuel": "rocket-fuel",
    }
    for phrase, item in aliases.items():
        if phrase in normalized:
            return item
    item_match = re.search(r"(?:produce|make|build|expand)\s+([a-z][a-z0-9 -]{2,40})", normalized)
    if item_match:
        return item_match.group(1).strip().replace(" ", "-")
    return "automation-science-pack"


def _infer_target_rate(text: str) -> float:
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:\/\s*m|spm|per\s+minute)", text.lower())
    return float(match.group(1)) if match else 0.0


def _solid_candidate_anchors(
    goal: GoalSpec,
    anchor: Position,
    nodes: list[ProductionNode],
    endpoints: tuple[InputEndpoint, ...],
    allocations: tuple[InputAllocation, ...],
    column_spacing: int,
    power_anchor: Position,
) -> tuple[Position, ...]:
    bounds = goal.constraints.get("construction_bounds")
    depths, depth_x_offsets, machine_span = _solid_depth_layout(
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
        candidates = [
            anchor.offset(x, y)
            for x, y in offsets
        ]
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

    blocked = _site_blocker_tiles(
        goal.constraints.get("site_blockers") or []
    )
    blocked.update(
        _site_belt_exit_tiles(
            goal.constraints.get("site_blockers") or []
        )
    )
    allocated_ids = {
        allocation.endpoint_id
        for allocation in allocations
        if allocation.allocated_rate_per_minute > 0
    }
    sources = [
        endpoint
        for endpoint in endpoints
        if endpoint.id in allocated_ids
    ]
    produced_items = {
        product.name
        for node in nodes
        for product in node.recipe.products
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
                    _distance(candidate.offset(*target_offset), source.position)
                    for target_offset in target_offsets_by_item.get(
                        source.item,
                        {(0, 0)},
                    )
                ),
                default=_distance(candidate, source.position),
            )
            for source in sources
        )
        layout_center = candidate.offset(machine_span / 2, 0)
        return (
            float(blocker_count),
            float(clearance_blocker_count),
            source_distance + _distance(layout_center, power_anchor),
            _distance(candidate, anchor),
            candidate.y,
            candidate.x,
        )

    return tuple(sorted(candidates, key=score))


def _solid_depth_layout(
    nodes: list[ProductionNode],
    column_spacing: int,
) -> tuple[dict[str, int], dict[int, int], int]:
    product_node = {
        product.name: node
        for node in nodes
        for product in node.recipe.products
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
            raise ValueError(
                f"cyclic recipe dependency at {node.recipe.name}"
            )
        upstream = [
            product_node[ingredient.name]
            for ingredient in node.recipe.ingredients
            if ingredient.name in product_node
        ]
        value = 0 if not upstream else 1 + max(
            depth(item, path | {node.recipe.name})
            for item in upstream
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


def _validate_actions_in_bounds(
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


def _construction_boundary_tiles(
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
    boundary = {
        (x, y)
        for x in range(left, right + 1)
        for y in (top, bottom)
    }
    boundary.update(
        (x, y)
        for x in (left, right)
        for y in range(top + 1, bottom)
    )
    return boundary


def _select_anchor(goal: GoalSpec, snapshot: WorldSnapshot) -> Position:
    player = next((item for item in snapshot.players if item.index == goal.player_index), None)
    if player is None and snapshot.players:
        player = snapshot.players[0]
    position = player.position if player else Position(0, 0)
    grid = 2 if "platform" not in goal.surface else 1
    offset_x = float(goal.constraints.get("anchor_offset_x", 0))
    offset_y = float(goal.constraints.get("anchor_offset_y", 0))
    return Position(
        round((position.x + 16 + offset_x) / grid) * grid,
        round((position.y + offset_y) / grid) * grid,
    )


def _fallback_entity(target_item: str, surface: str) -> str:
    if "platform" in surface:
        return "crusher"
    if "agricultural" in target_item or surface == "gleba":
        return "biochamber"
    if target_item in {"iron-plate", "copper-plate", "steel-plate"}:
        return "electric-furnace"
    if target_item in {"plastic-bar", "sulfur", "sulfuric-acid"}:
        return "chemical-plant"
    return "assembling-machine-2"
