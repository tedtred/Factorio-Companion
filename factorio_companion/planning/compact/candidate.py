from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Any

from factorio_companion.blueprint_ir import BlueprintIR, BlueprintPort
from factorio_companion.compact_layout import (
    CompactLayoutError,
    PackedCandidate,
)
from factorio_companion.domain.factory import GeometryTemplateInstance
from factorio_companion.domain.gameplay import (
    FluidEndpoint,
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
)
from factorio_companion.domain.planning import (
    FluidAllocation,
    InputAllocation,
    MaterialFlow,
    PlanRevision,
    VerificationSpec,
    VerificationTarget,
)
from factorio_companion.geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
)
from factorio_companion.geometry_emitters import (
    emit_port_connection,
    occupied_tiles,
    underground_belts_available,
)
from factorio_companion.geometry_templates import (
    BlueprintActionCompiler,
    GeometryTemplateRegistry,
    make_layout_contract,
)
from factorio_companion.models import Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.packages import validate_action_dependencies
from factorio_companion.planning.validation import (
    material_flow_verification_timing,
    validate_dedicated_belt_connections,
    validate_material_flows,
)

from .contracts import (
    collect_output_service_tiles,
    find_source_port,
    fluid_port_service_tiles,
    input_lane_ids,
    input_port,
    material_input_port,
    material_port_route_tiles,
    packing_tiles,
    position_tile,
    production_block,
    prototype_footprint_tiles,
    record_belt_exits,
    route_contract,
    safe_id,
    source_prefix_ids,
    through_port,
    transform_instance,
    union_bounds,
)
from .fluid_geometry import (
    fluid_port_clearance,
    pipe_actions_to_ir,
    pipe_route_chains,
    validate_fluid_material_flows,
)
from .power import (
    bind_power_parent,
    connect_power,
    ensure_power_coverage,
)
from .site_routing import (
    endpoint_egress_ir,
    register_underground_occupancy,
    route_endpoint_merge,
)
from .types import (
    FlowContract,
    PlacedBlock,
    PreparedBlock,
    SolidLogistics,
)


@dataclass
class CandidateWorkspace:
    registry: GeometryTemplateRegistry
    goal: GoalSpec
    snapshot: WorldSnapshot
    catalog: PrototypeCatalog
    prepared: tuple[PreparedBlock, ...]
    candidate: PackedCandidate
    evaluation: Any
    core_origin: Position
    district_size: int
    endpoints: tuple[InputEndpoint, ...]
    allocations: tuple[InputAllocation, ...]
    existing_power: tuple[tuple[Position, str], ...]
    site_blocked: set[tuple[int, int]] | frozenset[tuple[int, int]]
    revision: int
    verification_targets: tuple[VerificationTarget, ...]
    risk: RiskAssessment
    capability_fingerprint: str
    logistics: SolidLogistics
    fluid_endpoints: tuple[FluidEndpoint, ...]
    fluid_allocations: tuple[FluidAllocation, ...]
    compiler_version: str
    placed: list[PlacedBlock] = field(default_factory=list)
    all_instances: list[GeometryTemplateInstance] = field(default_factory=list)
    layout_routes: list[dict[str, Any]] = field(default_factory=list)
    occupied: set[tuple[int, int]] = field(default_factory=set)
    tunnel_occupancy: set[tuple[int, int, int]] = field(default_factory=set)
    underground_endpoint_occupancy: set[tuple[int, int, int]] = field(
        default_factory=set
    )
    endpoint_irs: list[BlueprintIR] = field(default_factory=list)
    endpoint_port: dict[str, BlueprintPort] = field(default_factory=dict)
    endpoint_prefix_ids: dict[str, tuple[str, ...]] = field(default_factory=dict)
    endpoint_by_id: dict[str, InputEndpoint] = field(default_factory=dict)
    belt_exit_materials: dict[tuple[int, int], set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )
    routes: list[BlueprintIR] = field(default_factory=list)
    flow_contracts: list[FlowContract] = field(default_factory=list)
    fluid_endpoint_irs: list[BlueprintIR] = field(default_factory=list)
    fluid_endpoint_by_id: dict[str, FluidEndpoint] = field(default_factory=dict)
    fluid_port_by_endpoint: dict[str, BlueprintPort] = field(default_factory=dict)
    coverage_ir: BlueprintIR | None = None
    power_ir: BlueprintIR | None = None
    power_parents: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PrimaryItemRoute:
    item: str
    consumers: tuple[tuple[PlacedBlock, float], ...]
    source_endpoints: tuple[InputEndpoint, ...]
    first_block: PlacedBlock
    target_input: BlueprintPort
    route: BlueprintIR
    source_endpoint_id: str
    source_block_id: str
    first_lane: tuple[str, ...]
    bus_entity_ids: tuple[str, ...]


@dataclass(frozen=True)
class FluidRouteBatch:
    requests: tuple[FluidRouteRequest, ...]
    rates: dict[str, float]
    endpoint_ids: dict[str, str]
    targets: dict[str, tuple[PlacedBlock, BlueprintPort]]
    consumers: dict[str, list[tuple[PlacedBlock, float]]]
    ports: dict[str, BlueprintPort]


