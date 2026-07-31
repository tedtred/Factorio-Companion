from __future__ import annotations

import math
import time
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Any, Iterable

from .blueprint_ir import BlueprintEntity, BlueprintIR, BlueprintPort
from .compact_layout import (
    CompactLayoutError,
    CompactLayoutSearch,
    PackBlock,
    PackFlow,
    PackPort,
    PackedCandidate,
)
from .copilot_models import (
    GeometryTemplateInstance,
    GoalSpec,
    InputAllocation,
    InputEndpoint,
    MaterialFlow,
    PlanRevision,
    ProductionBlock,
    RiskAssessment,
    VerificationSpec,
    VerificationTarget,
)
from .geometry_emitters import (
    _occupied_tiles,
    _underground_belts_available,
    emit_machine_grid,
    emit_port_connection,
)
from .geometry_templates import (
    BlueprintActionCompiler,
    GeometryTemplateError,
    GeometryTemplateRegistry,
    make_layout_contract,
)
from .models import Direction, Position, WorldSnapshot
from .procedural_planner import (
    MachineSpec,
    ProductionNode,
    PrototypeCatalog,
    _bounded_wire_path,
    _material_flow_verification_timing,
    _site_blocker_tiles,
    _validate_action_dependencies,
    _validate_dedicated_belt_connections,
    _validate_material_flows,
    fluid_connection_points,
)


COMPACT_SOLID_PLANNER_VERSION = "blueprint-modular-v1"


@dataclass(frozen=True)
class _PreparedBlock:
    id: str
    node: ProductionNode
    depth: int
    product: str
    input_order: tuple[str, ...]
    input_rates: dict[str, float]
    output_rate: float
    local_ir: BlueprintIR
    local_instances: tuple[GeometryTemplateInstance, ...]
    local_routes: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class _PlacedBlock:
    prepared: _PreparedBlock
    ir: BlueprintIR
    instances: tuple[GeometryTemplateInstance, ...]
    routes: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class _FlowContract:
    id: str
    item: str
    rate: float
    source_endpoint_id: str
    source_block_id: str
    target_block_id: str
    target_port_id: str
    entity_ids: tuple[str, ...]


@dataclass(frozen=True)
class _SolidLogistics:
    belt_name: str
    inserter_name: str
    long_handed_inserter_name: str
    chest_name: str
    pole_name: str
    inserter_capacity_per_minute: float
    long_handed_capacity_per_minute: float


