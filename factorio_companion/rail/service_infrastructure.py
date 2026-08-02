"""Rail line, station, train, and loading-buffer compilation phases."""

from __future__ import annotations

import math

from factorio_companion.models import Direction, Position

from .routing import reserve_box, reserve_point, tile
from .service_state import RailServiceState
from .types import RailPlanningError


def build_track_stations_and_train(state: RailServiceState) -> None:
    assembly = state.assembly
    service = state.service
    state.block_id = service.service_id
    state.other_service_reservations = (
        assembly.all_service_routing_reservations
        - assembly.service_routing_reservations[service.service_id]
    )
    first_y = service.loading_stop_y - 6
    last_y = service.unloading_stop_y + 6
    previous = ""
    for y in range(first_y, last_y + 1, 2):
        position = Position(service.line_x, y)
        action_id = assembly.add_build(
            "straight-rail",
            position,
            Direction.NORTH,
            f"{service.item}:dedicated-line",
            state.block_id,
            depends_on=(previous,) if previous else (),
        )
        state.rail_actions[(service.line_x, y)] = action_id
        previous = action_id
        assembly.planned_tiles.update(
            (x, row)
            for x in range(service.line_x - 1, service.line_x + 2)
            for row in range(y - 1, y + 2)
        )
    assembly.rail_action_by_service_tile[service.service_id] = state.rail_actions

    state.loading_stop_position = Position(
        service.line_x + 2,
        service.loading_stop_y,
    )
    state.unloading_stop_position = Position(
        service.line_x - 2,
        service.unloading_stop_y,
    )
    loading_stop = assembly.add_build(
        "train-stop",
        state.loading_stop_position,
        Direction.NORTH,
        f"{service.item}:loading-stop",
        state.block_id,
        depends_on=tuple(state.rail_actions.values()),
    )
    unloading_stop = assembly.add_build(
        "train-stop",
        state.unloading_stop_position,
        Direction.SOUTH,
        f"{service.item}:unloading-stop",
        state.block_id,
        depends_on=tuple(state.rail_actions.values()),
    )
    reserve_box(assembly.planned_tiles, state.loading_stop_position, 2)
    reserve_box(assembly.planned_tiles, state.unloading_stop_position, 2)
    state.loading_name = assembly.add_configuration(
        f"{state.block_id}-name-loading",
        "set_station_name",
        f"Name the dedicated {service.item} loading stop.",
        state.loading_stop_position,
        state.block_id,
        {
            "entity": "train-stop",
            "station_name": service.loading_station,
            "service_id": service.service_id,
        },
        (loading_stop,),
    )
    state.unloading_name = assembly.add_configuration(
        f"{state.block_id}-name-unloading",
        "set_station_name",
        f"Name the dedicated {service.item} unloading stop.",
        state.unloading_stop_position,
        state.block_id,
        {
            "entity": "train-stop",
            "station_name": service.unloading_station,
            "service_id": service.service_id,
        },
        (unloading_stop,),
    )

    loading_cargo = service.loading_cargo_y
    state.loading_cargo_centers = tuple(loading_cargo + index * 7 for index in range(4))
    state.unloading_cargo_centers = tuple(
        service.unloading_cargo_y - index * 7 for index in range(4)
    )
    state.loading_transfer_offsets = (-2.5, -1.5, 0.5, 1.5, 2.5)
    loading_pole_offset = -0.5
    state.station_power_consumers = {
        tile(Position(service.line_x + side * offset_x, cargo_y + offset_y))
        for cargo_y in state.loading_cargo_centers
        for side in (-1, 1)
        for offset_x in (1.5, 3.5)
        for offset_y in state.loading_transfer_offsets
    } | {
        tile(Position(service.line_x + side * 1.5, cargo_y + offset_y))
        for cargo_y in state.unloading_cargo_centers
        for side in (-1, 1)
        for offset_y in (-1.5, -0.5, 0.5, 1.5)
    }
    state.station_reserved_tiles = (
        state.station_power_consumers
        | {
            tile(Position(service.line_x + side * 2.5, cargo_y + offset_y))
            for cargo_y in state.loading_cargo_centers
            for side in (-1, 1)
            for offset_y in state.loading_transfer_offsets
        }
        | {
            tile(Position(service.line_x + side * 2.5, cargo_y + offset_y))
            for cargo_y in state.unloading_cargo_centers
            for side in (-1, 1)
            for offset_y in (-1.5, -0.5, 0.5, 1.5)
        }
    )
    for cargo_y in state.loading_cargo_centers:
        for side in (-1, 1):
            pole_position = Position(
                service.line_x + side * 2.5,
                cargo_y + loading_pole_offset,
            )
            pole_tile = tile(pole_position)
            if pole_tile in (
                assembly.blocked_world
                | assembly.water
                | assembly.planned_tiles
                | assembly.planned_belts
                | assembly.power_target_tiles
                | state.other_service_reservations
            ):
                raise RailPlanningError(
                    "reserved loading-station power slot is blocked at "
                    f"{pole_position.x:g},{pole_position.y:g}"
                )
            assembly.power_targets.append((state.block_id, pole_position))
            assembly.power_target_tiles.add(pole_tile)
            assembly.planned_tiles.add(pole_tile)

    state.train_positions = (
        (
            "locomotive",
            Position(service.line_x, loading_cargo - 7),
            Direction.NORTH,
        ),
        *(
            (
                "cargo-wagon",
                Position(service.line_x, cargo_y),
                Direction.NORTH,
            )
            for cargo_y in state.loading_cargo_centers
        ),
        (
            "locomotive",
            Position(service.line_x, state.loading_cargo_centers[-1] + 7),
            Direction.SOUTH,
        ),
    )
    for entity, position, direction in state.train_positions:
        state.train_actions.append(
            assembly.add_build(
                entity,
                position,
                direction,
                f"{service.item}:shuttle-train",
                state.block_id,
                depends_on=tuple(state.rail_actions.values()),
                extra={
                    "rail_service_id": service.service_id,
                    "rail_carriage_role": entity,
                },
            )
        )
    state.fuel_action = assembly.add_configuration(
        f"{state.block_id}-fuel",
        "fuel_train",
        f"Fuel the dedicated {service.item} shuttle.",
        state.train_positions[0][1],
        state.block_id,
        {
            "item": "coal",
            "count": 100,
            "expected_locomotives": 2,
            "service_id": service.service_id,
        },
        tuple(state.train_actions),
    )
    assembly.required["coal"] += 100
    patch_center = Position.from_dict(state.patches[service.item].get("center"))
    state.source_side = 1 if patch_center.x >= service.line_x else -1
    state.opposite_side = -state.source_side
    state.approach_direction = (
        Direction.WEST if state.source_side > 0 else Direction.EAST
    )