def compose_candidate(
    registry: GeometryTemplateRegistry,
    goal: GoalSpec,
    snapshot: WorldSnapshot,
    catalog: PrototypeCatalog,
    _prepared_in_candidate_order: tuple[PreparedBlock, ...],
    candidate: PackedCandidate,
    evaluation,
    core_origin: Position,
    district_size: int,
    endpoints: tuple[InputEndpoint, ...],
    allocations: tuple[InputAllocation, ...],
    existing_power: tuple[tuple[Position, str], ...],
    site_blocked: set[tuple[int, int]],
    revision: int,
    verification_targets: tuple[VerificationTarget, ...],
    risk: RiskAssessment,
    capability_fingerprint: str,
    logistics: SolidLogistics,
    fluid_endpoints: tuple[FluidEndpoint, ...],
    fluid_allocations: tuple[FluidAllocation, ...],
    compiler_version: str,
) -> PlanRevision:
    workspace = CandidateWorkspace(
        registry,
        goal,
        snapshot,
        catalog,
        _prepared_in_candidate_order,
        candidate,
        evaluation,
        core_origin,
        district_size,
        endpoints,
        allocations,
        existing_power,
        site_blocked,
        revision,
        verification_targets,
        risk,
        capability_fingerprint,
        logistics,
        fluid_endpoints,
        fluid_allocations,
        compiler_version,
    )
    _place_candidate_core(workspace)
    _register_item_endpoints(workspace)
    _route_candidate_items(workspace)
    _register_fluid_endpoints(workspace)
    batch = _prepare_fluid_routes(workspace)
    _compile_candidate_fluid_routes(workspace, batch)
    _connect_candidate_power(workspace)
    return _assemble_candidate_plan(workspace)


def _place_candidate_core(workspace: CandidateWorkspace) -> None:
    goal = workspace.goal
    catalog = workspace.catalog
    _prepared_in_candidate_order = workspace.prepared
    candidate = workspace.candidate
    core_origin = workspace.core_origin
    site_blocked = workspace.site_blocked
    capability_fingerprint = workspace.capability_fingerprint
    prepared_by_id = {value.id: value for value in _prepared_in_candidate_order}
    placed: list[PlacedBlock] = []
    all_instances: list[GeometryTemplateInstance] = []
    layout_routes: list[dict[str, Any]] = []
    for placement in candidate.placements:
        prepared = prepared_by_id[placement.block_id]
        rotated = prepared.local_ir.transformed(
            quarter_turns=placement.rotation,
        )
        bounds = rotated.bounds
        if bounds is None:
            raise CompactLayoutError(f"block {prepared.id} has no geometry")
        rotated_occupied = packing_tiles(rotated)
        if not rotated_occupied:
            raise CompactLayoutError(f"block {prepared.id} has no occupied geometry")
        translation = Position(
            core_origin.x + placement.x - min(value[0] for value in rotated_occupied),
            core_origin.y + placement.y - min(value[1] for value in rotated_occupied),
        )
        transformed = rotated.transformed(
            translation=translation,
        )
        transformed_instances = tuple(
            transform_instance(
                value,
                placement.rotation,
                translation,
            )
            for value in prepared.local_instances
        )
        transformed_routes = tuple(
            {
                **dict(value),
                "block_id": prepared.id,
            }
            for value in prepared.local_routes
        )
        placed.append(
            PlacedBlock(
                prepared,
                transformed,
                transformed_instances,
                transformed_routes,
            )
        )
        all_instances.extend(transformed_instances)
        layout_routes.extend(transformed_routes)

    base_entities = tuple(entity for block in placed for entity in block.ir.entities)
    base_ir = BlueprintIR(
        label=f"{goal.title or goal.target_item} compact core",
        entities=base_entities,
        ports=tuple(port for block in placed for port in block.ir.ports),
        capability_fingerprint=capability_fingerprint,
    )
    base_ir.validate(catalog).require()
    occupied = occupied_tiles(base_entities)
    tunnel_occupancy: set[tuple[int, int, int]] = set()
    underground_endpoint_occupancy: set[tuple[int, int, int]] = set()
    register_underground_occupancy(
        base_entities,
        tunnel_occupancy,
        underground_endpoint_occupancy,
    )
    output_service_tiles: set[tuple[int, int]] = set()
    for block in placed:
        block_service = collect_output_service_tiles(block.ir)
        if block_service & occupied:
            raise CompactLayoutError(
                f"block {block.prepared.id} output service corridor "
                "intersects production geometry"
            )
        if block_service & output_service_tiles:
            raise CompactLayoutError(
                f"block {block.prepared.id} output service corridor "
                "overlaps another managed output"
            )
        output_service_tiles.update(block_service)
    occupied.update(output_service_tiles)
    occupied.update(
        tile for block in placed for tile in fluid_port_service_tiles(block.ir.ports)
    )
    collisions = sorted(occupied & site_blocked)
    if collisions:
        raise CompactLayoutError(
            f"compact core intersects live blockers at {collisions[0]}"
        )
    workspace.placed = placed
    workspace.all_instances = all_instances
    workspace.layout_routes = layout_routes
    workspace.occupied = occupied
    workspace.tunnel_occupancy = tunnel_occupancy
    workspace.underground_endpoint_occupancy = underground_endpoint_occupancy


