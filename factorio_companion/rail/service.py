"""Orchestration for one deterministic rail delivery service."""

from __future__ import annotations

from collections.abc import Callable

from factorio_companion.models import Position

from .assembly import RailPlanAssembly
from .service_collection import (
    build_mining_routes,
    plan_collection_backbones,
    prepare_mining_groups,
    reserve_drill_power,
)
from .service_infrastructure import (
    build_loading_approaches,
    build_loading_buffers,
    build_track_stations_and_train,
)
from .service_outputs import build_managed_outputs, configure_service_train
from .service_state import RailServiceState
from .types import RailServiceGeometry


def compile_rail_service(
    assembly: RailPlanAssembly,
    service: RailServiceGeometry,
    *,
    capabilities,
    catalog,
    patches: dict[str, dict],
    routing_order: str,
    first_service_by_item: dict[str, str],
    select_drills: Callable[
        [RailServiceGeometry, dict, set[tuple[int, int]]],
        list[Position],
    ],
    chest_name: str,
    output_endpoints_per_service: int,
    maximum_endpoint_rate: float,
    loading_departure_window_minutes: float,
    maximum_loading_departure_items: int,
) -> None:
    state = RailServiceState(
        assembly=assembly,
        service=service,
        capabilities=capabilities,
        catalog=catalog,
        patches=patches,
        routing_order=routing_order,
        first_service_by_item=first_service_by_item,
        output_endpoints_per_service=output_endpoints_per_service,
        maximum_endpoint_rate=maximum_endpoint_rate,
        loading_departure_window_minutes=loading_departure_window_minutes,
        maximum_loading_departure_items=maximum_loading_departure_items,
    )
    build_track_stations_and_train(state)
    build_loading_approaches(state)
    build_loading_buffers(state, chest_name)
    selected_drills = select_drills(
        service,
        assembly.context,
        assembly.blocked_world
        | assembly.planned_tiles
        | assembly.planned_belts
        | assembly.water
        | state.other_service_reservations,
    )
    prepare_mining_groups(state, selected_drills)
    plan_collection_backbones(state)
    build_mining_routes(state)
    reserve_drill_power(state)
    build_managed_outputs(state, chest_name)
    configure_service_train(state)