def _add_loading_approach(
    state: RailServiceState,
    entry_position: Position,
    dependency: str,
) -> None:
    assembly = state.assembly
    service = state.service
    crossing_bias = 2 if abs(entry_position.x - service.line_x) < 4 else 0
    approach_length = 8 + state.branch_index * 2 + crossing_bias
    approach_previous = dependency
    approach_position = entry_position
    for distance in range(1, approach_length + 1):
        approach_position = Position(
            entry_position.x + state.source_side * distance,
            entry_position.y,
        )
        approach_previous = assembly.add_build(
            "transport-belt",
            approach_position,
            state.approach_direction,
            f"{service.item}:loading-approach",
            state.block_id,
            depends_on=(approach_previous,),
            extra={"material_item": service.item},
        )
        assembly.planned_belts.add(tile(approach_position))
    state.loader_targets.append(approach_position)
    state.branch_index += 1


def build_loading_approaches(state: RailServiceState) -> None:
    assembly = state.assembly
    service = state.service
    for cargo_y in state.loading_cargo_centers:
        source_feeder_x = service.line_x + state.source_side * 4.5
        source_actions = state.feeder_actions_by_side.setdefault(
            state.source_side,
            {},
        )
        previous_belt = ""
        source_entry = Position(source_feeder_x, cargo_y - 2.5)
        for offset in range(6):
            position = Position(source_feeder_x, source_entry.y + offset)
            action_id = assembly.add_build(
                "transport-belt",
                position,
                Direction.SOUTH,
                f"{service.item}:loading-feeder",
                state.block_id,
                depends_on=(previous_belt,) if previous_belt else (),
                extra={"material_item": service.item},
            )
            source_actions[tile(position)] = action_id
            previous_belt = action_id
            assembly.planned_belts.add(tile(position))
        _add_loading_approach(
            state,
            source_entry,
            source_actions[tile(source_entry)],
        )

        opposite_feeder_x = service.line_x + state.opposite_side * 4.5
        opposite_actions = state.feeder_actions_by_side.setdefault(
            state.opposite_side,
            {},
        )
        cross_y = cargo_y + 3.5
        previous_belt = ""
        for offset in range(7):
            position = Position(opposite_feeder_x, cross_y - offset)
            action_id = assembly.add_build(
                "transport-belt",
                position,
                Direction.NORTH,
                f"{service.item}:loading-feeder",
                state.block_id,
                depends_on=(previous_belt,) if previous_belt else (),
                extra={"material_item": service.item},
            )
            opposite_actions[tile(position)] = action_id
            previous_belt = action_id
            assembly.planned_belts.add(tile(position))

        connector_position = Position(
            service.line_x + state.opposite_side * 3.5,
            cross_y,
        )
        connector_action = assembly.add_build(
            "transport-belt",
            connector_position,
            state.approach_direction,
            f"{service.item}:loading-crossing",
            state.block_id,
            depends_on=(opposite_actions[tile(Position(opposite_feeder_x, cross_y))],),
            extra={"material_item": service.item},
        )
        output_position = Position(
            service.line_x + state.opposite_side * 2.5,
            cross_y,
        )
        output_action = assembly.add_build(
            "underground-belt",
            output_position,
            state.approach_direction,
            f"{service.item}:loading-crossing-output",
            state.block_id,
            depends_on=(connector_action,),
            extra={
                "belt_to_ground_type": "output",
                "material_item": service.item,
            },
        )
        input_position = Position(
            service.line_x + state.source_side * 2.5,
            cross_y,
        )
        input_action = assembly.add_build(
            "underground-belt",
            input_position,
            state.approach_direction,
            f"{service.item}:loading-crossing-input",
            state.block_id,
            depends_on=(output_action,),
            extra={
                "belt_to_ground_type": "input",
                "material_item": service.item,
            },
        )
        for position in (
            connector_position,
            output_position,
            input_position,
        ):
            assembly.planned_belts.add(tile(position))
        minimum_x = math.floor(min(input_position.x, output_position.x))
        maximum_x = math.floor(max(input_position.x, output_position.x))
        assembly.underground_tunnels.update(
            (x, math.floor(cross_y), 0) for x in range(minimum_x, maximum_x + 1)
        )
        assembly.underground_endpoints.update(
            (x, math.floor(cross_y), 0) for x in range(minimum_x, maximum_x + 1)
        )
        _add_loading_approach(state, input_position, input_action)