def _register_item_endpoints(workspace: CandidateWorkspace) -> None:
    endpoints = workspace.endpoints
    allocations = workspace.allocations
    catalog = workspace.catalog
    capability_fingerprint = workspace.capability_fingerprint
    logistics = workspace.logistics
    occupied = workspace.occupied
    placed = workspace.placed
    endpoint_irs: list[BlueprintIR] = []
    endpoint_port: dict[str, BlueprintPort] = {}
    endpoint_prefix_ids: dict[str, tuple[str, ...]] = {}
    allocated_ids = {
        value.endpoint_id
        for value in allocations
        if value.allocated_rate_per_minute > 0
    }
    endpoint_by_id = {
        value.id: value for value in endpoints if value.id in allocated_ids
    }
    for endpoint in sorted(
        endpoint_by_id.values(),
        key=lambda value: (
            value.item,
            value.position.y,
            value.position.x,
            value.id,
        ),
    ):
        endpoint_ir, port, prefix_ids = endpoint_egress_ir(
            endpoint,
            catalog,
            capability_fingerprint,
            logistics,
        )
        endpoint_irs.append(endpoint_ir)
        endpoint_port[endpoint.id] = port
        endpoint_prefix_ids[endpoint.id] = prefix_ids
    occupied.update(
        occupied_tiles(entity for value in endpoint_irs for entity in value.entities)
    )
    belt_exit_materials: dict[
        tuple[int, int],
        set[str],
    ] = defaultdict(set)
    record_belt_exits(
        belt_exit_materials,
        (
            entity
            for value in (*tuple(item.ir for item in placed), *endpoint_irs)
            for entity in value.entities
        ),
    )
    workspace.endpoint_irs = endpoint_irs
    workspace.endpoint_port = endpoint_port
    workspace.endpoint_prefix_ids = endpoint_prefix_ids
    workspace.endpoint_by_id = endpoint_by_id
    workspace.belt_exit_materials = belt_exit_materials


def _route_candidate_items(workspace: CandidateWorkspace) -> None:
    placed = workspace.placed
    endpoint_port = workspace.endpoint_port
    source_block_by_item = {value.prepared.product: value for value in placed}
    consumers_by_item: dict[str, list[tuple[PlacedBlock, float]]] = defaultdict(list)
    for value in placed:
        for item in value.prepared.input_order:
            consumers_by_item[item].append((value, value.prepared.input_rates[item]))
    reserved_material_ports = {
        tile
        for value in placed
        for port in value.ir.ports
        if port.material_kind in {"item", "fluid"}
        for tile in material_port_route_tiles(port)
    }
    reserved_material_ports.update(
        tile
        for port in endpoint_port.values()
        for tile in material_port_route_tiles(port)
    )
    for item in sorted(
        consumers_by_item,
        key=lambda name: (
            source_block_by_item.get(name) is None,
            min(value.prepared.depth for value, _ in consumers_by_item[name]),
            name,
        ),
    ):
        source_block = source_block_by_item.get(item)
        consumers = tuple(
            sorted(
                consumers_by_item[item],
                key=lambda value: (
                    -value[1] if source_block is not None else 0,
                    value[0].prepared.depth,
                    value[0].prepared.id,
                ),
            )
        )
        source_endpoints = tuple(
            value for value in workspace.endpoint_by_id.values() if value.item == item
        )
        if source_block is None and not source_endpoints:
            raise CompactLayoutError(f"no source supplies compact material bus {item}")
        primary = _connect_primary_item_route(
            workspace,
            item,
            source_block,
            consumers,
            source_endpoints,
            reserved_material_ports,
        )
        if source_block is None:
            _merge_registered_item_sources(workspace, primary, reserved_material_ports)
        _connect_remaining_item_consumers(workspace, primary, reserved_material_ports)


