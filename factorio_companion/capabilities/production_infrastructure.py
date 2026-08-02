from __future__ import annotations

import math
from itertools import permutations
from typing import Any

from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.world import (
    InputEndpoint,
)
from factorio_companion.contracts.models.mission import (
    MissionState,
)
from factorio_companion.contracts.models.planning import (
    InputAllocation,
)
from factorio_companion.geometry.fluid_routing import fluid_connection_points
from factorio_companion.geometry.routing import (
    bounded_path_to_any,
    direction_between,
    maximum_route_tiles,
)
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog

from .site_support import distance_squared, position_tile, wire_chain_points


class ProductionInfrastructure:
    def __init__(
        self,
        mission: MissionState,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
    ) -> None:
        self.mission = mission
        self.snapshot = snapshot
        self.catalog = catalog

    def machine(self, name: str):
        machine = self.catalog.machines.get(name)
        if machine is None or not machine.available:
            raise MissionStrategyRequired(
                f"{name} is not a currently available crafting machine"
            )
        return machine

    def endpoints(self, item: str = "") -> tuple[InputEndpoint, ...]:
        return tuple(
            sorted(
                (
                    InputEndpoint.from_dict(value)
                    for value in self.snapshot.input_endpoints
                    if str(value.get("force", "")) == self.mission.spec.force
                    and str(value.get("surface", ""))
                    in self.mission.envelope.approved_surfaces
                    and (not item or str(value.get("item", "")) == item)
                ),
                key=lambda endpoint: (
                    endpoint.item,
                    endpoint.position.y,
                    endpoint.position.x,
                    endpoint.id,
                ),
            )
        )

    def select_anchor(
        self,
        sizing: dict[str, Any],
        blocked: set[tuple[int, int]],
        preferred: Position | None = None,
    ) -> Position:
        zone = self.mission.envelope.expansion_zones[0]
        bounds = dict(zone.get("area") or zone)
        left = math.floor(float(bounds["left_top_x"])) + 8
        top = math.floor(float(bounds["left_top_y"])) + 8
        right = math.ceil(float(bounds["right_bottom_x"])) - 8
        bottom = math.ceil(float(bounds["right_bottom_y"])) - 8
        width = max(1, sizing["refinery_count"] - 1) * 10 + 8
        height = sum(sizing["machine_counts"].values()) * 8 + 24
        center_x = (left + right - width) / 2
        center_y = (top + bottom - height) / 2
        preferred_x = (
            min(right - width, max(left, preferred.x))
            if preferred is not None
            else center_x
        )
        preferred_y = (
            min(bottom - height, max(top, preferred.y))
            if preferred is not None
            else center_y
        )
        candidates = [
            Position(
                math.floor(base_x + offset_x) + 0.5,
                math.floor(base_y + offset_y) + 0.5,
            )
            for base_x, base_y in (
                (preferred_x, preferred_y),
                (center_x, center_y),
            )
            for offset_y in (0, -48, 48, -96, 96)
            for offset_x in (0, 48, -48, 96, -96)
        ]
        for candidate in candidates:
            if (
                candidate.x < left
                or candidate.y < top
                or candidate.x + width > right
                or candidate.y + height > bottom
            ):
                continue
            footprint = {
                (x, y)
                for x in range(
                    math.floor(candidate.x) - 4,
                    math.ceil(candidate.x + width) + 5,
                )
                for y in range(
                    math.floor(candidate.y) - 5,
                    math.ceil(candidate.y + height) + 5,
                )
            }
            if not footprint & blocked:
                return candidate
        raise MissionStrategyRequired(
            "no open anchor in the approved zone fits fluid chemistry"
        )

    def recipe_fluid_port(
        self,
        machine,
        recipe,
        fluid: str,
        position: Position,
        *,
        production_type: str,
        prefer: str,
        direction: int = Direction.NORTH,
    ) -> Position:
        return self.recipe_fluid_connection(
            machine,
            recipe,
            fluid,
            position,
            production_type=production_type,
            prefer=prefer,
            direction=direction,
        )[0]

    def recipe_fluid_connection(
        self,
        machine,
        recipe,
        fluid: str,
        position: Position,
        *,
        production_type: str,
        prefer: str,
        direction: int = Direction.NORTH,
    ) -> tuple[Position, int]:
        values = recipe.ingredients if production_type == "input" else recipe.products
        fluid_values = [value for value in values if value.type == "fluid"]
        matching = [
            (index, value)
            for index, value in enumerate(fluid_values)
            if value.name == fluid
        ]
        if len(matching) != 1:
            raise MissionStrategyRequired(
                f"recipe {recipe.name} has no unique {fluid} {production_type} port"
            )
        ordinal, value = matching[0]
        boxes = sorted(
            (
                box
                for box in machine.fluidboxes
                if box.production_type == production_type
            ),
            key=lambda box: box.index,
        )
        fluidbox_index = int(value.fluidbox_index or 0)
        if fluidbox_index > 0:
            ordinal = fluidbox_index - 1
            if ordinal >= len(boxes):
                raise MissionStrategyRequired(
                    f"{machine.name} has no {production_type} fluidbox "
                    f"{fluidbox_index} for {recipe.name} {fluid}"
                )
            fluidbox_index = boxes[ordinal].index
        else:
            if ordinal >= len(boxes):
                raise MissionStrategyRequired(
                    f"{machine.name} has no fluidbox for {recipe.name} {fluid}"
                )
            fluidbox_index = boxes[ordinal].index
        points = fluid_connection_points(
            machine,
            position,
            direction=direction,
            production_type=production_type,
            fluidbox_index=fluidbox_index,
        )
        selected = self.preferred_port(
            tuple(point for point, _ in points),
            position,
            prefer,
        )
        return next(point for point in points if point[0] == selected)

    def entity_fluid_port(
        self,
        entity,
        position: Position,
        direction: int,
        production_type: str,
        prefer: str,
    ) -> Position:
        return self.entity_fluid_connection(
            entity,
            position,
            direction,
            production_type,
            prefer,
        )[0]

    def entity_fluid_connection(
        self,
        entity,
        position: Position,
        direction: int,
        production_type: str,
        prefer: str,
    ) -> tuple[Position, int]:
        points = fluid_connection_points(
            entity,
            position,
            direction=direction,
            production_type=production_type,
        )
        selected = self.preferred_port(
            tuple(point for point, _ in points),
            position,
            prefer,
        )
        return next(point for point in points if point[0] == selected)

    @staticmethod
    def preferred_port(
        ports: tuple[Position, ...],
        center: Position,
        prefer: str,
    ) -> Position:
        if not ports:
            raise MissionStrategyRequired(
                "a required live prototype exposes no routable fluid port"
            )
        key = {
            "north": lambda value: (
                value.y,
                abs(value.x - center.x),
                value.x,
            ),
            "south": lambda value: (
                -value.y,
                abs(value.x - center.x),
                value.x,
            ),
            "west": lambda value: (
                value.x,
                abs(value.y - center.y),
                value.y,
            ),
            "east": lambda value: (
                -value.x,
                abs(value.y - center.y),
                value.y,
            ),
        }.get(
            prefer,
            lambda value: (
                distance_squared(value, center),
                value.y,
                value.x,
            ),
        )
        return min(ports, key=key)

    @staticmethod
    def port_clearance(
        port: Position,
        direction: int,
    ) -> tuple[Position, ...]:
        offset_x, offset_y = {
            Direction.NORTH: (0, -1),
            Direction.EAST: (1, 0),
            Direction.SOUTH: (0, 1),
            Direction.WEST: (-1, 0),
        }.get(int(direction), (0, 0))
        if offset_x == 0 and offset_y == 0:
            raise MissionStrategyRequired(
                f"unsupported fluid connection direction {direction}"
            )
        return (
            port.offset(offset_x, offset_y),
            port.offset(offset_x * 2, offset_y * 2),
        )

    def refinery_direction(
        self,
        machine,
        recipe,
        source_vector: Position,
    ) -> int:
        center = Position(0, 0)
        candidates = []
        for direction in (
            Direction.NORTH,
            Direction.EAST,
            Direction.SOUTH,
            Direction.WEST,
        ):
            _, input_direction = self.recipe_fluid_connection(
                machine,
                recipe,
                "crude-oil",
                center,
                production_type="input",
                prefer="nearest",
                direction=direction,
            )
            _, output_direction = self.recipe_fluid_connection(
                machine,
                recipe,
                "petroleum-gas",
                center,
                production_type="output",
                prefer="nearest",
                direction=direction,
            )
            input_x, input_y = {
                Direction.NORTH: (0, -1),
                Direction.EAST: (1, 0),
                Direction.SOUTH: (0, 1),
                Direction.WEST: (-1, 0),
            }[input_direction]
            output_x, output_y = {
                Direction.NORTH: (0, -1),
                Direction.EAST: (1, 0),
                Direction.SOUTH: (0, 1),
                Direction.WEST: (-1, 0),
            }[output_direction]
            score = (
                input_x * source_vector.x
                + input_y * source_vector.y
                - output_x * source_vector.x
                - output_y * source_vector.y
            )
            candidates.append((score, -direction, direction))
        return max(candidates)[-1]

    @staticmethod
    def select_crude_wells(
        samples: list[Position],
        count: int,
        blocked: set[tuple[int, int]],
        *,
        reference: Position | None = None,
    ) -> list[Position]:
        selected: list[Position] = []
        for sample in sorted(
            samples,
            key=lambda value: (
                (distance_squared(value, reference) if reference is not None else 0),
                value.y,
                value.x,
            ),
        ):
            position = Position(
                math.floor(sample.x) + 0.5,
                math.floor(sample.y) + 0.5,
            )
            tile_x, tile_y = position_tile(position)
            footprint = {
                (x, y)
                for x in range(tile_x - 1, tile_x + 2)
                for y in range(tile_y - 1, tile_y + 2)
            }
            if footprint & blocked:
                continue
            if any(
                max(
                    abs(position.x - prior.x),
                    abs(position.y - prior.y),
                )
                < 4
                for prior in selected
            ):
                continue
            selected.append(position)
            if len(selected) == count:
                return selected
        raise MissionStrategyRequired(
            f"could not place {count} non-overlapping pumpjacks on surveyed wells"
        )

    def add_power_network(
        self,
        targets: list[tuple[Position, float]],
        power_anchor: Position,
        pole_name: str,
        blocked_world: set[tuple[int, int]],
        occupied: set[tuple[int, int]],
        belt_tiles: set[tuple[int, int]],
        add_build,
    ) -> None:
        pole = self.catalog.entities.get(pole_name)
        wire_distance = max(
            4.0,
            (pole.max_wire_distance if pole else 7.5) - 0.5,
        )
        supply = max(
            2.5,
            pole.supply_area_distance if pole else 2.5,
        )
        network: list[tuple[Position, str]] = [(power_anchor, "")]
        forbidden = blocked_world | occupied | belt_tiles
        for target, footprint_allowance in sorted(
            targets,
            key=lambda value: (value[0].y, value[0].x, value[1]),
        ):
            coverage = supply + footprint_allowance
            if any(
                abs(position.x - target.x) <= coverage
                and abs(position.y - target.y) <= coverage
                for position, _ in network
            ):
                continue
            radius = math.ceil(coverage)
            destinations = sorted(
                (
                    target.offset(offset_x, offset_y)
                    for offset_x in range(-radius, radius + 1)
                    for offset_y in range(-radius, radius + 1)
                    if max(abs(offset_x), abs(offset_y)) <= coverage
                    and position_tile(target.offset(offset_x, offset_y))
                    not in forbidden
                ),
                key=lambda destination: (
                    min(distance_squared(source, destination) for source, _ in network),
                    distance_squared(destination, target),
                    destination.y,
                    destination.x,
                ),
            )
            selected = None
            for destination in destinations:
                for source, previous in sorted(
                    network,
                    key=lambda value: (
                        distance_squared(value[0], destination),
                        value[0].y,
                        value[0].x,
                    ),
                ):
                    pole_points = wire_chain_points(
                        source,
                        destination,
                        forbidden,
                        wire_distance,
                    )
                    if pole_points:
                        selected = (pole_points, previous)
                        break
                if selected is not None:
                    break
            if selected is None:
                raise MissionStrategyRequired(
                    f"no routed electric-pole chain covers {target.x:g},{target.y:g}"
                )
            pole_points, previous = selected
            for snapped in pole_points:
                if position_tile(snapped) in forbidden:
                    raise MissionStrategyRequired(
                        "could not route a collision-free fluid-stage power chain"
                    )
                action_id = add_build(
                    pole_name,
                    snapped,
                    Direction.NORTH,
                    "fluid-chemistry-power",
                    "fluid-chemistry-power",
                    depends_on=((previous,) if previous else ()),
                )
                forbidden.add(position_tile(snapped))
                network.append((snapped, action_id))
                previous = action_id

    def component_anchor(
        self,
        blocked: set[tuple[int, int]],
        *,
        width: int,
        height: int,
        preferred: Position | None = None,
    ) -> Position:
        zone = self.mission.envelope.expansion_zones[0]
        bounds = dict(zone.get("area") or zone)
        left = math.floor(float(bounds["left_top_x"])) + 8
        top = math.floor(float(bounds["left_top_y"])) + 8
        right = math.ceil(float(bounds["right_bottom_x"])) - width - 8
        bottom = math.ceil(float(bounds["right_bottom_y"])) - height - 8
        if right < left or bottom < top:
            raise MissionStrategyRequired(
                "the approved zone is too small for sulfuric electronics"
            )
        center = preferred or Position(
            (left + right) / 2,
            (top + bottom) / 2 + height / 2,
        )
        candidates = sorted(
            (
                Position(x + 0.5, y + height / 2 + 0.5)
                for x in range(left, right + 1, 32)
                for y in range(top, bottom + 1, 32)
            ),
            key=lambda value: (
                distance_squared(
                    value,
                    center,
                ),
                value.y,
                value.x,
            ),
        )
        for candidate in candidates:
            candidate_left = math.floor(candidate.x) - 6
            candidate_top = math.floor(candidate.y - height / 2)
            footprint = {
                (x, y)
                for x in range(candidate_left, candidate_left + width)
                for y in range(candidate_top, candidate_top + height)
            }
            if not footprint & blocked:
                return candidate
        raise MissionStrategyRequired(
            "no open approved-zone band fits sulfuric electronics"
        )

    def route_registered_items(
        self,
        requirements: dict[str, float],
        allocations: tuple[InputAllocation, ...],
        targets: dict[str, list[Position]],
        blocked_world: set[tuple[int, int]],
        occupied: set[tuple[int, int]],
        belt_tiles: set[tuple[int, int]],
        add_build,
        inserter_name: str,
    ) -> list[InputEndpoint]:
        endpoint_by_id = {endpoint.id: endpoint for endpoint in self.endpoints()}
        groups: dict[
            str,
            tuple[list[InputEndpoint], list[Position]],
        ] = {}
        for item, required_rate in sorted(requirements.items()):
            item_targets = targets.get(item)
            if not item_targets:
                raise MissionStrategyRequired(
                    f"sulfuric electronics has no local {item} trunk"
                )
            selected = [
                endpoint_by_id[allocation.endpoint_id]
                for allocation in allocations
                if allocation.item == item and allocation.allocated_rate_per_minute > 0
            ]
            allocated = sum(
                allocation.allocated_rate_per_minute
                for allocation in allocations
                if allocation.item == item
            )
            if allocated + 1e-6 < required_rate:
                raise MissionStrategyRequired(
                    f"allocated {item} rate is short for sulfuric electronics"
                )
            groups[item] = (selected, list(item_targets))

        source_options = (
            (Position(1, 0), Position(2, 0), Direction.WEST),
            (Position(0, 1), Position(0, 2), Direction.NORTH),
            (Position(0, -1), Position(0, -2), Direction.SOUTH),
            (Position(-1, 0), Position(-2, 0), Direction.EAST),
        )
        candidates: list[
            tuple[
                int,
                tuple[str, ...],
                list[
                    tuple[
                        str,
                        InputEndpoint,
                        Position,
                        int,
                        list[Position],
                    ]
                ],
            ]
        ] = []
        failures: list[str] = []
        item_orders = permutations(sorted(groups))
        for item_order in item_orders:
            simulated_occupied = set(occupied)
            simulated_belts = set(belt_tiles)
            network_targets = {
                item: list(item_targets) for item, (_, item_targets) in groups.items()
            }
            records: list[
                tuple[
                    str,
                    InputEndpoint,
                    Position,
                    int,
                    list[Position],
                ]
            ] = []
            failed = False
            for item in item_order:
                selected, _ = groups[item]
                for endpoint in selected:
                    route_options: list[
                        tuple[
                            int,
                            int,
                            int,
                            int,
                            Position,
                            int,
                            list[Position],
                        ]
                    ] = []
                    for option_index, (
                        inserter_offset,
                        start_offset,
                        direction,
                    ) in enumerate(source_options):
                        inserter_position = endpoint.position.offset(
                            inserter_offset.x,
                            inserter_offset.y,
                        )
                        start = endpoint.position.offset(
                            start_offset.x,
                            start_offset.y,
                        )
                        if position_tile(inserter_position) in (
                            blocked_world | simulated_occupied | simulated_belts
                        ) or position_tile(start) in (
                            blocked_world | simulated_occupied | simulated_belts
                        ):
                            continue
                        goals = {
                            position_tile(position)
                            for position in network_targets[item]
                        }
                        path = bounded_path_to_any(
                            start,
                            goals,
                            (blocked_world | simulated_occupied | simulated_belts),
                            1024,
                        )
                        if path:
                            merge_target = path[-1]
                        if not path or len(path) > maximum_route_tiles(
                            start,
                            merge_target,
                        ):
                            continue
                        route_options.append(
                            (
                                len(path),
                                option_index,
                                position_tile(merge_target)[1],
                                position_tile(merge_target)[0],
                                inserter_position,
                                direction,
                                path,
                            )
                        )
                    if not route_options:
                        failures.append(
                            f"{','.join(item_order)} stopped at {endpoint.id}"
                        )
                        failed = True
                        break
                    (
                        _,
                        _,
                        _,
                        _,
                        inserter_position,
                        direction,
                        path,
                    ) = min(route_options)
                    simulated_occupied.add(position_tile(inserter_position))
                    added = [
                        Position(
                            math.floor(point.x) + 0.5,
                            math.floor(point.y) + 0.5,
                        )
                        for point in path[:-1]
                    ]
                    simulated_belts.update(
                        position_tile(position) for position in added
                    )
                    network_targets[item].extend(added)
                    records.append(
                        (
                            item,
                            endpoint,
                            inserter_position,
                            direction,
                            path,
                        )
                    )
                if failed:
                    break
            if not failed:
                candidates.append(
                    (
                        sum(len(record[4]) - 1 for record in records),
                        item_order,
                        records,
                    )
                )

        if not candidates:
            details = " | ".join(failures[:8])
            raise MissionStrategyRequired(
                "no crossing-free solid-input route set exists"
                + (f": {details}" if details else "")
            )

        _, _, records = min(
            candidates,
            key=lambda value: (value[0], value[1]),
        )
        used: list[InputEndpoint] = []
        for item, endpoint, inserter_position, direction, path in records:
            previous = add_build(
                inserter_name,
                inserter_position,
                direction,
                f"source:{item}",
                f"source-{endpoint.id}",
            )
            for index, point in enumerate(path[:-1]):
                following = path[index + 1]
                normalized = Position(
                    math.floor(point.x) + 0.5,
                    math.floor(point.y) + 0.5,
                )
                previous = add_build(
                    "transport-belt",
                    normalized,
                    direction_between(
                        position_tile(point),
                        position_tile(following),
                    ),
                    f"route:{item}",
                    f"route-{endpoint.id}",
                    depends_on=(previous,),
                )
            used.append(endpoint)
        return used