def build_loading_buffers(state: RailServiceState, chest_name: str) -> None:
    assembly = state.assembly
    service = state.service
    for cargo_y in state.loading_cargo_centers:
        for side in (-1, 1):
            feeder_x = service.line_x + side * 4.5
            feeder_actions = state.feeder_actions_by_side[side]
            for offset in state.loading_transfer_offsets:
                chest_position = Position(
                    service.line_x + side * 2.5,
                    cargo_y + offset,
                )
                wagon_inserter = Position(
                    service.line_x + side * 1.5,
                    cargo_y + offset,
                )
                feeder_inserter = Position(
                    service.line_x + side * 3.5,
                    cargo_y + offset,
                )
                belt_position = Position(feeder_x, cargo_y + offset)
                chest_action = assembly.add_build(
                    chest_name,
                    chest_position,
                    Direction.NORTH,
                    f"{service.item}:loading-buffer",
                    state.block_id,
                )
                assembly.add_build(
                    "fast-inserter",
                    feeder_inserter,
                    Direction.WEST if side < 0 else Direction.EAST,
                    f"{service.item}:belt-to-loading-buffer",
                    state.block_id,
                    depends_on=(
                        chest_action,
                        feeder_actions[tile(belt_position)],
                    ),
                )
                assembly.add_build(
                    "fast-inserter",
                    wagon_inserter,
                    Direction.WEST if side < 0 else Direction.EAST,
                    f"{service.item}:loading-buffer-to-wagon",
                    state.block_id,
                    depends_on=(chest_action,),
                    extra={
                        "rail_service_id": service.service_id,
                        "rail_station_transfer": True,
                    },
                )
                reserve_point(assembly.planned_tiles, chest_position)
                reserve_point(assembly.planned_tiles, feeder_inserter)
                reserve_point(assembly.planned_tiles, wagon_inserter)