def _connect_primary_item_route(
    workspace: CandidateWorkspace,
    item: str,
    source_block: PlacedBlock | None,
    consumers: tuple[tuple[PlacedBlock, float], ...],
    source_endpoints: tuple[InputEndpoint, ...],
    reserved_material_ports: set[tuple[int, int]],
) -> PrimaryItemRoute:
    catalog = workspace.catalog
    occupied = workspace.occupied
    site_blocked = workspace.site_blocked
    tunnel_occupancy = workspace.tunnel_occupancy
    underground_endpoint_occupancy = workspace.underground_endpoint_occupancy
    capability_fingerprint = workspace.capability_fingerprint
    endpoint_port = workspace.endpoint_port
    endpoint_prefix_ids = workspace.endpoint_prefix_ids
    belt_exit_materials = workspace.belt_exit_materials
    routes = workspace.routes
    flow_contracts = workspace.flow_contracts
    layout_routes = workspace.layout_routes
    incompatible_exits = {
        tile
        for tile, materials in belt_exit_materials.items()
        if any(material and material != item for material in materials)
    }
    first_block, first_rate = consumers[0]
    target_input = input_port(first_block.ir, item)
    if source_block is not None:
        source_port = find_source_port(source_block.ir, item)
        source_prefix = source_prefix_ids(
            source_block.ir,
            item,
            source_port,
        )
        source_endpoint_id = ""
        source_block_id = source_block.prepared.id
    else:
        primary = source_endpoints[0]
        source_port = endpoint_port[primary.id]
        source_prefix = endpoint_prefix_ids[primary.id]
        source_endpoint_id = primary.id
        source_block_id = ""
    route_id = f"bus-{safe_id(item)}-to-{safe_id(first_block.prepared.id)}"
    route = emit_port_connection(
        route_id,
        source_port,
        target_input,
        entity_name="transport-belt",
        entity_type="transport-belt",
        item_name="transport-belt",
        blocked_tiles=(
            occupied | site_blocked | reserved_material_ports | incompatible_exits
        )
        - (
            material_port_route_tiles(source_port)
            | material_port_route_tiles(target_input)
        ),
        allow_underground=underground_belts_available(catalog),
        tunnel_occupancy=tunnel_occupancy,
        endpoint_occupancy=underground_endpoint_occupancy,
        capability_fingerprint=capability_fingerprint,
    )
    routes.append(route)
    register_underground_occupancy(
        route.entities,
        tunnel_occupancy,
        underground_endpoint_occupancy,
    )
    occupied.update(position_tile(value.position) for value in route.entities)
    record_belt_exits(
        belt_exit_materials,
        route.entities,
        default_material=item,
    )
    first_lane = input_lane_ids(
        first_block.ir,
        item,
        target_input,
    )
    first_entity_ids = (
        *source_prefix,
        *(value.id for value in route.entities),
        *first_lane,
    )
    flow_contracts.append(
        FlowContract(
            f"flow-{len(flow_contracts) + 1:03d}-{item}",
            item,
            first_rate,
            source_endpoint_id,
            source_block_id,
            first_block.prepared.id,
            target_input.id,
            tuple(first_entity_ids),
        )
    )
    layout_routes.append(route_contract(route_id, route))
    bus_entity_ids = list(first_entity_ids)
    return PrimaryItemRoute(
        item,
        consumers,
        source_endpoints,
        first_block,
        target_input,
        route,
        source_endpoint_id,
        source_block_id,
        tuple(first_lane),
        tuple(bus_entity_ids),
    )


def _merge_registered_item_sources(
    workspace: CandidateWorkspace,
    primary: PrimaryItemRoute,
    reserved_material_ports: set[tuple[int, int]],
) -> None:
    item = primary.item
    source_endpoints = primary.source_endpoints
    first_block = primary.first_block
    target_input = primary.target_input
    route = primary.route
    first_lane = primary.first_lane
    catalog = workspace.catalog
    allocations = workspace.allocations
    occupied = workspace.occupied
    site_blocked = workspace.site_blocked
    endpoint_port = workspace.endpoint_port
    endpoint_prefix_ids = workspace.endpoint_prefix_ids
    tunnel_occupancy = workspace.tunnel_occupancy
    underground_endpoint_occupancy = workspace.underground_endpoint_occupancy
    capability_fingerprint = workspace.capability_fingerprint
    belt_exit_materials = workspace.belt_exit_materials
    routes = workspace.routes
    flow_contracts = workspace.flow_contracts
    layout_routes = workspace.layout_routes
    for secondary in source_endpoints[1:]:
        incompatible_exits = {
            tile
            for tile, materials in belt_exit_materials.items()
            if any(material and material != item for material in materials)
        }
        branch, merge_entity_id = route_endpoint_merge(
            f"bus-{safe_id(item)}-merge-{safe_id(secondary.id)}",
            endpoint_port[secondary.id],
            route,
            (occupied | site_blocked | reserved_material_ports | incompatible_exits)
            - material_port_route_tiles(endpoint_port[secondary.id]),
            allow_underground=(underground_belts_available(catalog)),
            tunnel_occupancy=tunnel_occupancy,
            endpoint_occupancy=(underground_endpoint_occupancy),
            capability_fingerprint=(capability_fingerprint),
        )
        routes.append(branch)
        register_underground_occupancy(
            branch.entities,
            tunnel_occupancy,
            underground_endpoint_occupancy,
        )
        occupied.update(position_tile(value.position) for value in branch.entities)
        record_belt_exits(
            belt_exit_materials,
            branch.entities,
            default_material=item,
        )
        flow_contracts.append(
            FlowContract(
                f"flow-{len(flow_contracts) + 1:03d}-{item}",
                item,
                next(
                    (
                        value.allocated_rate_per_minute
                        for value in allocations
                        if value.endpoint_id == secondary.id
                    ),
                    0,
                ),
                secondary.id,
                "",
                first_block.prepared.id,
                target_input.id,
                (
                    *endpoint_prefix_ids[secondary.id],
                    *(value.id for value in branch.entities),
                ),
            )
        )
        layout_routes.append(route_contract(branch.label, branch))
        merge_index = next(
            index
            for index, entity in enumerate(route.entities)
            if entity.id == merge_entity_id
        )
        secondary_entity_ids = (
            *endpoint_prefix_ids[secondary.id],
            *(value.id for value in branch.entities),
            *(value.id for value in route.entities[merge_index:]),
            *first_lane,
        )
        flow_contracts[-1] = replace(
            flow_contracts[-1],
            entity_ids=secondary_entity_ids,
        )


