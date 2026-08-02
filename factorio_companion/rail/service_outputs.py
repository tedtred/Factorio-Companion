"""Managed unloading outputs and train-contract compilation."""

from __future__ import annotations

import math

from factorio_companion.models import Direction, Position

from .routing import reserve_point
from .service_state import RailServiceState
from .types import RailPlanningError


def build_managed_outputs(
    state: RailServiceState,
    chest_name: str,
) -> None:
    assembly = state.assembly
    service = state.service
    endpoint_count = len(state.unloading_cargo_centers) * 8
    if endpoint_count != state.output_endpoints_per_service:
        raise RailPlanningError(
            "rail unload geometry does not match its endpoint contract"
        )
    endpoint_rate = service.target_rate / endpoint_count
    if endpoint_rate > state.maximum_endpoint_rate + 1e-6:
        raise RailPlanningError(
            f"{service.service_id} requires {endpoint_rate:g}/minute "
            "from each managed chest; compile another service shard"
        )
    for side in (-1, 1):
        for cargo_index, cargo_y in enumerate(
            state.unloading_cargo_centers,
            start=1,
        ):
            for index, offset in enumerate(
                (-1.5, -0.5, 0.5, 1.5),
                start=1,
            ):
                chest_position = Position(
                    service.line_x + side * 2.5,
                    cargo_y + offset,
                )
                inserter_position = Position(
                    service.line_x + side * 1.5,
                    cargo_y + offset,
                )
                chest_action = assembly.add_build(
                    chest_name,
                    chest_position,
                    Direction.NORTH,
                    f"{service.item}:managed-output",
                    state.block_id,
                )
                assembly.add_build(
                    "fast-inserter",
                    inserter_position,
                    Direction.EAST if side < 0 else Direction.WEST,
                    f"{service.item}:wagon-to-output",
                    state.block_id,
                    depends_on=(chest_action,),
                    extra={
                        "rail_service_id": service.service_id,
                        "rail_station_transfer": True,
                    },
                )
                endpoint_id = (
                    f"{service.service_id}-output-wagon-{cargo_index}-"
                    f"{'west' if side < 0 else 'east'}-{index}"
                )
                register_id = (
                    f"{service.service_id}-register-wagon-{cargo_index}-"
                    f"{'west' if side < 0 else 'east'}-{index}"
                )
                assembly.add_configuration(
                    register_id,
                    "register_input",
                    f"Register managed {service.item} rail output.",
                    chest_position,
                    state.block_id,
                    {
                        "endpoint_id": endpoint_id,
                        "entity": chest_name,
                        "item": service.item,
                        "rate_per_minute": endpoint_rate,
                    },
                    (chest_action,),
                )
                assembly.endpoint_contracts.append(
                    {
                        "endpoint_id": endpoint_id,
                        "item": service.item,
                        "rate_per_minute": endpoint_rate,
                        "position": chest_position.to_dict(),
                    }
                )
                reserve_point(assembly.planned_tiles, chest_position)
                reserve_point(assembly.planned_tiles, inserter_position)


def configure_service_train(state: RailServiceState) -> None:
    assembly = state.assembly
    service = state.service
    loading_departure_items = min(
        state.maximum_loading_departure_items,
        max(
            1,
            math.ceil(service.target_rate * state.loading_departure_window_minutes),
        ),
    )
    configure_action = assembly.add_configuration(
        f"{state.block_id}-configure",
        "configure_train",
        f"Configure the dedicated {service.item} shuttle schedule.",
        state.train_positions[0][1],
        state.block_id,
        {
            "service_id": service.service_id,
            "item": service.item,
            "target_rate_per_minute": service.target_rate,
            "minimum_rate_per_minute": service.minimum_rate,
            "loading_station": service.loading_station,
            "unloading_station": service.unloading_station,
            "expected_locomotives": 2,
            "expected_cargo_wagons": 4,
            "loading_wait_condition": "item_count",
            "loading_item_count": loading_departure_items,
            "unloading_wait_condition": "empty",
        },
        (
            state.loading_name,
            state.unloading_name,
            state.fuel_action,
            *state.train_actions,
        ),
    )
    assembly.service_contracts.append(
        {
            "id": service.service_id,
            "item": service.item,
            "target_rate_per_minute": service.target_rate,
            "minimum_rate_per_minute": service.minimum_rate,
            "loading_station": service.loading_station,
            "unloading_station": service.unloading_station,
            "loading_wait_condition": "item_count",
            "loading_item_count": loading_departure_items,
            "unloading_wait_condition": "empty",
            "configure_action_id": configure_action,
        }
    )
