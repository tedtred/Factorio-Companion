from __future__ import annotations

from typing import Any

from factorio_companion.capabilities.mining_context import MiningPlanContext
from factorio_companion.capabilities.mining_policy import (
    mining_output_per_action,
    mining_rate_per_drill,
)
from factorio_companion.capabilities.site_support import (
    distance_squared,
    position_tile,
    site_water_tiles,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.contracts.models.world import FluidEndpoint
from factorio_companion.geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
    fluid_connection_points,
)
from factorio_companion.models import Position


def compile_mining_fluid_network(
    ctx: MiningPlanContext,
) -> tuple[tuple[PlanAction, ...], list[dict[str, Any]]]:
    if not ctx.fluid_requirements:
        return (), []
    drill_spec = ctx.catalog.entities.get("electric-mining-drill")
    if drill_spec is None:
        raise MissionStrategyRequired(
            "fluid-assisted mining has no electric-mining-drill metadata"
        )
    endpoints_by_fluid = _endpoints_by_fluid(ctx.used_fluid_endpoints)
    requests: list[FluidRouteRequest] = []
    contracts: list[dict[str, Any]] = []
    for item in sorted(ctx.workspace.source_buffers):
        resource = ctx.catalog.resources.get(item)
        if resource is None or not resource.required_fluid:
            continue
        sources = endpoints_by_fluid.get(resource.required_fluid, [])
        if not sources:
            raise MissionStrategyRequired(
                f"no allocated fluid endpoint supplies {resource.required_fluid}"
            )
        records = sorted(
            ctx.workspace.source_buffers[item],
            key=lambda value: (
                value["drill_position"].y,
                value["drill_position"].x,
            ),
        )
        per_drill_rate = (
            mining_rate_per_drill(ctx.catalog, item)
            * resource.fluid_amount
            / mining_output_per_action(ctx.catalog, item)
        )
        for index, record in enumerate(records, start=1):
            endpoint = sources[(index - 1) % len(sources)]
            request, contract = _mining_fluid_request(
                ctx,
                item,
                index,
                record,
                endpoint,
                drill_spec,
                per_drill_rate,
            )
            requests.append(request)
            contracts.append(contract)
    route_terminals = {position_tile(request.source) for request in requests} | {
        position_tile(request.target) for request in requests
    }
    try:
        pipe_actions, route_action_ids = compile_fluid_pipe_routes(
            requests,
            blocked_tiles=(
                ctx.blocked
                | ctx.workspace.occupied
                | ctx.workspace.egress_tiles
                | site_water_tiles(ctx.site_context)
            )
            - route_terminals,
            underground_crossing_tiles=(
                ctx.workspace.occupied | ctx.workspace.egress_tiles
                if "pipe-to-ground" in ctx.capabilities.entities
                else ()
            ),
            owner_player=ctx.mission.spec.owner_player,
            idempotency_prefix=(f"{ctx.mission.spec.id}:{ctx.stage.id}"),
            action_id_prefix="mining-pipe",
            fluid_priority=tuple(sorted(ctx.fluid_requirements)),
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


def _endpoints_by_fluid(
    endpoints: tuple[FluidEndpoint, ...],
) -> dict[str, list[FluidEndpoint]]:
    result: dict[str, list[FluidEndpoint]] = {}
    for endpoint in endpoints:
        result.setdefault(endpoint.fluid, []).append(endpoint)
    return result


def _mining_fluid_request(
    ctx: MiningPlanContext,
    item: str,
    index: int,
    record: dict[str, Any],
    endpoint: FluidEndpoint,
    drill_spec,
    per_drill_rate: float,
) -> tuple[FluidRouteRequest, dict[str, Any]]:
    resource = ctx.catalog.resources[item]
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
            position_tile(value[0]) not in ctx.blocked
            and (
                reserved_port is not None
                or position_tile(value[0]) not in ctx.workspace.occupied
            )
            and position_tile(value[0]) not in ctx.workspace.egress_tiles
            and ctx.in_zone(value[0])
        )
    ]
    if not legal_ports:
        raise MissionStrategyRequired(
            f"no clear {resource.required_fluid} port reaches "
            f"{item} drill at {drill_position.x:g},{drill_position.y:g}"
        )
    source_position = endpoint.connection_position or endpoint.position
    target_position, _ = min(
        legal_ports,
        key=lambda value: (
            distance_squared(source_position, value[0]),
            int(value[1]),
            value[0].y,
            value[0].x,
        ),
    )
    route_id = f"mining-fluid-{item}-{index:03d}"
    request = FluidRouteRequest(
        route_id,
        resource.required_fluid,
        source_position,
        target_position,
        target_dependency=str(record["drill_action"]),
        block_id=f"mining-{item}-{index:03d}",
        target_clearance=(reserved_port[2] if reserved_port is not None else ()),
    )
    contract = {
        "id": route_id,
        "fluid": resource.required_fluid,
        "source_endpoint_id": endpoint.id,
        "target_item": item,
        "target_position": target_position.to_dict(),
        "rate_per_minute": per_drill_rate,
    }
    return request, contract


def append_mining_pipe_actions(
    ctx: MiningPlanContext,
    pipe_actions: tuple[PlanAction, ...],
) -> None:
    ctx.workspace.actions.extend(pipe_actions)
    for action in pipe_actions:
        entity = str(action.payload.get("entity", "pipe"))
        position = Position.from_dict(action.payload["position"])
        ctx.workspace.previews.append(
            {
                "name": entity,
                "position": position.to_dict(),
                "direction": int(action.payload.get("direction", 0)),
                "role": f"mining-fluid:{action.payload.get('fluid', '')}",
                "block_id": str(action.payload.get("block_id", "")),
            }
        )
        ctx.workspace.required[str(action.payload.get("item", entity))] += 1
        ctx.workspace.occupied.add(position_tile(position))