def _connect_remaining_item_consumers(
    workspace: CandidateWorkspace,
    primary: PrimaryItemRoute,
    reserved_material_ports: set[tuple[int, int]],
) -> None:
    item = primary.item
    consumers = primary.consumers
    first_block = primary.first_block
    bus_entity_ids = list(primary.bus_entity_ids)
    source_endpoint_id = primary.source_endpoint_id
    source_block_id = primary.source_block_id
    catalog = workspace.catalog
    occupied = workspace.occupied
    site_blocked = workspace.site_blocked
    tunnel_occupancy = workspace.tunnel_occupancy
    underground_endpoint_occupancy = workspace.underground_endpoint_occupancy
    capability_fingerprint = workspace.capability_fingerprint
    belt_exit_materials = workspace.belt_exit_materials
    routes = workspace.routes
    flow_contracts = workspace.flow_contracts
    layout_routes = workspace.layout_routes
    previous_block = first_block
    for target_block, target_rate in consumers[1:]:
        through = through_port(previous_block.ir, item)
        target_input = input_port(target_block.ir, item)
        route_id = f"bus-{safe_id(item)}-to-{safe_id(target_block.prepared.id)}"
        incompatible_exits = {
            tile
            for tile, materials in belt_exit_materials.items()
            if any(material and material != item for material in materials)
        }
        route = emit_port_connection(
            route_id,
            through,
            target_input,
            entity_name="transport-belt",
            entity_type="transport-belt",
            item_name="transport-belt",
            blocked_tiles=(
                occupied | site_blocked | reserved_material_ports | incompatible_exits
            )
            - (
                material_port_route_tiles(through)
                | material_port_route_tiles(target_input)
            ),
            allow_underground=underground_belts_available(catalog),
            tunnel_occupancy=tunnel_occupancy,
            endpoint_occupancy=(underground_endpoint_occupancy),
            capability_fingerprint=capability_fingerprint,
        )
        routes.append(route)
        register_underground_occupancy(
            route.entities,
            tunnel_occupancy,
            underground_endpoint_occupancy,
        )
        occupied.update(position_tile(value.position) for value in route.entities)
        record_belt_exits(
            belt_exit_materials,
            route.entities,
            default_material=item,
        )
        target_lane = input_lane_ids(
            target_block.ir,
            item,
            target_input,
        )
        target_entity_ids = (
            *bus_entity_ids,
            *(value.id for value in route.entities),
            *target_lane,
        )
        flow_contracts.append(
            FlowContract(
                f"flow-{len(flow_contracts) + 1:03d}-{item}",
                item,
                target_rate,
                source_endpoint_id,
                source_block_id,
                target_block.prepared.id,
                target_input.id,
                target_entity_ids,
            )
        )
        layout_routes.append(route_contract(route_id, route))
        previous_block = target_block
        bus_entity_ids = list(target_entity_ids)


def _register_fluid_endpoints(workspace: CandidateWorkspace) -> None:
    fluid_allocations = workspace.fluid_allocations
    fluid_endpoints = workspace.fluid_endpoints
    capability_fingerprint = workspace.capability_fingerprint
    fluid_endpoint_irs: list[BlueprintIR] = []
    allocated_fluid_ids = {
        allocation.endpoint_id
        for allocation in fluid_allocations
        if allocation.allocated_rate_per_minute > 0
    }
    fluid_endpoint_by_id = {
        endpoint.id: endpoint
        for endpoint in fluid_endpoints
        if endpoint.id in allocated_fluid_ids
    }
    fluid_port_by_endpoint: dict[str, BlueprintPort] = {}
    for endpoint in sorted(
        fluid_endpoint_by_id.values(),
        key=lambda value: (
            value.fluid,
            value.position.y,
            value.position.x,
            value.id,
        ),
    ):
        position = endpoint.connection_position or endpoint.position
        facing = (
            endpoint.connection_direction
            if endpoint.connection_direction is not None
            else endpoint.direction
        )
        port = BlueprintPort(
            f"fluid-endpoint:{endpoint.id}",
            "fluid",
            "output",
            position,
            int(facing),
            max(1.0, endpoint.available_rate),
            endpoint.fluid,
        )
        fluid_port_by_endpoint[endpoint.id] = port
        fluid_endpoint_irs.append(
            BlueprintIR(
                label=f"Registered fluid endpoint {endpoint.id}",
                ports=(port,),
                capability_fingerprint=capability_fingerprint,
            )
        )
    workspace.fluid_endpoint_irs = fluid_endpoint_irs
    workspace.fluid_endpoint_by_id = fluid_endpoint_by_id
    workspace.fluid_port_by_endpoint = fluid_port_by_endpoint