class CompactSolidProductionCompiler:
    """Compile enabled one-to-three-item recipe graphs through BlueprintIR."""

    def __init__(
        self,
        registry: GeometryTemplateRegistry | None = None,
    ):
        self.registry = registry or GeometryTemplateRegistry.load_default()

    def compile(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        nodes: list[ProductionNode],
        endpoints: tuple[InputEndpoint, ...],
        allocations: tuple[InputAllocation, ...],
        anchor: Position,
        revision: int,
        *,
        verification_targets: tuple[VerificationTarget, ...],
        risk: RiskAssessment,
        planner_workers: int | None = None,
    ) -> PlanRevision:
        started = time.monotonic()
        if not nodes:
            raise CompactLayoutError(
                "compact production requires at least one recipe block"
            )
        capability_fingerprint = str(
            goal.constraints.get("capability_fingerprint", "")
        )
        logistics = _select_solid_logistics(
            catalog,
            requires_long_handed=any(
                len(node.recipe.ingredients) >= 2 for node in nodes
            ),
        )
        depth_by_recipe = _recipe_depths(nodes)
        consumers_by_product: dict[str, int] = defaultdict(int)
        products = {
            product.name
            for node in nodes
            for product in node.recipe.products
        }
        for node in nodes:
            for ingredient in node.recipe.ingredients:
                if ingredient.name in products:
                    consumers_by_product[ingredient.name] += 1
        prepared_values: list[_PreparedBlock] = []
        for node in sorted(
            nodes,
            key=lambda value: (
                depth_by_recipe[value.recipe.name],
                value.recipe.name,
            ),
        ):
            depth = depth_by_recipe[node.recipe.name]
            is_final = any(
                product.name == goal.target_item
                for product in node.recipe.products
            )
            prepared_values.append(
                self._prepare_block(
                    node,
                    depth,
                    consumers_by_product,
                    catalog,
                    capability_fingerprint,
                    logistics,
                    (
                        max(
                            1,
                            int(
                                goal.constraints.get(
                                    "minimum_output_buffers",
                                    1,
                                )
                            ),
                        )
                        if is_final
                        else 1
                    ),
                )
            )
        prepared = tuple(prepared_values)
        pack_blocks = tuple(
            _pack_block(value)
            for value in prepared
            if value.local_ir.bounds is not None
        )
        source_by_item = {value.product: value for value in prepared}
        pack_flows = tuple(
            PackFlow(
                f"pack:{ingredient.name}:"
                f"{source.id if source is not None else 'endpoint'}:"
                f"{target.id}",
                source.id if source is not None else "",
                target.id,
                target.input_rates[ingredient.name],
                (
                    _source_port(
                        source.local_ir,
                        ingredient.name,
                    ).id
                    if source is not None
                    else ""
                ),
                _input_port(target.local_ir, ingredient.name).id,
            )
            for target in prepared
            for ingredient in target.node.recipe.ingredients
            for source in (source_by_item.get(ingredient.name),)
        )
        district_size = int(
            goal.constraints.get(
                "compact_district_size",
                (
                    32
                    if (goal.target_item == "automation-science-pack")
                    else 64
                ),
            )
        )
        search = CompactLayoutSearch(
            maximum_candidates=256,
            deadline_seconds=max(
                0.1,
                10.0 - (time.monotonic() - started),
            ),
        ).search(
            pack_blocks,
            pack_flows,
            width=district_size,
            height=district_size,
            seed=int(goal.constraints.get("seed", 0)),
            planner_workers=planner_workers,
        )
        prepared_by_id = {value.id: value for value in prepared}
        site_blocked = _site_blocker_tiles(
            goal.constraints.get("site_blockers")
            or (snapshot.site_context or {}).get("blockers")
            or ()
        )
        allocated_endpoint_ids = {
            allocation.endpoint_id
            for allocation in allocations
            if allocation.allocated_rate_per_minute > 0
        }
        site_blocked.update(
            tile
            for endpoint in endpoints
            if endpoint.id not in allocated_endpoint_ids
            for tile in _reserved_endpoint_egress_tiles(endpoint)
        )
        existing_power = tuple(
            sorted(
                (
                    (
                        Position.from_dict(value.get("position")),
                        str(value.get("name", "medium-electric-pole")),
                    )
                    for value in (
                        snapshot.site_context or {}
                    ).get("power_poles", [])
                ),
                key=lambda value: (
                    value[0].y,
                    value[0].x,
                    value[1],
                ),
            )
        )
        if not existing_power:
            raise CompactLayoutError(
                "compact production requires a live powered pole anchor"
            )
        anchor_offsets = _compact_anchor_offsets(
            district_size,
        )
        coordinate_phase = _endpoint_coordinate_phase(
            endpoints,
            allocations,
        )
        endpoint_items = {value.item for value in endpoints}
        internally_invalid: set[str] = set()
        errors: list[str] = []
        for offset_x, offset_y in anchor_offsets:
            for candidate, evaluation in search.ranked_candidates:
                if candidate.id in internally_invalid:
                    continue
                core_origin = Position(
                    round(anchor.x)
                    + offset_x
                    + coordinate_phase.x,
                    round(anchor.y)
                    + offset_y
                    + coordinate_phase.y,
                )
                if not _core_origin_within_bounds(
                    core_origin,
                    district_size,
                    goal.constraints.get("construction_bounds"),
                ):
                    continue
                try:
                    return self._compose_candidate(
                        goal,
                        snapshot,
                        catalog,
                        tuple(prepared_by_id[value.block_id] for value in candidate.placements),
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
                    )
                except (
                    CompactLayoutError,
                    GeometryTemplateError,
                    ValueError,
                ) as exc:
                    scope = _compact_failure_scope(
                        str(exc),
                        endpoint_items,
                    )
                    errors.append(f"[{scope}] {exc}")
                    if scope == "internal":
                        internally_invalid.add(candidate.id)
                    if time.monotonic() - started >= 10:
                        break
            if time.monotonic() - started >= 10:
                break
        detail = "; ".join(dict.fromkeys(errors[-8:]))
        raise CompactLayoutError(
            "no compact BlueprintIR candidate routed and validated"
            + (f": {detail}" if detail else "")
        )

    def _prepare_block(
        self,
        node: ProductionNode,
        depth: int,
        consumers_by_product: dict[str, int],
        catalog: PrototypeCatalog,
        capability_fingerprint: str,
        logistics: _SolidLogistics,
        minimum_output_buffers: int,
        *,
        block_id: str = "",
    ) -> _PreparedBlock:
        ingredients = tuple(
            value
            for value in node.recipe.ingredients
            if value.type == "item"
        )
        if len(ingredients) != len(node.recipe.ingredients):
            raise CompactLayoutError(
                f"{node.recipe.name} is not a solid-item recipe"
            )
        if not 1 <= len(ingredients) <= 3:
            raise CompactLayoutError(
                f"{node.recipe.name} needs {len(ingredients)} ingredients; "
                "compact solid templates support one to three"
            )
        products = tuple(
            value
            for value in node.recipe.products
            if value.type == "item" and value.probability == 1
        )
        if len(products) != 1:
            raise CompactLayoutError(
                f"{node.recipe.name} needs one deterministic item output"
            )
        product = products[0].name
        input_rates = {
            value.name: node.crafts_per_minute * value.amount
            for value in ingredients
        }
        ordered = tuple(
            sorted(
                ingredients,
                key=lambda value: (
                    -input_rates[value.name],
                    value.name,
                ),
            )
        )
        template_id = {
            1: "solid-one-input-v1",
            2: "solid-two-input-v1",
            3: "solid-three-input-v1",
        }[len(ordered)]
        block_id = block_id or f"block-{depth:02d}-{node.recipe.name}"
        bindings = {
            f"input-{index}": value.name
            for index, value in enumerate(ordered, 1)
        }
        bindings["output"] = product
        inserter_counts: dict[str, int] = {}
        for index, ingredient in enumerate(ordered, 1):
            capacity = (
                logistics.long_handed_capacity_per_minute
                if index == 2
                else logistics.inserter_capacity_per_minute
            )
            inserter_counts[f"input-inserter-{index}"] = max(
                1,
                math.ceil(
                    input_rates[ingredient.name]
                    / node.machine_count
                    / capacity
                ),
            )
        output_rate = node.crafts_per_minute * products[0].amount
        inserter_counts["output-inserter"] = max(
            1,
            math.ceil(
                output_rate
                / node.machine_count
                / logistics.inserter_capacity_per_minute
            ),
        )
        substitutions = {
            "input-inserter-1": logistics.inserter_name,
            "input-inserter-2": logistics.long_handed_inserter_name,
            "input-inserter-3": logistics.inserter_name,
            "output-inserter": logistics.inserter_name,
            "output-buffer": logistics.chest_name,
            "power": logistics.pole_name,
        }
        has_downstream = consumers_by_product.get(product, 0) > 0
        machines_per_row = (
            5 if node.recipe.name == "automation-science-pack" else 4
        )
        connect_output_rows = (
            has_downstream
            or node.recipe.name != "automation-science-pack"
            or node.machine_count <= machines_per_row
        )
        instances, grid, routes = emit_machine_grid(
            self.registry,
            template_id,
            block_id,
            Position(0, 0),
            catalog,
            machine_count=node.machine_count,
            machines_per_row=machines_per_row,
            machine_spacing=5,
            row_spacing=16,
            block_id=block_id,
            recipe=node.recipe.name,
            machine_name=node.machine.name,
            substitutions=substitutions,
            port_bindings=bindings,
            inserter_counts=inserter_counts,
            connect_output_rows=connect_output_rows,
            capability_fingerprint=capability_fingerprint,
        )
        if (
            "fluid" in node.recipe.category
            and node.machine.fluidboxes
        ):
            grid = _reserve_fluid_input_ports(
                grid,
                node.machine,
                block_id,
            )
        decorated = _decorate_solid_block(
            grid,
            catalog,
            block_id,
            product,
            output_rate=output_rate,
            has_downstream=has_downstream,
            minimum_output_buffers=minimum_output_buffers,
            logistics=logistics,
        )
        decorated = _bind_full_port_ids(decorated)
        return _PreparedBlock(
            block_id,
            node,
            depth,
            product,
            tuple(value.name for value in ordered),
            input_rates,
            output_rate,
            decorated,
            instances,
            routes,
        )

    def _compose_candidate(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        _prepared_in_candidate_order: tuple[_PreparedBlock, ...],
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
        logistics: _SolidLogistics,
    ) -> PlanRevision:
        prepared_by_id = {
            value.id: value for value in _prepared_in_candidate_order
        }
        placed: list[_PlacedBlock] = []
        all_instances: list[GeometryTemplateInstance] = []
        layout_routes: list[dict[str, Any]] = []
        for placement in candidate.placements:
            prepared = prepared_by_id[placement.block_id]
            rotated = prepared.local_ir.transformed(
                quarter_turns=placement.rotation,
            )
            bounds = rotated.bounds
            if bounds is None:
                raise CompactLayoutError(
                    f"block {prepared.id} has no geometry"
                )
            rotated_occupied = _packing_tiles(rotated)
            if not rotated_occupied:
                raise CompactLayoutError(
                    f"block {prepared.id} has no occupied geometry"
                )
            translation = Position(
                core_origin.x
                + placement.x
                - min(value[0] for value in rotated_occupied),
                core_origin.y
                + placement.y
                - min(value[1] for value in rotated_occupied),
            )
            transformed = rotated.transformed(
                translation=translation,
            )
            transformed_instances = tuple(
                _transform_instance(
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
                _PlacedBlock(
                    prepared,
                    transformed,
                    transformed_instances,
                    transformed_routes,
                )
            )
            all_instances.extend(transformed_instances)
            layout_routes.extend(transformed_routes)

        base_entities = tuple(
            entity
            for block in placed
            for entity in block.ir.entities
        )
        base_ir = BlueprintIR(
            label=f"{goal.title or goal.target_item} compact core",
            entities=base_entities,
            ports=tuple(
                port
                for block in placed
                for port in block.ir.ports
            ),
            capability_fingerprint=capability_fingerprint,
        )
        base_ir.validate(catalog).require()
        occupied = _occupied_tiles(base_entities)
        output_service_tiles: set[tuple[int, int]] = set()
        for block in placed:
            block_service = _output_service_tiles(block.ir)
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
            tile
            for block in placed
            for tile in _fluid_port_service_tiles(block.ir.ports)
        )
        collisions = sorted(occupied & site_blocked)
        if collisions:
            raise CompactLayoutError(
                f"compact core intersects live blockers at {collisions[0]}"
            )

        endpoint_irs: list[BlueprintIR] = []
        endpoint_port: dict[str, BlueprintPort] = {}
        endpoint_prefix_ids: dict[str, tuple[str, ...]] = {}
        allocated_ids = {
            value.endpoint_id
            for value in allocations
            if value.allocated_rate_per_minute > 0
        }
        endpoint_by_id = {
            value.id: value
            for value in endpoints
            if value.id in allocated_ids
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
            endpoint_ir, port, prefix_ids = _endpoint_egress_ir(
                endpoint,
                catalog,
                capability_fingerprint,
                logistics,
            )
            endpoint_irs.append(endpoint_ir)
            endpoint_port[endpoint.id] = port
            endpoint_prefix_ids[endpoint.id] = prefix_ids
        occupied.update(
            _occupied_tiles(
                entity
                for value in endpoint_irs
                for entity in value.entities
            )
        )
        belt_exit_materials: dict[
            tuple[int, int],
            set[str],
        ] = defaultdict(set)
        _record_belt_exits(
            belt_exit_materials,
            (
                entity
                for value in (*tuple(item.ir for item in placed), *endpoint_irs)
                for entity in value.entities
            ),
        )

        source_block_by_item = {
            value.prepared.product: value
            for value in placed
        }
        consumers_by_item: dict[
            str,
            list[tuple[_PlacedBlock, float]],
        ] = defaultdict(list)
        for value in placed:
            for item in value.prepared.input_order:
                consumers_by_item[item].append(
                    (value, value.prepared.input_rates[item])
                )
        reserved_material_ports = {
            _tile(port.position)
            for value in placed
            for port in value.ir.ports
            if port.material_kind in {"item", "fluid"}
        }
        reserved_material_ports.update(
            _tile(port.position) for port in endpoint_port.values()
        )
        routes: list[BlueprintIR] = []
        flow_contracts: list[_FlowContract] = []
        for item in sorted(
            consumers_by_item,
            key=lambda name: (
                min(
                    value.prepared.depth
                    for value, _ in consumers_by_item[name]
                ),
                name,
            ),
        ):
            consumers = sorted(
                consumers_by_item[item],
                key=lambda value: (
                    value[0].prepared.depth,
                    value[0].prepared.id,
                ),
            )
            incompatible_exits = {
                tile
                for tile, materials in belt_exit_materials.items()
                if any(material and material != item for material in materials)
            }
            source_block = source_block_by_item.get(item)
            source_endpoints = [
                value
                for value in endpoint_by_id.values()
                if value.item == item
            ]
            if source_block is None and not source_endpoints:
                raise CompactLayoutError(
                    f"no source supplies compact material bus {item}"
                )
            first_block, first_rate = consumers[0]
            target_input = _input_port(first_block.ir, item)
            if source_block is not None:
                source_port = _source_port(source_block.ir, item)
                source_prefix = _source_prefix_ids(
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
            route_id = (
                f"bus-{_safe_id(item)}-to-"
                f"{_safe_id(first_block.prepared.id)}"
            )
            route = emit_port_connection(
                route_id,
                source_port,
                target_input,
                entity_name="transport-belt",
                entity_type="transport-belt",
                item_name="transport-belt",
                blocked_tiles=(
                    occupied
                    | site_blocked
                    | reserved_material_ports
                    | incompatible_exits
                )
                - {
                    _tile(source_port.position),
                    _tile(target_input.position),
                },
                allow_underground=_underground_belts_available(
                    catalog
                ),
                capability_fingerprint=capability_fingerprint,
            )
            routes.append(route)
            occupied.update(
                _tile(value.position) for value in route.entities
            )
            _record_belt_exits(
                belt_exit_materials,
                route.entities,
                default_material=item,
            )
            first_lane = _input_lane_ids(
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
                _FlowContract(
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
            layout_routes.append(
                _route_contract(route_id, route)
            )
            bus_entity_ids = list(first_entity_ids)
            if source_block is None:
                for secondary in source_endpoints[1:]:
                    incompatible_exits = {
                        tile
                        for tile, materials in belt_exit_materials.items()
                        if any(
                            material and material != item
                            for material in materials
                        )
                    }
                    branch, merge_entity_id = _route_endpoint_merge(
                        f"bus-{_safe_id(item)}-merge-"
                        f"{_safe_id(secondary.id)}",
                        endpoint_port[secondary.id],
                        route,
                        (
                            occupied
                            | site_blocked
                            | reserved_material_ports
                            | incompatible_exits
                        )
                        - {_tile(endpoint_port[secondary.id].position)},
                        allow_underground=(
                            _underground_belts_available(catalog)
                        ),
                        capability_fingerprint=(
                            capability_fingerprint
                        ),
                    )
                    routes.append(branch)
                    occupied.update(
                        _tile(value.position)
                        for value in branch.entities
                    )
                    _record_belt_exits(
                        belt_exit_materials,
                        branch.entities,
                        default_material=item,
                    )
                    flow_contracts.append(
                        _FlowContract(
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
                    layout_routes.append(
                        _route_contract(branch.label, branch)
                    )
                    merge_index = next(
                        index
                        for index, entity in enumerate(route.entities)
                        if entity.id == merge_entity_id
                    )
                    secondary_entity_ids = (
                        *endpoint_prefix_ids[secondary.id],
                        *(value.id for value in branch.entities),
                        *(
                            value.id
                            for value in route.entities[merge_index:]
                        ),
                        *first_lane,
                    )
                    flow_contracts[-1] = replace(
                        flow_contracts[-1],
                        entity_ids=secondary_entity_ids,
                    )
            previous_block = first_block
            for target_block, target_rate in consumers[1:]:
                through = _through_port(previous_block.ir, item)
                target_input = _input_port(target_block.ir, item)
                route_id = (
                    f"bus-{_safe_id(item)}-to-"
                    f"{_safe_id(target_block.prepared.id)}"
                )
                incompatible_exits = {
                    tile
                    for tile, materials in belt_exit_materials.items()
                    if any(
                        material and material != item
                        for material in materials
                    )
                }
                route = emit_port_connection(
                    route_id,
                    through,
                    target_input,
                    entity_name="transport-belt",
                    entity_type="transport-belt",
                    item_name="transport-belt",
                    blocked_tiles=(
                        occupied
                        | site_blocked
                        | reserved_material_ports
                        | incompatible_exits
                    )
                    - {
                        _tile(through.position),
                        _tile(target_input.position),
                    },
                    allow_underground=_underground_belts_available(
                        catalog
                    ),
                    capability_fingerprint=capability_fingerprint,
                )
                routes.append(route)
                occupied.update(
                    _tile(value.position) for value in route.entities
                )
                _record_belt_exits(
                    belt_exit_materials,
                    route.entities,
                    default_material=item,
                )
                target_lane = _input_lane_ids(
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
                    _FlowContract(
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
                layout_routes.append(_route_contract(route_id, route))
                previous_block = target_block
                bus_entity_ids = list(target_entity_ids)

        coverage_ir = _ensure_power_coverage(
            catalog,
            (*tuple(value.ir for value in placed), *endpoint_irs, *routes),
            occupied | site_blocked | set(belt_exit_materials),
            capability_fingerprint,
        )
        occupied.update(_occupied_tiles(coverage_ir.entities))
        power_ir, power_routes = _connect_power(
            goal,
            catalog,
            (
                *tuple(value.ir for value in placed),
                *endpoint_irs,
                *routes,
                coverage_ir,
            ),
            existing_power,
            occupied | site_blocked,
            capability_fingerprint,
        )
        layout_routes.extend(power_routes)
        all_values = (
            *tuple(value.ir for value in placed),
            *endpoint_irs,
            *routes,
            coverage_ir,
            power_ir,
        )
        final_ir = BlueprintIR(
            label=goal.title or f"Compact {goal.target_item}",
            description=(
                "Blueprint-first compact production compiled from live "
                "recipes and typed material ports."
            ),
            entities=tuple(
                entity
                for value in all_values
                for entity in value.entities
            ),
            ports=tuple(
                port
                for value in all_values
                for port in value.ports
            ),
            capability_fingerprint=capability_fingerprint,
        )
        final_ir.validate(catalog).require()
        core_bounds = _union_bounds(
            value.ir.bounds for value in placed
        )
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
            _production_block(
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
                tuple(
                    action_id_by_entity[entity_id]
                    for entity_id in value.entity_ids
                ),
            )
            for value in flow_contracts
        )
        layout_contract = make_layout_contract(
            final_ir,
            self.registry,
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
        )
        target_rate = goal.target_rate or 60
        verification = VerificationSpec(
            goal.target_item,
            target_rate,
            target_rate * 0.9,
            targets=verification_targets,
        )
        expected_metrics = {
            value.item: value.target_rate_per_minute
            for value in verification_targets
        }
        expected_metrics["layout_area_tiles"] = float(
            evaluation.area
        )
        expected_metrics["estimated_power_kw"] = sum(
            value.prepared.node.machine_count
            * value.prepared.node.machine.energy_usage_kw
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
            expected_metrics=expected_metrics,
        )
        warmup, deadline = _material_flow_verification_timing(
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
        _validate_action_dependencies(plan.actions)
        _validate_material_flows(plan.actions, plan.material_flows)
        _validate_dedicated_belt_connections(plan.actions)
        return plan


def _reserve_fluid_input_ports(
    ir: BlueprintIR,
    machine: MachineSpec,
    block_id: str,
) -> BlueprintIR:
    fluidbox_indices = tuple(
        sorted(
            {
                fluidbox.index
                for fluidbox in machine.fluidboxes
                if fluidbox.production_type in {
                    "input",
                    "input-output",
                }
            }
        )
    )
    if not fluidbox_indices:
        return ir

    entities = list(ir.entities)
    fixed_entities = [
        entity
        for entity in entities
        if entity.entity_type != "electric-pole"
    ]
    occupied = _occupied_tiles(fixed_entities)
    reserved: set[tuple[int, int]] = set()
    ports = list(ir.ports)
    machines = sorted(
        (
            entity
            for entity in entities
            if entity.recipe and entity.name == machine.name
        ),
        key=lambda value: (
            value.position.y,
            value.position.x,
            value.id,
        ),
    )
    for machine_entity in machines:
        selected_direction: int | None = None
        selected_ports: list[tuple[int, Position, int]] = []
        selected_tiles: set[tuple[int, int]] = set()
        for direction in (
            Direction.NORTH,
            Direction.WEST,
            Direction.SOUTH,
            Direction.EAST,
        ):
            candidate_ports: list[tuple[int, Position, int]] = []
            candidate_tiles: set[tuple[int, int]] = set()
            valid = True
            for fluidbox_index in fluidbox_indices:
                selected: tuple[
                    int,
                    Position,
                    int,
                    set[tuple[int, int]],
                ] | None = None
                for port_position, port_direction in (
                    fluid_connection_points(
                        machine,
                        machine_entity.position,
                        direction=int(direction),
                        fluidbox_index=fluidbox_index,
                    )
                ):
                    vector = _direction_vector(port_direction)
                    service_tiles = {
                        _tile(
                            _offset(
                                port_position,
                                vector,
                                distance,
                            )
                        )
                        for distance in range(0, 3)
                    }
                    if service_tiles & (
                        occupied | reserved | candidate_tiles
                    ):
                        continue
                    selected = (
                        fluidbox_index,
                        port_position,
                        port_direction,
                        service_tiles,
                    )
                    break
                if selected is None:
                    valid = False
                    break
                candidate_ports.append(selected[:3])
                candidate_tiles.update(selected[3])
            if valid:
                selected_direction = int(direction)
                selected_ports = candidate_ports
                selected_tiles = candidate_tiles
                break
        if selected_direction is None:
            raise CompactLayoutError(
                f"block {block_id} has no collision-free fluid input "
                f"orientation for machine {machine_entity.id}"
            )
        reserved.update(selected_tiles)
        entity_index = entities.index(machine_entity)
        entities[entity_index] = replace(
            machine_entity,
            direction=selected_direction,
        )
        for fluidbox_index, port_position, port_direction in selected_ports:
            ports.append(
                BlueprintPort(
                    (
                        f"{machine_entity.id}:"
                        f"fluid-input-{fluidbox_index}"
                    ),
                    "fluid",
                    "input",
                    port_position,
                    port_direction,
                    12000,
                    f"fluidbox-{fluidbox_index}",
                )
            )

    entities = [
        entity
        for entity in entities
        if (
            entity.entity_type != "electric-pole"
            or _occupied_tiles((entity,)).isdisjoint(reserved)
        )
    ]
    return replace(
        ir,
        entities=tuple(entities),
        ports=tuple(ports),
    )


def _decorate_solid_block(
    ir: BlueprintIR,
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    *,
    output_rate: float,
    has_downstream: bool,
    logistics: _SolidLogistics,
    minimum_output_buffers: int = 1,
) -> BlueprintIR:
    entities = list(ir.entities)
    ports = list(ir.ports)
    output_ports = [
        value
        for value in ports
        if value.material_kind == "item"
        and value.direction == "output"
        and value.material_name == product
    ]
    if not output_ports:
        raise CompactLayoutError(
            f"block {block_id} has no typed output port for {product}"
        )
    output_ports.sort(key=lambda value: value.id)
    output = output_ports[0]
    if has_downstream:
        ports.remove(output)
    else:
        output_port_ids = {value.id for value in output_ports}
        ports = [
            value for value in ports if value.id not in output_port_ids
        ]
    output_vector = _direction_vector(output.facing)
    service_direction = output.facing
    buffers = [
        value
        for value in entities
        if value.metadata.get("template_role") == "output-buffer"
    ]
    if buffers and not has_downstream:
        buffer_ids = {value.id for value in buffers}
        collector_ids = {
            dependency
            for value in buffers
            for dependency in value.metadata.get("depends_on", ())
            if any(
                entity.id == dependency
                and entity.metadata.get("template_role")
                == "managed-output-inserter"
                for entity in entities
            )
        }
        entities = [
            value
            for value in entities
            if value.id not in buffer_ids | collector_ids
        ]
        buffers = []
    direct_source = has_downstream and not buffers
    if direct_source:
        ports.append(
            BlueprintPort(
                f"{block_id}:source:{product}",
                "item",
                "output",
                output.position,
                output.facing,
                900,
                product,
            )
        )
    if buffers:
        buffer = buffers[0]
    elif not direct_source:
        existing_belts = [
            value
            for value in entities
            if value.name == "transport-belt"
            and (
                value.metadata.get("material_item") == product
                or value.metadata.get("material_name") == product
            )
        ]
        if existing_belts:
            occupied = _occupied_tiles(entities)
            occupied.update(_fluid_port_service_tiles(ports))
            collector_count = max(
                max(1, int(minimum_output_buffers)),
                len(output_ports),
                math.ceil(
                    max(0.0, output_rate)
                    / logistics.inserter_capacity_per_minute
                ),
            )
            lanes: list[
                tuple[BlueprintPort, tuple[BlueprintEntity, ...]]
            ] = []
            for lane_port in output_ports:
                lane_vector = _direction_vector(lane_port.facing)
                terminal = _offset(
                    lane_port.position,
                    lane_vector,
                    -1,
                )
                lane = tuple(
                    sorted(
                        (
                            value
                            for value in existing_belts
                            if value.direction == lane_port.facing
                            and (
                                (
                                    value.position.x - terminal.x
                                )
                                * lane_vector[1]
                                - (
                                    value.position.y - terminal.y
                                )
                                * lane_vector[0]
                                == 0
                            )
                        ),
                        key=lambda value: (
                            -(
                                value.position.x * lane_vector[0]
                                + value.position.y * lane_vector[1]
                            ),
                            value.id,
                        ),
                    )
                )
                if not lane:
                    raise CompactLayoutError(
                        f"block {block_id} output {lane_port.id} has no "
                        "matching belt lane"
                    )
                lanes.append((lane_port, lane))
            candidates = [
                (lane_port, lane[index])
                for index in range(
                    max(len(lane) for _, lane in lanes)
                )
                for lane_port, lane in lanes
                if index < len(lane)
            ]
            collectors: list[
                tuple[
                    BlueprintEntity,
                    int,
                    Position,
                    Position,
                ]
            ] = []
            for lane_port, belt in candidates:
                for candidate_direction in (
                    (lane_port.facing - 4) % 16,
                    (lane_port.facing + 4) % 16,
                ):
                    candidate_vector = _direction_vector(
                        candidate_direction
                    )
                    candidate_inserter = _offset(
                        belt.position,
                        candidate_vector,
                        1,
                    )
                    candidate_chest = _offset(
                        belt.position,
                        candidate_vector,
                        2,
                    )
                    candidate_tiles = {
                        _tile(candidate_inserter),
                        _tile(candidate_chest),
                    }
                    service_tiles = {
                        _tile(
                            _offset(
                                candidate_chest,
                                candidate_vector,
                                distance,
                            )
                        )
                        for distance in range(1, 7)
                    }
                    if not (
                        candidate_tiles | service_tiles
                    ).isdisjoint(occupied):
                        continue
                    collectors.append(
                        (
                            belt,
                            candidate_direction,
                            candidate_inserter,
                            candidate_chest,
                        )
                    )
                    occupied.update(candidate_tiles | service_tiles)
                    break
                if len(collectors) >= collector_count:
                    break
            if len(collectors) < collector_count:
                raise CompactLayoutError(
                    f"block {block_id} needs {collector_count} output "
                    "collectors but its template has room for only "
                    f"{len(collectors)}"
                )
            generated_buffers: list[BlueprintEntity] = []
            for index, (
                belt,
                collector_direction,
                inserter_position,
                chest_position,
            ) in enumerate(collectors, 1):
                inserter = BlueprintEntity(
                    f"{block_id}:managed-output:{index:02d}:inserter",
                    logistics.inserter_name,
                    inserter_position,
                    (collector_direction + 8) % 16,
                    entity_type="inserter",
                    metadata={
                        "item": _entity_item(
                            catalog,
                            logistics.inserter_name,
                        ),
                        "block_id": block_id,
                        "template_role": "managed-output-inserter",
                        "depends_on": [belt.id],
                    },
                )
                buffer = BlueprintEntity(
                    f"{block_id}:managed-output:{index:02d}:chest",
                    logistics.chest_name,
                    chest_position,
                    entity_type="container",
                    metadata={
                        "item": _entity_item(
                            catalog,
                            logistics.chest_name,
                        ),
                        "block_id": block_id,
                        "template_role": "output-buffer",
                        "buffer_item": product,
                        "external_service_margin": len(output_ports) > 1,
                        "depends_on": [inserter.id],
                    },
                )
                entities.extend((inserter, buffer))
                generated_buffers.append(buffer)
            buffer = generated_buffers[0]
        else:
            raise CompactLayoutError(
                f"block {block_id} has no output belt for managed storage"
            )
    if has_downstream and not direct_source:
        egress_inserter_position = _offset(
            buffer.position,
            output_vector,
            1,
        )
        egress_belt_position = _offset(
            buffer.position,
            output_vector,
            2,
        )
        source_position = _offset(
            buffer.position,
            output_vector,
            3,
        )
        egress_inserter = BlueprintEntity(
            f"{block_id}:source:inserter",
            logistics.inserter_name,
            egress_inserter_position,
            service_direction,
            entity_type="inserter",
            metadata={
                "item": _entity_item(
                    catalog,
                    logistics.inserter_name,
                ),
                "filter_item": product,
                "block_id": block_id,
                "template_role": "source-egress-inserter",
                "depends_on": [buffer.id],
            },
        )
        egress_belt = BlueprintEntity(
            f"{block_id}:source:belt",
            "transport-belt",
            egress_belt_position,
            service_direction,
            entity_type="transport-belt",
            metadata={
                "item": "transport-belt",
                "material_item": product,
                "block_id": block_id,
                "template_role": "source-egress-belt",
                "depends_on": [egress_inserter.id],
            },
        )
        entities.extend((egress_inserter, egress_belt))
        ports.append(
            BlueprintPort(
                f"{block_id}:source:{product}",
                "item",
                "output",
                source_position,
                service_direction,
                900,
                product,
            )
        )
    for item in sorted(
        {
            value.material_name
            for value in ports
            if value.material_kind == "item"
            and value.direction == "input"
            and value.material_name
        }
    ):
        lane = [
            value
            for value in entities
            if value.metadata.get("material_item") == item
            and str(
                value.metadata.get("template_role", "")
            ).startswith("input-belt-")
        ]
        if not lane:
            raise CompactLayoutError(
                f"block {block_id} has no input lane for {item}"
            )
        direction = lane[0].direction
        vector = _direction_vector(direction)
        final = max(
            lane,
            key=lambda value: (
                value.position.x * vector[0]
                + value.position.y * vector[1],
                value.id,
            ),
        )
        ports.append(
            BlueprintPort(
                f"{block_id}:through:{item}",
                "item",
                "output",
                _offset(final.position, vector, 1),
                direction,
                900,
                item,
            )
        )
    result = BlueprintIR(
        label=ir.label,
        description=ir.description,
        entities=tuple(entities),
        tiles=ir.tiles,
        wires=ir.wires,
        ports=tuple(ports),
        capability_fingerprint=ir.capability_fingerprint,
    )
    result.validate(catalog).require()
    return result


def _bind_full_port_ids(ir: BlueprintIR) -> BlueprintIR:
    input_port_object_by_material = {
        port.material_name: port
        for port in ir.ports
        if port.material_kind == "item"
        and port.direction == "input"
        and port.material_name
    }
    input_port_by_material = {
        material: port.id
        for material, port in input_port_object_by_material.items()
    }
    output_port_by_material = {
        port.material_name: port.id
        for port in ir.ports
        if port.material_kind == "item"
        and port.direction == "output"
        and port.material_name
    }
    full_port_by_short_id = {
        port.id.rsplit(":", 1)[-1]: port.id
        for port in ir.ports
        if port.material_kind == "item"
    }
    input_attachment_by_material = {
        material: min(
            (
                entity
                for entity in ir.entities
                if str(
                    entity.metadata.get(
                        "material_item",
                        entity.metadata.get("material_name", ""),
                    )
                )
                == material
                and str(
                    entity.metadata.get("template_role", "")
                ).startswith("input-belt-")
            ),
            key=lambda value: (
                math.hypot(
                    value.position.x - port.position.x,
                    value.position.y - port.position.y,
                ),
                value.id,
            ),
        ).id
        for material, port in input_port_object_by_material.items()
    }
    annotated: list[BlueprintEntity] = []
    for entity in ir.entities:
        material = str(
            entity.metadata.get(
                "material_item",
                entity.metadata.get("material_name", ""),
            )
        )
        role = str(entity.metadata.get("template_role", ""))
        port_id = ""
        if role.startswith("input-belt-"):
            if (
                input_attachment_by_material.get(material)
                == entity.id
            ):
                port_id = input_port_by_material.get(material, "")
        elif role.startswith("input-inserter-"):
            port_id = full_port_by_short_id.get(
                str(entity.metadata.get("port_id", "")),
                "",
            )
        elif role in {
            "source-egress-belt",
            "managed-output-belt",
            "output-belt",
        }:
            port_id = output_port_by_material.get(material, "")
        elif role == "output-inserter":
            port_id = full_port_by_short_id.get(
                str(entity.metadata.get("port_id", "output")),
                next(iter(output_port_by_material.values()), ""),
            )
        if port_id:
            annotated.append(
                replace(
                    entity,
                    metadata={
                        **entity.metadata,
                        "port_id": port_id,
                    },
                )
            )
        else:
            annotated.append(entity)
    entities: list[BlueprintEntity] = []
    machines = [value for value in annotated if value.recipe]
    belts = [
        value
        for value in annotated
        if value.name in {"transport-belt", "underground-belt"}
    ]
    for entity in annotated:
        role = str(entity.metadata.get("template_role", ""))
        if not (
            role.startswith("input-inserter-")
            or role == "output-inserter"
        ):
            entities.append(entity)
            continue
        port_id = str(entity.metadata.get("port_id", ""))
        machine = min(
            machines,
            key=lambda value: (
                math.hypot(
                    value.position.x - entity.position.x,
                    value.position.y - entity.position.y,
                ),
                value.id,
            ),
            default=None,
        )
        vector = _direction_vector(entity.direction)
        if role.startswith("input-inserter-"):
            reach = 2 if entity.name == "long-handed-inserter" else 1
            belt_position = _offset(
                entity.position,
                (-vector[0], -vector[1]),
                reach,
            )
            belt_role = role.replace("input-inserter-", "input-belt-")
        else:
            belt_position = _offset(entity.position, vector, 1)
            belt_role = "output-belt"
        belt = min(
            (
                value
                for value in belts
                if _tile(value.position) == _tile(belt_position)
                and value.metadata.get("template_role") == belt_role
            ),
            key=lambda value: (
                math.hypot(
                    value.position.x - entity.position.x,
                    value.position.y - entity.position.y,
                ),
                value.id,
            ),
            default=None,
        )
        if belt is None:
            belt = min(
                (
                    value
                    for value in belts
                    if value.metadata.get("port_id") == port_id
                ),
                key=lambda value: (
                    math.hypot(
                        value.position.x - entity.position.x,
                        value.position.y - entity.position.y,
                    ),
                    value.id,
                ),
                default=None,
            )
        dependencies = tuple(
            dict.fromkeys(
                (
                    *tuple(entity.metadata.get("depends_on", ())),
                    *((belt.id,) if belt is not None else ()),
                    *((machine.id,) if machine is not None else ()),
                )
            )
        )
        entities.append(
            replace(
                entity,
                metadata={
                    **entity.metadata,
                    "depends_on": dependencies,
                },
            )
        )
    return replace(ir, entities=tuple(entities))


def _endpoint_egress_ir(
    endpoint: InputEndpoint,
    catalog: PrototypeCatalog,
    capability_fingerprint: str,
    logistics: _SolidLogistics,
) -> tuple[BlueprintIR, BlueprintPort, tuple[str, ...]]:
    direction = _endpoint_egress_direction(endpoint)
    vector = _direction_vector(direction)
    inserter_position = endpoint.egress_inserter_position or _offset(
        endpoint.position,
        vector,
        1,
    )
    belt_position = endpoint.egress_belt_position or _offset(
        endpoint.position,
        vector,
        2,
    )
    inserter = BlueprintEntity(
        f"endpoint:{endpoint.id}:inserter",
        logistics.inserter_name,
        inserter_position,
        (direction + 8) % 16,
        entity_type="inserter",
        metadata={
            "item": _entity_item(
                catalog,
                logistics.inserter_name,
            ),
            "filter_item": endpoint.item,
            "source_endpoint_id": endpoint.id,
            "template_role": "endpoint-egress-inserter",
        },
    )
    belt = BlueprintEntity(
        f"endpoint:{endpoint.id}:belt",
        "transport-belt",
        belt_position,
        direction,
        entity_type="transport-belt",
        metadata={
            "item": "transport-belt",
            "material_item": endpoint.item,
            "source_endpoint_id": endpoint.id,
            "template_role": "endpoint-egress-belt",
            "depends_on": [inserter.id],
        },
    )
    port = BlueprintPort(
        f"endpoint:{endpoint.id}:source",
        "item",
        "output",
        _offset(belt_position, vector, 1),
        direction,
        endpoint.available_rate,
        endpoint.item,
    )
    result = BlueprintIR(
        label=f"Endpoint {endpoint.id}",
        entities=(inserter, belt),
        ports=(port,),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return result, port, (inserter.id, belt.id)


def _endpoint_egress_direction(endpoint: InputEndpoint) -> int:
    if endpoint.egress_direction is not None:
        return int(endpoint.egress_direction)
    if endpoint.source_position is None:
        return int(endpoint.direction)
    delta_x = endpoint.position.x - endpoint.source_position.x
    delta_y = endpoint.position.y - endpoint.source_position.y
    if abs(delta_x) >= abs(delta_y) and abs(delta_x) > 1e-6:
        return int(Direction.EAST if delta_x > 0 else Direction.WEST)
    if abs(delta_y) > 1e-6:
        return int(Direction.SOUTH if delta_y > 0 else Direction.NORTH)
    return int(endpoint.direction)


def _select_solid_logistics(
    catalog: PrototypeCatalog,
    *,
    requires_long_handed: bool,
) -> _SolidLogistics:
    if not catalog.strict_entities:
        return _SolidLogistics(
            "transport-belt",
            "fast-inserter",
            "long-handed-inserter",
            "steel-chest",
            "medium-electric-pole",
            120.0,
            60.0,
        )

    def select(role: str, candidates: tuple[str, ...]) -> str:
        selected = next(
            (
                name
                for name in candidates
                if name in catalog.entities
                and catalog.entities[name].available
            ),
            "",
        )
        if not selected:
            raise CompactLayoutError(
                f"compact production has no currently placeable {role}; "
                f"checked {', '.join(candidates)}"
            )
        return selected

    belt_name = select("transport belt", ("transport-belt",))
    inserter_name = select(
        "solid-item inserter",
        ("fast-inserter", "bulk-inserter", "inserter"),
    )
    long_handed_name = next(
        (
            name
            for name in ("long-handed-inserter",)
            if name in catalog.entities
            and catalog.entities[name].available
        ),
        "",
    )
    if requires_long_handed and not long_handed_name:
        raise CompactLayoutError(
            "compact multi-input production requires a currently "
            "placeable long-handed inserter"
        )
    chest_name = select(
        "output chest",
        ("steel-chest", "iron-chest", "wooden-chest"),
    )
    pole_name = select(
        "compact electric pole",
        ("medium-electric-pole", "small-electric-pole"),
    )
    return _SolidLogistics(
        belt_name,
        inserter_name,
        long_handed_name or inserter_name,
        chest_name,
        pole_name,
        _inserter_capacity_per_minute(inserter_name),
        (
            _inserter_capacity_per_minute(long_handed_name)
            if long_handed_name
            else _inserter_capacity_per_minute(inserter_name)
        ),
    )


def _compact_anchor_offsets(
    district_size: int,
) -> tuple[tuple[int, int], ...]:
    base = (16, -district_size // 2)
    offsets = [
        base,
        (16, 16),
        (district_size + 16, -district_size // 2),
        (16, -(district_size + 16)),
        (-(district_size + 16), -district_size // 2),
    ]
    for radius in (48, 96, 144, 192):
        ring = [
            (delta_x, delta_y)
            for delta_x in range(-radius, radius + 1, 48)
            for delta_y in range(-radius, radius + 1, 48)
            if max(abs(delta_x), abs(delta_y)) == radius
        ]
        ring.sort(
            key=lambda value: (
                abs(value[0]) + abs(value[1]),
                value[1],
                value[0],
            )
        )
        offsets.extend(
            (base[0] + delta_x, base[1] + delta_y)
            for delta_x, delta_y in ring
        )
    return tuple(dict.fromkeys(offsets))


def _compact_failure_scope(
    message: str,
    endpoint_items: set[str],
) -> str:
    normalized = message.lower()
    if any(
        marker in normalized
        for marker in (
            "power anchor",
            "power coverage",
            "electric pole",
            "pole chain",
        )
    ):
        return "power"
    if any(
        marker in normalized
        for marker in (
            "live blocker",
            "site blocker",
            "construction bounds",
            "footprint",
        )
    ):
        return "site"
    if "endpoint" in normalized or any(
        f"bus-{_safe_id(item)}-" in normalized
        for item in endpoint_items
    ):
        return "endpoint"
    return "internal"


def _core_origin_within_bounds(
    origin: Position,
    district_size: int,
    raw_bounds: object,
) -> bool:
    if not isinstance(raw_bounds, dict):
        return True
    try:
        left = float(
            raw_bounds.get("left_top_x", raw_bounds.get("left"))
        )
        top = float(
            raw_bounds.get("left_top_y", raw_bounds.get("top"))
        )
        right = float(
            raw_bounds.get(
                "right_bottom_x",
                raw_bounds.get("right"),
            )
        )
        bottom = float(
            raw_bounds.get(
                "right_bottom_y",
                raw_bounds.get("bottom"),
            )
        )
    except (TypeError, ValueError):
        return True
    return (
        origin.x >= left
        and origin.y >= top
        and origin.x + district_size <= right
        and origin.y + district_size <= bottom
    )


def _inserter_capacity_per_minute(name: str) -> float:
    return {
        "inserter": 45.0,
        "long-handed-inserter": 60.0,
        "fast-inserter": 120.0,
        "bulk-inserter": 240.0,
    }.get(name, 45.0)


def _entity_item(catalog: PrototypeCatalog, name: str) -> str:
    entity = catalog.entities.get(name)
    return entity.item if entity is not None and entity.item else name


def _endpoint_coordinate_phase(
    endpoints: tuple[InputEndpoint, ...],
    allocations: tuple[InputAllocation, ...],
) -> Position:
    allocated = {
        value.endpoint_id
        for value in allocations
        if value.allocated_rate_per_minute > 0
    }
    phases = {
        (
            round(endpoint.position.x - math.floor(endpoint.position.x), 6),
            round(endpoint.position.y - math.floor(endpoint.position.y), 6),
        )
        for endpoint in endpoints
        if endpoint.id in allocated
    }
    if len(phases) > 1:
        raise CompactLayoutError(
            "registered input endpoints use incompatible tile phases"
        )
    phase = next(iter(phases), (0.0, 0.0))
    return Position(phase[0], phase[1])


def _route_endpoint_merge(
    route_id: str,
    source: BlueprintPort,
    primary_route: BlueprintIR,
    blocked: set[tuple[int, int]],
    allow_underground: bool,
    capability_fingerprint: str,
) -> tuple[BlueprintIR, str]:
    candidates: list[tuple[BlueprintEntity, tuple[int, int]]] = []
    for entity in primary_route.entities:
        vector = _direction_vector(entity.direction)
        for side in ((-vector[1], vector[0]), (vector[1], -vector[0])):
            candidates.append((entity, side))
    candidates.sort(
        key=lambda value: (
            value[0].position.y,
            value[0].position.x,
            value[1][1],
            value[1][0],
            value[0].id,
        )
    )
    errors: list[str] = []
    for main, side in candidates:
        target_position = Position(
            main.position.x + side[0],
            main.position.y + side[1],
        )
        if _tile(target_position) in blocked:
            continue
        try:
            return (
                emit_port_connection(
                route_id,
                source,
                BlueprintPort(
                    f"{route_id}:merge",
                    "item",
                    "input",
                    target_position,
                    _vector_direction(side),
                    900,
                    source.material_name,
                ),
                entity_name="transport-belt",
                entity_type="transport-belt",
                item_name="transport-belt",
                blocked_tiles=blocked,
                allow_underground=allow_underground,
                capability_fingerprint=capability_fingerprint,
                ),
                main.id,
            )
        except GeometryTemplateError as exc:
            errors.append(str(exc))
    raise CompactLayoutError(
        f"could not merge endpoint route {route_id}: "
        + "; ".join(errors[-3:])
    )


def _ensure_power_coverage(
    catalog: PrototypeCatalog,
    values: tuple[BlueprintIR, ...],
    blocked: set[tuple[int, int]],
    capability_fingerprint: str,
) -> BlueprintIR:
    poles = [
        entity
        for ir in values
        for entity in ir.entities
        if entity.entity_type == "electric-pole"
        or entity.name.endswith("electric-pole")
    ]
    if not poles:
        raise CompactLayoutError("compact factory has no power poles")
    pole_name = poles[0].name
    prototype = catalog.entities.get(pole_name)
    supply_distance = float(
        getattr(prototype, "supply_area_distance", 0) or 3.5
    )
    pole_phase = (
        poles[0].position.x - math.floor(poles[0].position.x),
        poles[0].position.y - math.floor(poles[0].position.y),
    )
    consumers = tuple(
        sorted(
            (
                entity
                for ir in values
                for entity in ir.entities
                if entity.entity_type == "inserter"
                or "inserter" in entity.name
                or bool(entity.recipe)
            ),
            key=lambda value: (
                value.position.y,
                value.position.x,
                value.id,
            ),
        )
    )
    pole_positions = [value.position for value in poles]
    uncovered = [
        value
        for value in consumers
        if not _covered_by_pole(
            value.position,
            pole_positions,
            supply_distance,
        )
    ]
    additions: list[BlueprintEntity] = []
    occupied = set(blocked)
    while uncovered:
        candidates = {
            (x, y)
            for consumer in uncovered
            for x in range(
                math.ceil(
                    consumer.position.x
                    - supply_distance
                    - pole_phase[0]
                ),
                math.floor(
                    consumer.position.x
                    + supply_distance
                    - pole_phase[0]
                )
                + 1,
            )
            for y in range(
                math.ceil(
                    consumer.position.y
                    - supply_distance
                    - pole_phase[1]
                ),
                math.floor(
                    consumer.position.y
                    + supply_distance
                    - pole_phase[1]
                )
                + 1,
            )
            if (x, y) not in occupied
        }
        if not candidates:
            first = uncovered[0]
            raise CompactLayoutError(
                f"no clear electric-pole tile covers {first.id}"
            )
        selected = min(
            candidates,
            key=lambda tile: (
                -sum(
                    abs(
                        value.position.x
                        - (tile[0] + pole_phase[0])
                    )
                    <= supply_distance
                    and abs(
                        value.position.y
                        - (tile[1] + pole_phase[1])
                    )
                    <= supply_distance
                    for value in uncovered
                ),
                min(
                    math.hypot(
                        tile[0] + pole_phase[0] - position.x,
                        tile[1] + pole_phase[1] - position.y,
                    )
                    for position in pole_positions
                ),
                tile[1],
                tile[0],
            ),
        )
        pole = BlueprintEntity(
            f"compact-coverage:pole:{len(additions) + 1:03d}",
            pole_name,
            Position(
                selected[0] + pole_phase[0],
                selected[1] + pole_phase[1],
            ),
            entity_type="electric-pole",
            metadata={
                "item": pole_name,
                "template_role": "power-coverage",
            },
        )
        additions.append(pole)
        pole_positions.append(pole.position)
        occupied.update(_occupied_tiles((pole,)))
        uncovered = [
            value
            for value in uncovered
            if not _covered_by_pole(
                value.position,
                (pole.position,),
                supply_distance,
            )
        ]
    result = BlueprintIR(
        label="Compact power coverage",
        entities=tuple(additions),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return result


def _covered_by_pole(
    position: Position,
    poles: Iterable[Position],
    supply_distance: float,
) -> bool:
    return any(
        abs(position.x - pole.x) <= supply_distance
        and abs(position.y - pole.y) <= supply_distance
        for pole in poles
    )


def _connect_power(
    goal: GoalSpec,
    catalog: PrototypeCatalog,
    values: tuple[BlueprintIR, ...],
    existing_power: tuple[tuple[Position, str], ...],
    blocked: set[tuple[int, int]],
    capability_fingerprint: str,
) -> tuple[BlueprintIR, tuple[dict[str, Any], ...]]:
    poles = [
        value
        for ir in values
        for value in ir.entities
        if value.entity_type == "electric-pole"
        or value.name.endswith("electric-pole")
    ]
    if not poles:
        raise CompactLayoutError("compact factory has no power poles")
    pole_name = poles[0].name
    prototype = catalog.entities.get(pole_name)
    wire_distance = max(
        4.0,
        float(
            getattr(prototype, "max_wire_distance", 0)
            or 9
        )
        - 0.5,
    )
    source_position, source_name = min(
        existing_power,
        key=lambda value: (
            min(
                math.hypot(
                    value[0].x - pole.position.x,
                    value[0].y - pole.position.y,
                )
                for pole in poles
            ),
            value[0].y,
            value[0].x,
        ),
    )
    entities: list[BlueprintEntity] = []
    route_contracts: list[dict[str, Any]] = []
    connected: list[tuple[Position, str]] = [
        (source_position, source_name)
    ]
    remaining = list(sorted(poles, key=lambda value: value.id))
    occupied = set(blocked)
    while remaining:
        target, parent = min(
            (
                (target, parent)
                for target in remaining
                for parent in connected
            ),
            key=lambda value: (
                math.hypot(
                    value[0].position.x - value[1][0].x,
                    value[0].position.y - value[1][0].y,
                ),
                value[0].position.y,
                value[0].position.x,
                value[0].id,
                value[1][0].y,
                value[1][0].x,
            ),
        )
        parent_position, parent_name = parent
        distance = math.hypot(
            parent_position.x - target.position.x,
            parent_position.y - target.position.y,
        )
        route_ids: list[str] = []
        if distance > wire_distance:
            margin = math.ceil(wire_distance * 3)
            source_tile = _tile(parent_position)
            target_tile = _tile(target.position)
            bounds = (
                min(source_tile[0], target_tile[0]) - margin,
                min(source_tile[1], target_tile[1]) - margin,
                max(source_tile[0], target_tile[0]) + margin,
                max(source_tile[1], target_tile[1]) + margin,
            )
            path = _bounded_wire_path(
                parent_position,
                target.position,
                occupied - {source_tile, target_tile},
                wire_distance,
                bounds,
            )
            if not path:
                raise CompactLayoutError(
                    f"no collision-free power chain reaches {target.id}"
                )
            target_phase = (
                target.position.x - math.floor(target.position.x),
                target.position.y - math.floor(target.position.y),
            )
            for raw_position in path[1:-1]:
                position = Position(
                    raw_position.x + target_phase[0],
                    raw_position.y + target_phase[1],
                )
                pole = BlueprintEntity(
                    f"compact-power:pole:{len(entities) + 1:03d}",
                    pole_name,
                    position,
                    entity_type="electric-pole",
                    metadata={
                        "item": pole_name,
                        "template_role": "power-chain",
                        "power_parent_position": (
                            parent_position.to_dict()
                        ),
                        "power_parent_entity": parent_name,
                    },
                )
                entities.append(pole)
                route_ids.append(pole.id)
                occupied.update(_occupied_tiles((pole,)))
                connected.append((position, pole_name))
                parent_position = position
                parent_name = pole_name
        connected.append((target.position, target.name))
        remaining.remove(target)
        route_contracts.append(
            {
                "id": f"compact-power-chain:{target.id}",
                "kind": "power",
                "entity_ids": route_ids,
                "tile_count": len(route_ids),
                "target_entity_id": target.id,
            }
        )
    result = BlueprintIR(
        label="Compact power chain",
        entities=tuple(entities),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return (
        result,
        tuple(route_contracts),
    )


def _production_block(
    value: _PlacedBlock,
    action_id_by_entity: dict[str, str],
) -> ProductionBlock:
    bounds = value.ir.bounds
    if bounds is None:
        raise CompactLayoutError(
            f"placed block {value.prepared.id} has no bounds"
        )
    inputs = [
        port
        for port in value.ir.ports
        if port.direction == "input"
        and port.material_kind == "item"
        and port.material_name in value.prepared.input_order
    ]
    input_by_item = {port.material_name: port for port in inputs}
    return ProductionBlock(
        value.prepared.id,
        value.prepared.node.recipe.name,
        value.prepared.node.machine.name,
        value.prepared.node.machine_count,
        value.prepared.depth,
        Position(
            (bounds.left + bounds.right) / 2,
            (bounds.top + bounds.bottom) / 2,
        ),
        dict(value.prepared.input_rates),
        {value.prepared.product: value.prepared.output_rate},
        tuple(
            {
                "id": input_by_item[item].id,
                "item": item,
                "rate_per_minute": value.prepared.input_rates[item],
                "kind": f"template-input-{index}",
            }
            for index, item in enumerate(
                value.prepared.input_order,
                1,
            )
        ),
        tuple(
            action_id_by_entity[entity.id]
            for entity in value.ir.entities
        ),
        {
            "left_top_x": bounds.left,
            "left_top_y": bounds.top,
            "right_bottom_x": bounds.right,
            "right_bottom_y": bounds.bottom,
        },
    )


def _recipe_depths(
    nodes: list[ProductionNode],
) -> dict[str, int]:
    source_by_item = {
        product.name: node
        for node in nodes
        for product in node.recipe.products
    }
    result: dict[str, int] = {}

    def depth(node: ProductionNode, visiting: frozenset[str]) -> int:
        if node.recipe.name in result:
            return result[node.recipe.name]
        if node.recipe.name in visiting:
            raise CompactLayoutError(
                f"cyclic compact recipe graph at {node.recipe.name}"
            )
        upstream = [
            source_by_item[value.name]
            for value in node.recipe.ingredients
            if value.name in source_by_item
        ]
        value = (
            0
            if not upstream
            else 1
            + max(
                depth(
                    source,
                    visiting | {node.recipe.name},
                )
                for source in upstream
            )
        )
        result[node.recipe.name] = value
        return value

    for node in nodes:
        depth(node, frozenset())
    return result


def _pack_block(value: _PreparedBlock) -> PackBlock:
    occupied = _packing_tiles(value.local_ir)
    if not occupied:
        raise CompactLayoutError(
            f"block {value.id} has no packing footprint"
        )
    left = min(tile[0] for tile in occupied)
    top = min(tile[1] for tile in occupied)
    right = max(tile[0] for tile in occupied)
    bottom = max(tile[1] for tile in occupied)
    return PackBlock(
        value.id,
        value.depth,
        right - left + 1,
        bottom - top + 1,
        rotations=(0, 1, 2, 3),
        material_count=len(value.local_ir.entities),
        pole_count=sum(
            entity.entity_type == "electric-pole"
            for entity in value.local_ir.entities
        ),
        occupied_tiles=tuple(
            sorted((x - left, y - top) for x, y in occupied)
        ),
        ports=tuple(
            PackPort(
                port.id,
                _tile(port.position)[0] - left,
                _tile(port.position)[1] - top,
                int(port.facing),
                port.material_kind,
                port.material_name,
                port.direction,
            )
            for port in sorted(value.local_ir.ports, key=lambda item: item.id)
            if port.material_kind in {"item", "fluid"}
        ),
    )


def _packing_tiles(ir: BlueprintIR) -> set[tuple[int, int]]:
    occupied = _occupied_tiles(ir.entities)
    external_output_margin = any(
        entity.metadata.get("template_role") == "output-buffer"
        and entity.metadata.get("external_service_margin") is True
        for entity in ir.entities
    )
    if not external_output_margin:
        occupied.update(_output_service_tiles(ir))
    occupied.update(_fluid_port_service_tiles(ir.ports))
    material_port_tiles = {
        _tile(port.position)
        for port in ir.ports
        if port.material_kind in {"item", "fluid"}
    }
    for entity in ir.entities:
        if entity.name != "transport-belt":
            continue
        vector = _direction_vector(entity.direction)
        forward = (
            _tile(entity.position)[0] + vector[0],
            _tile(entity.position)[1] + vector[1],
        )
        if (
            external_output_margin
            and
            entity.metadata.get("template_role") == "output-belt"
            and forward not in material_port_tiles
        ):
            continue
        occupied.add(forward)
    for port in ir.ports:
        if port.material_kind not in {"item", "fluid"}:
            continue
        occupied.add(_tile(port.position))
    if not occupied:
        return set()
    return occupied


def _fluid_port_service_tiles(
    ports: Iterable[BlueprintPort],
) -> set[tuple[int, int]]:
    result: set[tuple[int, int]] = set()
    for port in ports:
        if port.material_kind != "fluid":
            continue
        vector = _direction_vector(port.facing)
        for distance in range(0, 3):
            result.add(
                _tile(
                    _offset(
                        port.position,
                        vector,
                        distance,
                    )
                )
            )
    return result


def _output_service_tiles(
    ir: BlueprintIR,
    *,
    corridor_length: int = 6,
) -> set[tuple[int, int]]:
    entity_by_id = {entity.id: entity for entity in ir.entities}
    result: set[tuple[int, int]] = set()
    for chest in ir.entities:
        if chest.metadata.get("template_role") != "output-buffer":
            continue
        dependencies = tuple(chest.metadata.get("depends_on", ()))
        inserter = next(
            (
                entity_by_id.get(dependency)
                for dependency in dependencies
                if entity_by_id.get(dependency) is not None
                and entity_by_id[dependency].entity_type == "inserter"
            ),
            None,
        )
        if inserter is None:
            continue
        vector = _direction_vector((inserter.direction + 8) % 16)
        for distance in range(1, max(1, int(corridor_length)) + 1):
            result.add(
                _tile(
                    _offset(
                        chest.position,
                        vector,
                        distance,
                    )
                )
            )
    return result


def _record_belt_exits(
    result: dict[tuple[int, int], set[str]],
    entities: Iterable[BlueprintEntity],
    *,
    default_material: str = "",
) -> None:
    for entity in entities:
        if entity.name != "transport-belt":
            continue
        vector = _direction_vector(entity.direction)
        tile = _tile(entity.position)
        material = str(
            entity.metadata.get(
                "material_item",
                entity.metadata.get(
                    "material_name",
                    default_material,
                ),
            )
            or default_material
        )
        result[
            (tile[0] + vector[0], tile[1] + vector[1])
        ].add(material)


def _input_port(ir: BlueprintIR, item: str) -> BlueprintPort:
    candidates = [
        value
        for value in ir.ports
        if value.material_kind == "item"
        and value.direction == "input"
        and value.material_name == item
    ]
    if not candidates:
        raise CompactLayoutError(
            f"{ir.label} has no input port for {item}"
        )
    return min(candidates, key=lambda value: value.id)


def _through_port(ir: BlueprintIR, item: str) -> BlueprintPort:
    candidates = [
        value
        for value in ir.ports
        if value.material_kind == "item"
        and value.direction == "output"
        and value.material_name == item
        and ":through:" in value.id
    ]
    if not candidates:
        raise CompactLayoutError(
            f"{ir.label} has no through port for {item}"
        )
    return min(candidates, key=lambda value: value.id)


def _source_port(ir: BlueprintIR, item: str) -> BlueprintPort:
    candidates = [
        value
        for value in ir.ports
        if value.material_kind == "item"
        and value.direction == "output"
        and value.material_name == item
        and ":source:" in value.id
    ]
    if not candidates:
        raise CompactLayoutError(
            f"{ir.label} has no source port for {item}"
        )
    return min(candidates, key=lambda value: value.id)


def _input_lane_ids(
    ir: BlueprintIR,
    item: str,
    input_port: BlueprintPort,
) -> tuple[str, ...]:
    through = _through_port(ir, item)
    belt_by_tile = {
        _tile(value.position): value
        for value in ir.entities
        if value.name in {"transport-belt", "underground-belt"}
        and (
            value.metadata.get("material_item") == item
            or value.metadata.get("material_name") == item
        )
    }
    inward = _direction_vector((input_port.facing + 8) % 16)
    tile = (
        _tile(input_port.position)[0] + inward[0],
        _tile(input_port.position)[1] + inward[1],
    )
    target = _tile(through.position)
    result: list[str] = []
    visited: set[tuple[int, int]] = set()
    while tile != target:
        if tile in visited:
            raise CompactLayoutError(
                f"{ir.label} input lane for {item} contains a cycle"
            )
        visited.add(tile)
        entity = belt_by_tile.get(tile)
        if entity is None:
            raise CompactLayoutError(
                f"{ir.label} input lane for {item} is missing {tile}"
            )
        result.append(entity.id)
        vector = _direction_vector(entity.direction)
        if (
            entity.name == "underground-belt"
            and entity.belt_to_ground_type == "input"
        ):
            exit_entity = next(
                (
                    belt_by_tile.get(
                        (
                            tile[0] + vector[0] * distance,
                            tile[1] + vector[1] * distance,
                        )
                    )
                    for distance in range(2, 13)
                    if (
                        belt_by_tile.get(
                            (
                                tile[0] + vector[0] * distance,
                                tile[1] + vector[1] * distance,
                            )
                        )
                        is not None
                        and belt_by_tile[
                            (
                                tile[0] + vector[0] * distance,
                                tile[1] + vector[1] * distance,
                            )
                        ].name
                        == "underground-belt"
                        and belt_by_tile[
                            (
                                tile[0] + vector[0] * distance,
                                tile[1] + vector[1] * distance,
                            )
                        ].belt_to_ground_type
                        == "output"
                        and belt_by_tile[
                            (
                                tile[0] + vector[0] * distance,
                                tile[1] + vector[1] * distance,
                            )
                        ].direction
                        == entity.direction
                    )
                ),
                None,
            )
            if exit_entity is None:
                raise CompactLayoutError(
                    f"{ir.label} input lane for {item} has an "
                    "unpaired underground belt"
                )
            tile = _tile(exit_entity.position)
        else:
            tile = (
                tile[0] + vector[0],
                tile[1] + vector[1],
            )
    if not result:
        raise CompactLayoutError(
            f"{ir.label} input lane for {item} is empty"
        )
    return tuple(result)


def _source_prefix_ids(
    ir: BlueprintIR,
    item: str,
    source_port: BlueprintPort,
) -> tuple[str, ...]:
    outward = _direction_vector(source_port.facing)
    expected = (
        _tile(source_port.position)[0] - outward[0],
        _tile(source_port.position)[1] - outward[1],
    )
    candidates = [
        value
        for value in ir.entities
        if _tile(value.position) == expected
        and value.name in {"transport-belt", "underground-belt"}
        and (
            value.metadata.get("material_item") == item
            or value.metadata.get("material_name") == item
        )
    ]
    if not candidates:
        raise CompactLayoutError(
            f"{ir.label} source port for {item} has no egress belt"
        )
    belt = min(candidates, key=lambda value: value.id)
    inserters = [
        value
        for value in ir.entities
        if value.metadata.get("template_role")
        == "source-egress-inserter"
        and value.metadata.get("filter_item") == item
    ]
    if not inserters:
        return (belt.id,)
    return (
        min(inserters, key=lambda value: value.id).id,
        belt.id,
    )


def _transform_instance(
    instance: GeometryTemplateInstance,
    rotation: int,
    translation: Position,
) -> GeometryTemplateInstance:
    position = _rotate_position(instance.position, rotation)
    corners = (
        Position(instance.bounds["left"], instance.bounds["top"]),
        Position(instance.bounds["right"], instance.bounds["top"]),
        Position(instance.bounds["right"], instance.bounds["bottom"]),
        Position(instance.bounds["left"], instance.bounds["bottom"]),
    )
    rotated = [_rotate_position(value, rotation) for value in corners]
    return GeometryTemplateInstance(
        instance.id,
        instance.template_id,
        instance.template_version,
        instance.template_fingerprint,
        instance.block_id,
        Position(
            position.x + translation.x,
            position.y + translation.y,
        ),
        (instance.rotation + rotation) % 4,
        instance.port_bindings,
        {
            "left": min(value.x for value in rotated) + translation.x,
            "top": min(value.y for value in rotated) + translation.y,
            "right": max(value.x for value in rotated) + translation.x,
            "bottom": max(value.y for value in rotated) + translation.y,
        },
    )


def _route_contract(
    route_id: str,
    route: BlueprintIR,
) -> dict[str, Any]:
    return {
        "id": route_id,
        "kind": "item",
        "entity_ids": [value.id for value in route.entities],
        "tile_count": len(route.entities),
    }


def _union_bounds(values: Iterable[Any]) -> dict[str, float]:
    bounds = [value for value in values if value is not None]
    if not bounds:
        return {}
    return {
        "left": min(value.left for value in bounds),
        "top": min(value.top for value in bounds),
        "right": max(value.right for value in bounds),
        "bottom": max(value.bottom for value in bounds),
    }


def _direction_vector(direction: int) -> tuple[int, int]:
    try:
        return {
            int(Direction.NORTH): (0, -1),
            int(Direction.EAST): (1, 0),
            int(Direction.SOUTH): (0, 1),
            int(Direction.WEST): (-1, 0),
        }[int(direction) % 16]
    except KeyError as exc:
        raise CompactLayoutError(
            f"direction {direction} is not cardinal"
        ) from exc


def _vector_direction(vector: tuple[int, int]) -> int:
    try:
        return {
            (0, -1): int(Direction.NORTH),
            (1, 0): int(Direction.EAST),
            (0, 1): int(Direction.SOUTH),
            (-1, 0): int(Direction.WEST),
        }[vector]
    except KeyError as exc:
        raise CompactLayoutError(
            f"vector {vector} is not cardinal"
        ) from exc


def _offset(
    position: Position,
    vector: tuple[int, int],
    distance: int,
) -> Position:
    return Position(
        position.x + vector[0] * distance,
        position.y + vector[1] * distance,
    )


def _rotate_position(position: Position, turns: int) -> Position:
    normalized = int(turns) % 4
    if normalized == 0:
        return position
    if normalized == 1:
        return Position(-position.y, position.x)
    if normalized == 2:
        return Position(-position.x, -position.y)
    return Position(position.y, -position.x)


def _tile(position: Position) -> tuple[int, int]:
    return math.floor(position.x), math.floor(position.y)


def _reserved_endpoint_egress_tiles(
    endpoint: InputEndpoint,
) -> set[tuple[int, int]]:
    positions = {
        _tile(position)
        for position in (
            endpoint.egress_inserter_position,
            endpoint.egress_belt_position,
        )
        if position is not None
    }
    if endpoint.egress_direction is None:
        return positions
    vector = _direction_vector(endpoint.egress_direction)
    positions.update(
        _tile(_offset(endpoint.position, vector, distance))
        for distance in range(1, 7)
    )
    return positions


def _safe_id(value: str) -> str:
    return "".join(
        character if character.isalnum() or character == "-" else "-"
        for character in value
    ).strip("-")