def _prepare_fluid_routes(workspace: CandidateWorkspace) -> FluidRouteBatch:
    placed = workspace.placed
    fluid_endpoint_by_id = workspace.fluid_endpoint_by_id
    fluid_port_by_endpoint = workspace.fluid_port_by_endpoint
    fluid_allocations = workspace.fluid_allocations
    fluid_consumers: dict[
        str,
        list[tuple[PlacedBlock, float]],
    ] = defaultdict(list)
    for block in placed:
        for fluid in block.prepared.fluid_input_order:
            fluid_consumers[fluid].append((block, block.prepared.input_rates[fluid]))
    fluid_requests: list[FluidRouteRequest] = []
    fluid_request_rates: dict[str, float] = {}
    fluid_request_endpoint: dict[str, str] = {}
    fluid_request_target: dict[str, tuple[PlacedBlock, BlueprintPort]] = {}
    remaining_by_endpoint = {
        allocation.endpoint_id: allocation.allocated_rate_per_minute
        for allocation in fluid_allocations
        if allocation.allocated_rate_per_minute > 0
    }
    for fluid in sorted(fluid_consumers):
        source_ids = [
            endpoint.id
            for endpoint in sorted(
                fluid_endpoint_by_id.values(),
                key=lambda value: (
                    value.position.y,
                    value.position.x,
                    value.id,
                ),
            )
            if endpoint.fluid == fluid
        ]
        if not source_ids:
            raise CompactLayoutError(f"no allocated fluid endpoint supplies {fluid}")
        source_index = 0
        for target_block, target_rate in sorted(
            fluid_consumers[fluid],
            key=lambda value: (
                value[0].prepared.depth,
                value[0].prepared.id,
            ),
        ):
            remaining_target = target_rate
            target_port = material_input_port(
                target_block.ir,
                "fluid",
                fluid,
            )
            while remaining_target > 1e-6:
                while (
                    source_index < len(source_ids)
                    and remaining_by_endpoint.get(
                        source_ids[source_index],
                        0,
                    )
                    <= 1e-6
                ):
                    source_index += 1
                if source_index >= len(source_ids):
                    raise CompactLayoutError(
                        f"allocated {fluid} rate is insufficient while "
                        f"routing block {target_block.prepared.id}"
                    )
                endpoint_id = source_ids[source_index]
                source_port = fluid_port_by_endpoint[endpoint_id]
                routed_rate = min(
                    remaining_target,
                    remaining_by_endpoint[endpoint_id],
                )
                route_id = (
                    f"fluid-{safe_id(fluid)}-"
                    f"{safe_id(endpoint_id)}-to-"
                    f"{safe_id(target_block.prepared.id)}-"
                    f"{len(fluid_requests) + 1:03d}"
                )
                fluid_requests.append(
                    FluidRouteRequest(
                        route_id,
                        fluid,
                        source_port.position,
                        target_port.position,
                        block_id=target_block.prepared.id,
                        source_clearance=fluid_port_clearance(
                            source_port.position,
                            source_port.facing,
                        ),
                        target_clearance=fluid_port_clearance(
                            target_port.position,
                            target_port.facing,
                        ),
                    )
                )
                fluid_request_rates[route_id] = routed_rate
                fluid_request_endpoint[route_id] = endpoint_id
                fluid_request_target[route_id] = (
                    target_block,
                    target_port,
                )
                remaining_target -= routed_rate
                remaining_by_endpoint[endpoint_id] -= routed_rate
    return FluidRouteBatch(
        tuple(fluid_requests),
        fluid_request_rates,
        fluid_request_endpoint,
        fluid_request_target,
        fluid_consumers,
        fluid_port_by_endpoint,
    )


def _compile_candidate_fluid_routes(
    workspace: CandidateWorkspace,
    batch: FluidRouteBatch,
) -> None:
    fluid_requests = batch.requests
    if not fluid_requests:
        return
    fluid_request_rates = batch.rates
    fluid_request_endpoint = batch.endpoint_ids
    fluid_request_target = batch.targets
    fluid_consumers = batch.consumers
    fluid_endpoint_by_id = workspace.fluid_endpoint_by_id
    catalog = workspace.catalog
    goal = workspace.goal
    placed = workspace.placed
    routes = workspace.routes
    endpoint_irs = workspace.endpoint_irs
    occupied = workspace.occupied
    site_blocked = workspace.site_blocked
    capability_fingerprint = workspace.capability_fingerprint
    flow_contracts = workspace.flow_contracts
    layout_routes = workspace.layout_routes
    route_phases = {
        (
            round(
                position.x - math.floor(position.x),
                6,
            ),
            round(
                position.y - math.floor(position.y),
                6,
            ),
        )
        for request in fluid_requests
        for position in (request.source, request.target)
    }
    if len(route_phases) != 1:
        raise CompactLayoutError(
            "registered fluid endpoints and machine ports use incompatible tile phases"
        )
    route_phase_values = next(iter(route_phases))
    route_phase = Position(
        route_phase_values[0],
        route_phase_values[1],
    )
    endpoint_obstacles = {
        tile
        for endpoint in fluid_endpoint_by_id.values()
        for tile in prototype_footprint_tiles(
            catalog,
            endpoint.entity_name,
            endpoint.position,
        )
    }
    fluid_terminals = (
        {position_tile(request.source) for request in fluid_requests}
        | {position_tile(request.target) for request in fluid_requests}
        | {
            position_tile(position)
            for request in fluid_requests
            for position in (
                *request.source_clearance,
                *request.target_clearance,
            )
        }
    )
    belt_tiles = {
        position_tile(entity.position)
        for value in (
            *tuple(block.ir for block in placed),
            *routes,
        )
        for entity in value.entities
        if entity.name
        in {
            "transport-belt",
            "underground-belt",
        }
    }
    fluid_actions, fluid_action_ids = compile_fluid_pipe_routes(
        fluid_requests,
        blocked_tiles=(occupied | site_blocked | endpoint_obstacles) - fluid_terminals,
        underground_crossing_tiles=belt_tiles,
        action_id_prefix="mixed-pipe",
        idempotency_prefix=f"{goal.id}:mixed-fluid",
        fluid_priority=tuple(sorted(fluid_consumers)),
        compact_straight_runs=True,
    )
    fluid_route_ir, fluid_entity_ids = pipe_actions_to_ir(
        f"{goal.id} external fluid routes",
        fluid_actions,
        fluid_action_ids,
        catalog,
        capability_fingerprint,
        role="external-fluid-routing",
        position_phase=route_phase,
    )
    fixed_entity_tiles = occupied_tiles(
        entity
        for value in (
            *tuple(block.ir for block in placed),
            *endpoint_irs,
            *routes,
        )
        for entity in value.entities
    )
    fluid_geometry_collisions = sorted(
        occupied_tiles(fluid_route_ir.entities) & fixed_entity_tiles
    )
    if fluid_geometry_collisions:
        collision = fluid_geometry_collisions[0]
        fixed_ids = [
            entity.id
            for value in (
                *tuple(block.ir for block in placed),
                *endpoint_irs,
                *routes,
            )
            for entity in value.entities
            if collision in occupied_tiles((entity,))
        ]
        route_ids = [
            entity.id
            for entity in fluid_route_ir.entities
            if collision in occupied_tiles((entity,))
        ]
        raise CompactLayoutError(
            "external fluid geometry intersects the completed "
            f"item/core IR at {collision}: "
            f"{fixed_ids[:2]} vs {route_ids[:2]}"
        )
    routes.append(fluid_route_ir)
    occupied.update(occupied_tiles(fluid_route_ir.entities))
    for request in fluid_requests:
        target_block, target_port = fluid_request_target[request.id]
        internal_ids = tuple(
            entity.id
            for entity in target_block.ir.entities
            if entity.metadata.get("role") == "internal-fluid-manifold"
            and entity.metadata.get("material_name") == request.fluid
        )
        entity_ids = tuple(
            dict.fromkeys(
                (
                    *fluid_entity_ids.get(request.id, ()),
                    *internal_ids,
                )
            )
        )
        flow_contracts.append(
            FlowContract(
                f"flow-{len(flow_contracts) + 1:03d}-{request.fluid}",
                request.fluid,
                fluid_request_rates[request.id],
                "",
                "",
                target_block.prepared.id,
                target_port.id,
                entity_ids,
                "fluid",
                fluid_request_endpoint[request.id],
            )
        )
        layout_routes.append(
            {
                "id": request.id,
                "kind": "fluid",
                "material_name": request.fluid,
                "source_fluid_endpoint_id": (fluid_request_endpoint[request.id]),
                "target_block_id": target_block.prepared.id,
                "target_port_id": target_port.id,
                "entity_ids": list(entity_ids),
                "tile_count": len(entity_ids),
            }
        )


def _connect_candidate_power(workspace: CandidateWorkspace) -> None:
    catalog = workspace.catalog
    goal = workspace.goal
    placed = workspace.placed
    endpoint_irs = workspace.endpoint_irs
    fluid_endpoint_irs = workspace.fluid_endpoint_irs
    routes = workspace.routes
    occupied = workspace.occupied
    site_blocked = workspace.site_blocked
    belt_exit_materials = workspace.belt_exit_materials
    capability_fingerprint = workspace.capability_fingerprint
    existing_power = workspace.existing_power
    layout_routes = workspace.layout_routes
    coverage_ir = ensure_power_coverage(
        catalog,
        (
            *tuple(value.ir for value in placed),
            *endpoint_irs,
            *fluid_endpoint_irs,
            *routes,
        ),
        occupied | site_blocked | set(belt_exit_materials),
        capability_fingerprint,
    )
    occupied.update(occupied_tiles(coverage_ir.entities))
    power_ir, power_routes, power_parents = connect_power(
        goal,
        catalog,
        (
            *tuple(value.ir for value in placed),
            *endpoint_irs,
            *fluid_endpoint_irs,
            *routes,
            coverage_ir,
        ),
        existing_power,
        occupied | site_blocked,
        capability_fingerprint,
    )
    layout_routes.extend(power_routes)
    workspace.coverage_ir = coverage_ir
    workspace.power_ir = power_ir
    workspace.power_parents = power_parents


def _assemble_candidate_plan(workspace: CandidateWorkspace) -> PlanRevision:
    registry = workspace.registry
    goal = workspace.goal
    snapshot = workspace.snapshot
    catalog = workspace.catalog
    placed = workspace.placed
    endpoint_irs = workspace.endpoint_irs
    fluid_endpoint_irs = workspace.fluid_endpoint_irs
    routes = workspace.routes
    coverage_ir = workspace.coverage_ir
    power_ir = workspace.power_ir
    power_parents = workspace.power_parents
    capability_fingerprint = workspace.capability_fingerprint
    district_size = workspace.district_size
    all_instances = workspace.all_instances
    layout_routes = workspace.layout_routes
    verification_targets = workspace.verification_targets
    evaluation = workspace.evaluation
    revision = workspace.revision
    risk = workspace.risk
    endpoint_by_id = workspace.endpoint_by_id
    allocations = workspace.allocations
    fluid_endpoint_by_id = workspace.fluid_endpoint_by_id
    fluid_allocations = workspace.fluid_allocations
    compiler_version = workspace.compiler_version
    flow_contracts = workspace.flow_contracts
    assert coverage_ir is not None and power_ir is not None
    all_values = (
        *tuple(value.ir for value in placed),
        *endpoint_irs,
        *fluid_endpoint_irs,
        *routes,
        coverage_ir,
        power_ir,
    )
    final_entities = tuple(
        bind_power_parent(entity, power_parents.get(entity.id))
        for value in all_values
        for entity in value.entities
    )
    final_ir = BlueprintIR(
        label=goal.title or f"Compact {goal.target_item}",
        description=(
            "Blueprint-first compact production compiled from live "
            "recipes and typed material ports."
        ),
        entities=final_entities,
        ports=tuple(port for value in all_values for port in value.ports),
        capability_fingerprint=capability_fingerprint,
    )
    final_ir.validate(catalog).require()
    core_bounds = union_bounds(value.ir.bounds for value in placed)
    if (
        core_bounds["right"] - core_bounds["left"] > district_size
        or core_bounds["bottom"] - core_bounds["top"] > district_size
    ):
        raise CompactLayoutError(
            f"production core exceeds {district_size}x{district_size}"
        )
    action_id_by_entity = {
        entity.id: f"layout-build-{index:05d}"
        for index, entity in enumerate(
            sorted(final_ir.entities, key=lambda value: value.id),
            1,
        )
    }
    production_blocks = tuple(
        production_block(
            value,
            action_id_by_entity,
        )
        for value in sorted(
            placed,
            key=lambda item: (
                item.prepared.depth,
                item.prepared.id,
            ),
        )
    )
    material_flows = tuple(
        MaterialFlow(
            value.id,
            value.item,
            value.rate,
            value.source_endpoint_id,
            value.source_block_id,
            value.target_block_id,
            value.target_port_id,
            tuple(action_id_by_entity[entity_id] for entity_id in value.entity_ids),
            value.material_kind,
            value.source_fluid_endpoint_id,
        )
        for value in flow_contracts
    )
    layout_contract = make_layout_contract(
        final_ir,
        registry,
        all_instances,
        capability_fingerprint=capability_fingerprint,
        world_profile_fingerprint=str(
            goal.constraints.get(
                "world_profile_fingerprint",
                "",
            )
        ),
        site_context=snapshot.site_context,
        seed=int(goal.constraints.get("seed", 0)),
        routes=layout_routes,
        production_core_bounds=core_bounds,
        catalog=catalog,
        compiler_version=compiler_version,
    )
    target_rate = goal.target_rate or 60
    verification = VerificationSpec(
        goal.target_item,
        target_rate,
        target_rate * 0.9,
        targets=verification_targets,
    )
    expected_metrics = {
        value.item: value.target_rate_per_minute for value in verification_targets
    }
    expected_metrics["layout_area_tiles"] = float(evaluation.area)
    expected_metrics["estimated_power_kw"] = sum(
        value.prepared.node.machine_count * value.prepared.node.machine.energy_usage_kw
        for value in placed
    )
    plan = BlueprintActionCompiler().compile(
        final_ir,
        goal,
        catalog,
        layout_contract,
        revision=revision,
        title=goal.title or f"Produce {goal.target_item}",
        summary=(
            f"Compact BlueprintIR factory using {len(placed)} blocks "
            f"inside a {district_size}x{district_size} production district."
        ),
        production_blocks=production_blocks,
        material_flows=material_flows,
        verification=verification,
        risk=risk,
        package_count=2,
        input_endpoints=tuple(endpoint_by_id.values()),
        input_allocations=allocations,
        fluid_endpoints=tuple(
            sorted(
                fluid_endpoint_by_id.values(),
                key=lambda value: value.id,
            )
        ),
        fluid_allocations=fluid_allocations,
        planner_version=compiler_version,
        expected_metrics=expected_metrics,
    )
    plan_action_by_id = {action.id: action for action in plan.actions}
    fluid_flow_contracts = [
        {
            "id": flow.id if index == 0 else f"{flow.id}:branch-{index + 1}",
            "fluid": flow.item,
            "source_fluid_endpoint_id": (flow.source_fluid_endpoint_id),
            "target_block_id": flow.target_block_id,
            "target_port_id": flow.ingredient_port_id,
            "action_ids": list(chain),
        }
        for flow in plan.material_flows
        if flow.material_kind == "fluid"
        for index, chain in enumerate(
            pipe_route_chains(tuple(flow.action_ids), plan_action_by_id)
            or (tuple(flow.action_ids),)
        )
    ]
    if fluid_flow_contracts and plan.verification is not None:
        verification = replace(
            plan.verification,
            contracts={
                **plan.verification.contracts,
                "fluid_routes": fluid_flow_contracts,
            },
        )
        plan = replace(plan, verification=verification)
    warmup, deadline = material_flow_verification_timing(
        plan.actions,
        plan.material_flows,
        catalog,
    )
    plan = replace(
        plan,
        verification=replace(
            verification,
            warmup_ticks=warmup,
            deadline_ticks=deadline,
        ),
    )
    validate_action_dependencies(plan.actions)
    validate_material_flows(
        plan.actions,
        (flow for flow in plan.material_flows if flow.material_kind == "item"),
    )
    validate_fluid_material_flows(
        plan.actions,
        (flow for flow in plan.material_flows if flow.material_kind == "fluid"),
    )
    validate_dedicated_belt_connections(plan.actions)
    return plan
