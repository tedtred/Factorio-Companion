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
from factorio_companion.contracts.models.world import (
    FluidEndpoint,
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
)
from factorio_companion.contracts.models.factory import (
    GeometryTemplateInstance,
)
from factorio_companion.contracts.models.planning import (
    FluidAllocation,
    InputAllocation,
    MaterialFlow,
    PlanRevision,
    ProductionBlock,
    VerificationSpec,
    VerificationTarget,
)
from .geometry_emitters import (
    occupied_tiles as _occupied_tiles,
    underground_belts_available as _underground_belts_available,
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
from .geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
    fluid_connection_points,
)
from .geometry.routing import (
    bounded_wire_path as _bounded_wire_path,
    site_blocker_tiles as _site_blocker_tiles,
)
from .planning.catalog import MachineSpec, PrototypeCatalog, RecipeIngredient
from .planning.packages import (
    validate_action_dependencies as _validate_action_dependencies,
)
from .planning.types import ProductionNode
from .planning.validation import (
    material_flow_verification_timing as _material_flow_verification_timing,
    validate_dedicated_belt_connections as _validate_dedicated_belt_connections,
    validate_material_flows as _validate_material_flows,
)


COMPACT_SOLID_PLANNER_VERSION = "blueprint-modular-v1"
COMPACT_MIXED_PLANNER_VERSION = "blueprint-mixed-v1"


@dataclass(frozen=True)
class _PreparedBlock:
    id: str
    node: ProductionNode
    depth: int
    product: str
    input_order: tuple[str, ...]
    fluid_input_order: tuple[str, ...]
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
    material_kind: str = "item"
    source_fluid_endpoint_id: str = ""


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
        fluid_endpoints: tuple[FluidEndpoint, ...] = (),
        fluid_allocations: tuple[FluidAllocation, ...] = (),
        compiler_version: str = COMPACT_SOLID_PLANNER_VERSION,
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
                len(
                    tuple(
                        ingredient
                        for ingredient in node.recipe.ingredients
                        if ingredient.type == "item"
                    )
                )
                >= 2
                for node in nodes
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
                if (
                    ingredient.type == "item"
                    and ingredient.name in products
                ):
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
                _material_input_port(
                    target.local_ir,
                    ingredient.type,
                    ingredient.name,
                ).id,
                ingredient.type,
                ingredient.name,
            )
            for target in prepared
            for ingredient in target.node.recipe.ingredients
            for source in (
                source_by_item.get(ingredient.name)
                if ingredient.type == "item"
                else None,
            )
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
        site_context = snapshot.site_context or {}
        site_blocked = _site_blocker_tiles(
            goal.constraints.get("site_blockers")
            or site_context.get("blockers")
            or ()
        )
        site_blocked.update(
            _site_blocker_tiles(site_context.get("power_poles") or ())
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
                        site_context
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
        endpoint_items = {
            *(value.item for value in endpoints),
            *(value.fluid for value in fluid_endpoints),
        }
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
                        fluid_endpoints,
                        fluid_allocations,
                        compiler_version,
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
        fluid_ingredients = tuple(
            value
            for value in node.recipe.ingredients
            if value.type == "fluid"
        )
        if len(ingredients) + len(fluid_ingredients) != len(
            node.recipe.ingredients
        ):
            raise CompactLayoutError(
                f"{node.recipe.name} has an unsupported material kind"
            )
        if len(ingredients) > 3:
            raise CompactLayoutError(
                f"{node.recipe.name} needs {len(ingredients)} item "
                "ingredients; compact templates support zero to three"
            )
        if len(fluid_ingredients) > 2:
            raise CompactLayoutError(
                f"{node.recipe.name} needs {len(fluid_ingredients)} fluid "
                "ingredients; compact templates support zero to two"
            )
        if not ingredients and not fluid_ingredients:
            raise CompactLayoutError(
                f"{node.recipe.name} has no production ingredients"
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
            for value in (*ingredients, *fluid_ingredients)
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
        ordered_fluids = tuple(
            sorted(
                fluid_ingredients,
                key=lambda value: (
                    -input_rates[value.name],
                    value.name,
                ),
            )
        )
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
        if ordered:
            template_id = {
                1: "solid-one-input-v1",
                2: "solid-two-input-v1",
                3: "solid-three-input-v1",
            }[len(ordered)]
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
        else:
            instances, grid, routes = _emit_fluid_only_machine_grid(
                self.registry,
                node,
                block_id,
                product,
                catalog,
                logistics,
                capability_fingerprint,
            )
        if ordered_fluids:
            grid = _reserve_fluid_input_ports(
                grid,
                node.machine,
                block_id,
                ordered_fluids,
            )
            grid, fluid_routes = _emit_internal_fluid_manifolds(
                grid,
                block_id,
                ordered_fluids,
                input_rates,
                catalog,
                capability_fingerprint,
            )
            routes = (*routes, *fluid_routes)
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
        routes = (
            *routes,
            *_source_collector_route_contracts(decorated),
        )
        decorated = _bind_full_port_ids(decorated)
        return _PreparedBlock(
            block_id,
            node,
            depth,
            product,
            tuple(value.name for value in ordered),
            tuple(value.name for value in ordered_fluids),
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
        fluid_endpoints: tuple[FluidEndpoint, ...],
        fluid_allocations: tuple[FluidAllocation, ...],
        compiler_version: str,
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
        tunnel_occupancy: set[tuple[int, int, int]] = set()
        underground_endpoint_occupancy: set[
            tuple[int, int, int]
        ] = set()
        _register_underground_occupancy(
            base_entities,
            tunnel_occupancy,
            underground_endpoint_occupancy,
        )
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
            tile
            for value in placed
            for port in value.ir.ports
            if port.material_kind in {"item", "fluid"}
            for tile in _material_port_route_tiles(port)
        }
        reserved_material_ports.update(
            tile
            for port in endpoint_port.values()
            for tile in _material_port_route_tiles(port)
        )
        routes: list[BlueprintIR] = []
        flow_contracts: list[_FlowContract] = []
        for item in sorted(
            consumers_by_item,
            key=lambda name: (
                source_block_by_item.get(name) is None,
                min(
                    value.prepared.depth
                    for value, _ in consumers_by_item[name]
                ),
                name,
            ),
        ):
            source_block = source_block_by_item.get(item)
            consumers = sorted(
                consumers_by_item[item],
                key=lambda value: (
                    -value[1] if source_block is not None else 0,
                    value[0].prepared.depth,
                    value[0].prepared.id,
                ),
            )
            incompatible_exits = {
                tile
                for tile, materials in belt_exit_materials.items()
                if any(material and material != item for material in materials)
            }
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
                - (
                    _material_port_route_tiles(source_port)
                    | _material_port_route_tiles(target_input)
                ),
                allow_underground=_underground_belts_available(
                    catalog
                ),
                tunnel_occupancy=tunnel_occupancy,
                endpoint_occupancy=underground_endpoint_occupancy,
                capability_fingerprint=capability_fingerprint,
            )
            routes.append(route)
            _register_underground_occupancy(
                route.entities,
                tunnel_occupancy,
                underground_endpoint_occupancy,
            )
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
                        - _material_port_route_tiles(
                            endpoint_port[secondary.id]
                        ),
                        allow_underground=(
                            _underground_belts_available(catalog)
                        ),
                        tunnel_occupancy=tunnel_occupancy,
                        endpoint_occupancy=(
                            underground_endpoint_occupancy
                        ),
                        capability_fingerprint=(
                            capability_fingerprint
                        ),
                    )
                    routes.append(branch)
                    _register_underground_occupancy(
                        branch.entities,
                        tunnel_occupancy,
                        underground_endpoint_occupancy,
                    )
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
                    - (
                        _material_port_route_tiles(through)
                        | _material_port_route_tiles(target_input)
                    ),
                    allow_underground=_underground_belts_available(
                        catalog
                    ),
                    tunnel_occupancy=tunnel_occupancy,
                    endpoint_occupancy=(
                        underground_endpoint_occupancy
                    ),
                    capability_fingerprint=capability_fingerprint,
                )
                routes.append(route)
                _register_underground_occupancy(
                    route.entities,
                    tunnel_occupancy,
                    underground_endpoint_occupancy,
                )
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

        fluid_consumers: dict[
            str,
            list[tuple[_PlacedBlock, float]],
        ] = defaultdict(list)
        for block in placed:
            for fluid in block.prepared.fluid_input_order:
                fluid_consumers[fluid].append(
                    (block, block.prepared.input_rates[fluid])
                )
        fluid_requests: list[FluidRouteRequest] = []
        fluid_request_rates: dict[str, float] = {}
        fluid_request_endpoint: dict[str, str] = {}
        fluid_request_target: dict[str, tuple[_PlacedBlock, BlueprintPort]] = {}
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
                raise CompactLayoutError(
                    f"no allocated fluid endpoint supplies {fluid}"
                )
            source_index = 0
            for target_block, target_rate in sorted(
                fluid_consumers[fluid],
                key=lambda value: (
                    value[0].prepared.depth,
                    value[0].prepared.id,
                ),
            ):
                remaining_target = target_rate
                target_port = _material_input_port(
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
                    endpoint = fluid_endpoint_by_id[endpoint_id]
                    source_port = fluid_port_by_endpoint[endpoint_id]
                    routed_rate = min(
                        remaining_target,
                        remaining_by_endpoint[endpoint_id],
                    )
                    route_id = (
                        f"fluid-{_safe_id(fluid)}-"
                        f"{_safe_id(endpoint_id)}-to-"
                        f"{_safe_id(target_block.prepared.id)}-"
                        f"{len(fluid_requests) + 1:03d}"
                    )
                    fluid_requests.append(
                        FluidRouteRequest(
                            route_id,
                            fluid,
                            source_port.position,
                            target_port.position,
                            block_id=target_block.prepared.id,
                            source_clearance=_fluid_port_clearance(
                                source_port.position,
                                source_port.facing,
                            ),
                            target_clearance=_fluid_port_clearance(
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

        if fluid_requests:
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
                    "registered fluid endpoints and machine ports use "
                    "incompatible tile phases"
                )
            route_phase_values = next(iter(route_phases))
            route_phase = Position(
                route_phase_values[0],
                route_phase_values[1],
            )
            endpoint_obstacles = {
                tile
                for endpoint in fluid_endpoint_by_id.values()
                for tile in _prototype_footprint_tiles(
                    catalog,
                    endpoint.entity_name,
                    endpoint.position,
                )
            }
            fluid_terminals = {
                _tile(request.source)
                for request in fluid_requests
            } | {
                _tile(request.target)
                for request in fluid_requests
            } | {
                _tile(position)
                for request in fluid_requests
                for position in (
                    *request.source_clearance,
                    *request.target_clearance,
                )
            }
            belt_tiles = {
                _tile(entity.position)
                for value in (
                    *tuple(block.ir for block in placed),
                    *routes,
                )
                for entity in value.entities
                if entity.name in {
                    "transport-belt",
                    "underground-belt",
                }
            }
            fluid_actions, fluid_action_ids = compile_fluid_pipe_routes(
                fluid_requests,
                blocked_tiles=(
                    occupied | site_blocked | endpoint_obstacles
                )
                - fluid_terminals,
                underground_crossing_tiles=belt_tiles,
                action_id_prefix="mixed-pipe",
                idempotency_prefix=f"{goal.id}:mixed-fluid",
                fluid_priority=tuple(sorted(fluid_consumers)),
                compact_straight_runs=True,
            )
            fluid_route_ir, fluid_entity_ids = _pipe_actions_to_ir(
                f"{goal.id} external fluid routes",
                fluid_actions,
                fluid_action_ids,
                catalog,
                capability_fingerprint,
                role="external-fluid-routing",
                position_phase=route_phase,
            )
            fixed_entity_tiles = _occupied_tiles(
                entity
                for value in (
                    *tuple(block.ir for block in placed),
                    *endpoint_irs,
                    *routes,
                )
                for entity in value.entities
            )
            fluid_geometry_collisions = sorted(
                _occupied_tiles(fluid_route_ir.entities)
                & fixed_entity_tiles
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
                    if collision in _occupied_tiles((entity,))
                ]
                route_ids = [
                    entity.id
                    for entity in fluid_route_ir.entities
                    if collision in _occupied_tiles((entity,))
                ]
                raise CompactLayoutError(
                    "external fluid geometry intersects the completed "
                    f"item/core IR at {collision}: "
                    f"{fixed_ids[:2]} vs {route_ids[:2]}"
                )
            routes.append(fluid_route_ir)
            occupied.update(
                _occupied_tiles(fluid_route_ir.entities)
            )
            for request in fluid_requests:
                target_block, target_port = fluid_request_target[
                    request.id
                ]
                internal_ids = tuple(
                    entity.id
                    for entity in target_block.ir.entities
                    if entity.metadata.get("role")
                    == "internal-fluid-manifold"
                    and entity.metadata.get("material_name")
                    == request.fluid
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
                    _FlowContract(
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
                        "source_fluid_endpoint_id": (
                            fluid_request_endpoint[request.id]
                        ),
                        "target_block_id": target_block.prepared.id,
                        "target_port_id": target_port.id,
                        "entity_ids": list(entity_ids),
                        "tile_count": len(entity_ids),
                    }
                )

        coverage_ir = _ensure_power_coverage(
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
        occupied.update(_occupied_tiles(coverage_ir.entities))
        power_ir, power_routes, power_parents = _connect_power(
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
        all_values = (
            *tuple(value.ir for value in placed),
            *endpoint_irs,
            *fluid_endpoint_irs,
            *routes,
            coverage_ir,
            power_ir,
        )
        final_entities = tuple(
            _bind_power_parent(entity, power_parents.get(entity.id))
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
                value.material_kind,
                value.source_fluid_endpoint_id,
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
        fluid_flow_contracts = [
            {
                "id": flow.id,
                "fluid": flow.item,
                "source_fluid_endpoint_id": (
                    flow.source_fluid_endpoint_id
                ),
                "target_block_id": flow.target_block_id,
                "target_port_id": flow.ingredient_port_id,
                "action_ids": list(flow.action_ids),
            }
            for flow in plan.material_flows
            if flow.material_kind == "fluid"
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
        _validate_material_flows(
            plan.actions,
            (
                flow
                for flow in plan.material_flows
                if flow.material_kind == "item"
            ),
        )
        _validate_fluid_material_flows(
            plan.actions,
            (
                flow
                for flow in plan.material_flows
                if flow.material_kind == "fluid"
            ),
        )
        _validate_dedicated_belt_connections(plan.actions)
        return plan


def _reserve_fluid_input_ports(
    ir: BlueprintIR,
    machine: MachineSpec,
    block_id: str,
    ingredients: tuple[RecipeIngredient, ...],
) -> BlueprintIR:
    input_boxes = tuple(
        sorted(
            (
                fluidbox
                for fluidbox in machine.fluidboxes
                if fluidbox.production_type in {
                    "input",
                    "input-output",
                }
            ),
            key=lambda value: value.index,
        )
    )
    available_by_index = {value.index: value for value in input_boxes}
    assigned_indices: set[int] = set()
    fluidbox_bindings: list[tuple[int, str]] = []
    for ingredient in ingredients:
        fluidbox_index = int(ingredient.fluidbox_index)
        if not fluidbox_index:
            fluidbox_index = next(
                (
                    value.index
                    for value in input_boxes
                    if value.index not in assigned_indices
                ),
                0,
            )
        fluidbox = available_by_index.get(fluidbox_index)
        if fluidbox is None:
            raise CompactLayoutError(
                f"{machine.name} has no input fluidbox {fluidbox_index} "
                f"for {ingredient.name} in block {block_id}"
            )
        if fluidbox_index in assigned_indices:
            raise CompactLayoutError(
                f"block {block_id} assigns fluidbox {fluidbox_index} "
                "to more than one fluid"
            )
        if fluidbox.filter and fluidbox.filter != ingredient.name:
            raise CompactLayoutError(
                f"{machine.name} fluidbox {fluidbox_index} accepts "
                f"{fluidbox.filter}, not {ingredient.name}"
            )
        assigned_indices.add(fluidbox_index)
        fluidbox_bindings.append((fluidbox_index, ingredient.name))
    if not fluidbox_bindings:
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
            for fluidbox_index, _fluid_name in fluidbox_bindings:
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
        fluid_by_index = dict(fluidbox_bindings)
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
                    fluid_by_index[fluidbox_index],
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


def _validate_fluid_material_flows(
    actions: Iterable[Any],
    flows: Iterable[MaterialFlow],
) -> None:
    action_by_id = {action.id: action for action in actions}
    flow_values = tuple(flows)
    fluid_by_action: dict[str, str] = {}
    for flow in flow_values:
        pipe_ids: list[str] = []
        for action_id in flow.action_ids:
            action = action_by_id.get(action_id)
            if action is None:
                raise ValueError(
                    f"fluid flow {flow.id} references missing action "
                    f"{action_id}"
                )
            if action.payload.get("entity") not in {
                "pipe",
                "pipe-to-ground",
            }:
                continue
            existing = fluid_by_action.get(action_id)
            if existing is not None and existing != flow.item:
                raise ValueError(
                    f"fluid action {action_id} mixes {existing} and "
                    f"{flow.item}"
                )
            fluid_by_action[action_id] = flow.item
            pipe_ids.append(action_id)
        if not pipe_ids:
            raise ValueError(
                f"fluid flow {flow.id} has no pipe actions"
            )
        _require_connected_pipe_action_graph(
            flow.id,
            tuple(dict.fromkeys(pipe_ids)),
            action_by_id,
        )

    fluid_by_tile: dict[tuple[int, int], str] = {}
    action_by_tile: dict[tuple[int, int], Any] = {}
    for action_id, fluid in sorted(fluid_by_action.items()):
        action = action_by_id[action_id]
        tile = _tile(Position.from_dict(action.payload.get("position")))
        existing = fluid_by_tile.get(tile)
        if existing is not None and existing != fluid:
            raise ValueError(
                f"pipe tile {tile[0]},{tile[1]} mixes {existing} and "
                f"{fluid}"
            )
        fluid_by_tile[tile] = fluid
        action_by_tile[tile] = action
    for tile, fluid in fluid_by_tile.items():
        for vector in ((1, 0), (0, 1)):
            neighbor = (tile[0] + vector[0], tile[1] + vector[1])
            other = fluid_by_tile.get(neighbor)
            if (
                other is not None
                and other != fluid
                and _pipe_surface_connects(
                    action_by_tile[tile],
                    tile,
                    neighbor,
                )
                and _pipe_surface_connects(
                    action_by_tile[neighbor],
                    neighbor,
                    tile,
                )
            ):
                raise ValueError(
                    f"{fluid} pipe {tile[0]},{tile[1]} touches "
                    f"incompatible {other} pipe {neighbor[0]},"
                    f"{neighbor[1]}"
                )


def _pipe_surface_connects(
    action: Any,
    own_tile: tuple[int, int],
    other_tile: tuple[int, int],
) -> bool:
    if action.payload.get("entity") != "pipe-to-ground":
        return True
    vector = _direction_vector(
        int(action.payload.get("direction", Direction.NORTH))
    )
    return (
        own_tile[0] + vector[0],
        own_tile[1] + vector[1],
    ) == other_tile


def _require_connected_pipe_action_graph(
    flow_id: str,
    action_ids: tuple[str, ...],
    action_by_id: dict[str, Any],
) -> None:
    tile_by_id = {
        action_id: _tile(
            Position.from_dict(
                action_by_id[action_id].payload.get("position")
            )
        )
        for action_id in action_ids
    }
    neighbors: dict[str, set[str]] = {
        action_id: set() for action_id in action_ids
    }
    for index, left_id in enumerate(action_ids):
        left = action_by_id[left_id]
        left_tile = tile_by_id[left_id]
        for right_id in action_ids[index + 1 :]:
            right = action_by_id[right_id]
            right_tile = tile_by_id[right_id]
            delta_x = right_tile[0] - left_tile[0]
            delta_y = right_tile[1] - left_tile[1]
            distance = abs(delta_x) + abs(delta_y)
            connected = False
            if distance == 1:
                connected = all(
                    action.payload.get("entity") != "pipe-to-ground"
                    or (
                        _direction_vector(
                            int(
                                action.payload.get(
                                    "direction",
                                    Direction.NORTH,
                                )
                            )
                        )
                        == (
                            other_tile[0] - own_tile[0],
                            other_tile[1] - own_tile[1],
                        )
                    )
                    for action, own_tile, other_tile in (
                        (left, left_tile, right_tile),
                        (right, right_tile, left_tile),
                    )
                )
            elif (
                2 <= distance <= 10
                and (delta_x == 0 or delta_y == 0)
                and left.payload.get("entity") == "pipe-to-ground"
                and right.payload.get("entity") == "pipe-to-ground"
            ):
                connected = (
                    int(left.payload.get("direction", -1))
                    == _vector_direction(
                        (-_sign(delta_x), -_sign(delta_y))
                    )
                    and int(right.payload.get("direction", -1))
                    == _vector_direction(
                        (_sign(delta_x), _sign(delta_y))
                    )
                )
            if connected:
                neighbors[left_id].add(right_id)
                neighbors[right_id].add(left_id)
    visited: set[str] = set()
    pending = [action_ids[0]]
    while pending:
        action_id = pending.pop()
        if action_id in visited:
            continue
        visited.add(action_id)
        pending.extend(sorted(neighbors[action_id] - visited))
    if len(visited) != len(action_ids):
        missing = sorted(set(action_ids) - visited)
        raise ValueError(
            f"fluid flow {flow_id} has disconnected pipe actions: "
            + ", ".join(missing[:4])
        )


def _sign(value: int) -> int:
    return (value > 0) - (value < 0)


def _emit_fluid_only_machine_grid(
    registry: GeometryTemplateRegistry,
    node: ProductionNode,
    block_id: str,
    product: str,
    catalog: PrototypeCatalog,
    logistics: _SolidLogistics,
    capability_fingerprint: str,
) -> tuple[
    tuple[GeometryTemplateInstance, ...],
    BlueprintIR,
    tuple[dict[str, object], ...],
]:
    fluid_ingredients = tuple(
        ingredient
        for ingredient in node.recipe.ingredients
        if ingredient.type == "fluid"
    )
    template_id = {
        1: "fluid-1-input-v1",
        2: "fluid-2-input-v1",
    }.get(len(fluid_ingredients))
    if template_id is None:
        raise CompactLayoutError(
            f"{node.recipe.name} needs {len(fluid_ingredients)} fluid "
            "inputs; fluid-only cells support one or two"
        )
    port_bindings = {
        f"fluid-input-{index}": ingredient.name
        for index, ingredient in enumerate(fluid_ingredients, 1)
    }
    instances: list[GeometryTemplateInstance] = []
    entities: list[BlueprintEntity] = []
    power_ports: list[BlueprintPort] = []
    machine_positions: list[Position] = []
    for index in range(node.machine_count):
        instance, cell = registry.instantiate(
            template_id,
            f"{block_id}:cell:{index:03d}",
            Position(0, index * 7),
            catalog,
            block_id=block_id,
            recipe=node.recipe.name,
            machine_name=node.machine.name,
            port_bindings=port_bindings,
            capability_fingerprint=capability_fingerprint,
        )
        instances.append(instance)
        entities.extend(
            entity
            for entity in cell.entities
            if not str(
                entity.metadata.get("template_role", "")
            ).startswith("fluid-")
        )
        power_ports.extend(
            port
            for port in cell.ports
            if port.material_kind == "power"
        )
        machine_positions.extend(
            entity.position
            for entity in cell.entities
            if entity.metadata.get("template_role") == "machine"
        )
    if len(machine_positions) != node.machine_count:
        raise CompactLayoutError(
            f"fluid template {template_id} did not emit every machine"
        )

    first_y = round(min(position.y for position in machine_positions))
    last_y = round(max(position.y for position in machine_positions))
    belt_x = round(machine_positions[0].x) + 3
    for index, position in enumerate(
        sorted(machine_positions, key=lambda value: (value.y, value.x)),
        1,
    ):
        entities.append(
            BlueprintEntity(
                f"{block_id}:fluid-only-output:{index:03d}:inserter",
                logistics.inserter_name,
                Position(round(position.x) + 2, round(position.y)),
                int(Direction.EAST),
                entity_type="inserter",
                metadata={
                    "item": _entity_item(catalog, logistics.inserter_name),
                    "block_id": block_id,
                    "template_role": "output-inserter",
                    "material_item": product,
                },
            )
        )
    for y in range(first_y, last_y + 1):
        entities.append(
            BlueprintEntity(
                f"{block_id}:fluid-only-output:belt:{y - first_y:03d}",
                logistics.belt_name,
                Position(belt_x, y),
                int(Direction.SOUTH),
                entity_type="transport-belt",
                metadata={
                    "item": _entity_item(catalog, logistics.belt_name),
                    "block_id": block_id,
                    "template_role": "output-belt",
                    "material_item": product,
                },
            )
        )
    output_position = Position(belt_x, last_y + 1)
    result = BlueprintIR(
        label=block_id,
        description=(
            f"Template-backed fluid-only production block for "
            f"{node.recipe.name}."
        ),
        entities=tuple(sorted(entities, key=lambda value: value.id)),
        ports=tuple(
            sorted(
                (
                    *power_ports,
                    BlueprintPort(
                        f"{block_id}:output",
                        "item",
                        "output",
                        output_position,
                        int(Direction.SOUTH),
                        900,
                        product,
                    ),
                ),
                key=lambda value: value.id,
            )
        ),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return tuple(instances), result, ()


def _emit_internal_fluid_manifolds(
    ir: BlueprintIR,
    block_id: str,
    ingredients: tuple[RecipeIngredient, ...],
    input_rates: dict[str, float],
    catalog: PrototypeCatalog,
    capability_fingerprint: str,
) -> tuple[BlueprintIR, tuple[dict[str, object], ...]]:
    ports_by_fluid = {
        ingredient.name: tuple(
            sorted(
                (
                    port
                    for port in ir.ports
                    if port.material_kind == "fluid"
                    and port.direction == "input"
                    and port.material_name == ingredient.name
                ),
                key=lambda value: value.id,
            )
        )
        for ingredient in ingredients
    }
    for fluid, ports in ports_by_fluid.items():
        if not ports:
            raise CompactLayoutError(
                f"block {block_id} exposes no machine fluidbox for {fluid}"
            )
    bounds = ir.bounds
    if bounds is None:
        raise CompactLayoutError(
            f"block {block_id} has no geometry for fluid manifolds"
        )
    occupied = _occupied_tiles(ir.entities)
    belt_tiles = {
        _tile(entity.position)
        for entity in ir.entities
        if entity.name in {"transport-belt", "underground-belt"}
    }
    ordered_fluids = tuple(
        ingredient.name for ingredient in ingredients
    )
    side_candidates = (
        int(Direction.WEST),
        int(Direction.NORTH),
        int(Direction.EAST),
        int(Direction.SOUTH),
    )
    errors: list[str] = []
    for side in side_candidates:
        header_positions = _fluid_header_positions(
            bounds,
            len(ordered_fluids),
            side,
        )
        requests: list[FluidRouteRequest] = []
        external_ports: list[BlueprintPort] = []
        for fluid_index, (fluid, header) in enumerate(
            zip(ordered_fluids, header_positions),
            1,
        ):
            outward = _direction_vector(side)
            external_position = _offset(header, outward, 1)
            external_ports.append(
                BlueprintPort(
                    f"{block_id}:fluid-input:{_safe_id(fluid)}",
                    "fluid",
                    "input",
                    external_position,
                    side,
                    12000,
                    fluid,
                )
            )
            for machine_index, target in enumerate(
                ports_by_fluid[fluid],
                1,
            ):
                requests.append(
                    FluidRouteRequest(
                        (
                            f"{block_id}:manifold:{_safe_id(fluid)}:"
                            f"{machine_index:03d}"
                        ),
                        fluid,
                        header,
                        target.position,
                        block_id=block_id,
                        target_clearance=(
                            _fluid_port_clearance(
                                target.position,
                                target.facing,
                            )[0],
                        ),
                    )
                )
        terminals = {
            _tile(request.source)
            for request in requests
        } | {
            _tile(request.target)
            for request in requests
        } | {
            _tile(position)
            for request in requests
            for position in request.target_clearance
        }
        external_port_tiles = {
            _tile(port.position) for port in external_ports
        }
        try:
            actions, action_ids_by_route = compile_fluid_pipe_routes(
                requests,
                blocked_tiles=(occupied | external_port_tiles) - terminals,
                underground_crossing_tiles=belt_tiles,
                action_id_prefix=f"{_safe_id(block_id)}-manifold",
                idempotency_prefix=f"{block_id}:manifold",
                fluid_priority=ordered_fluids,
                compact_straight_runs=True,
            )
            route_ir, entity_ids_by_route = _pipe_actions_to_ir(
                f"{block_id} internal fluid manifolds",
                actions,
                action_ids_by_route,
                catalog,
                capability_fingerprint,
                role="internal-fluid-manifold",
            )
            result = BlueprintIR(
                label=ir.label,
                description=ir.description,
                entities=tuple((*ir.entities, *route_ir.entities)),
                tiles=ir.tiles,
                wires=ir.wires,
                ports=tuple(
                    (
                        *(
                            port
                            for port in ir.ports
                            if port.material_kind != "fluid"
                        ),
                        *external_ports,
                    )
                ),
                capability_fingerprint=capability_fingerprint,
            )
            result.validate(catalog).require()
            result_occupied = _occupied_tiles(result.entities)
            blocked_item_ports = [
                port.id
                for port in result.ports
                if port.material_kind == "item"
                and port.direction in {"input", "output"}
                and _tile(
                    _offset(
                        port.position,
                        _direction_vector(port.facing),
                        1,
                    )
                )
                in result_occupied
            ]
            if blocked_item_ports:
                raise CompactLayoutError(
                    "fluid manifold blocks item port egress: "
                    + ", ".join(blocked_item_ports)
                )
            route_contracts = tuple(
                {
                    "id": request.id,
                    "kind": "fluid",
                    "material_name": request.fluid,
                    "block_id": block_id,
                    "rate_per_minute": float(
                        input_rates[request.fluid]
                        / max(1, len(ports_by_fluid[request.fluid]))
                    ),
                    "entity_ids": list(
                        entity_ids_by_route.get(request.id, ())
                    ),
                    "tile_count": len(
                        entity_ids_by_route.get(request.id, ())
                    ),
                }
                for request in requests
            )
            return result, route_contracts
        except (ValueError, CompactLayoutError) as exc:
            errors.append(f"{side}: {exc}")
    raise CompactLayoutError(
        f"block {block_id} has no isolated internal fluid manifold: "
        + "; ".join(errors)
    )


def _fluid_header_positions(
    bounds: Any,
    count: int,
    side: int,
) -> tuple[Position, ...]:
    if side in {int(Direction.WEST), int(Direction.EAST)}:
        x = (
            math.floor(bounds.left) - 2
            if side == int(Direction.WEST)
            else math.ceil(bounds.right) + 1
        )
        start = math.floor(bounds.top) + 1
        return tuple(
            Position(x, start + index * 3)
            for index in range(count)
        )
    y = (
        math.floor(bounds.top) - 2
        if side == int(Direction.NORTH)
        else math.ceil(bounds.bottom) + 1
    )
    start = math.floor(bounds.left) + 1
    return tuple(
        Position(start + index * 3, y)
        for index in range(count)
    )


def _fluid_port_clearance(
    port: Position,
    direction: int,
) -> tuple[Position, ...]:
    vector = _direction_vector(direction)
    return (
        _offset(port, vector, 1),
        _offset(port, vector, 2),
    )


def _pipe_actions_to_ir(
    label: str,
    actions: Iterable[Any],
    action_ids_by_route: dict[str, tuple[str, ...]],
    catalog: PrototypeCatalog,
    capability_fingerprint: str,
    *,
    role: str,
    position_phase: Position = Position(0, 0),
) -> tuple[BlueprintIR, dict[str, tuple[str, ...]]]:
    action_values = tuple(actions)
    entity_id_by_action = {
        action.id: f"{_safe_id(label)}:pipe:{index:04d}"
        for index, action in enumerate(action_values, 1)
    }
    entities: list[BlueprintEntity] = []
    for route_index, action in enumerate(action_values, 1):
        name = str(action.payload.get("entity", "pipe"))
        prototype = catalog.entities.get(name)
        width = max(1, int(getattr(prototype, "width", 1)))
        height = max(1, int(getattr(prototype, "height", 1)))
        action_position = Position.from_dict(
            action.payload.get("position")
        )
        action_tile = _tile(action_position)
        entity_position = Position(
            action_tile[0] + position_phase.x,
            action_tile[1] + position_phase.y,
        )
        entities.append(
            BlueprintEntity(
                entity_id_by_action[action.id],
                name,
                entity_position,
                int(action.payload.get("direction", Direction.NORTH)),
                entity_type=str(
                    getattr(prototype, "type", "pipe") or "pipe"
                ),
                width=width,
                height=height,
                metadata={
                    "item": str(action.payload.get("item", name)),
                    "block_id": str(action.payload.get("block_id", "")),
                    "flow_id": str(action.payload.get("flow_id", "")),
                    "material_name": str(action.payload.get("fluid", "")),
                    "material_kind": "fluid",
                    "role": role,
                    "route_index": route_index,
                    "depends_on": [
                        entity_id_by_action[dependency]
                        for dependency in action.depends_on
                        if dependency in entity_id_by_action
                    ],
                },
            )
        )
    ids_by_route = {
        route_id: tuple(
            entity_id_by_action[action_id]
            for action_id in action_ids
            if action_id in entity_id_by_action
        )
        for route_id, action_ids in action_ids_by_route.items()
    }
    result = BlueprintIR(
        label=label,
        entities=tuple(entities),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return result, ids_by_route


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
        if len(buffers) > 1:
            collector_entities, source_port = _emit_buffer_source_network(
                ir,
                catalog,
                block_id,
                product,
                output,
                tuple(buffers),
                logistics,
            )
            entities.extend(collector_entities)
            ports.append(source_port)
        else:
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
                (service_direction + 8) % 16,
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


def _emit_buffer_source_network(
    ir: BlueprintIR,
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    output_port: BlueprintPort,
    buffers: tuple[BlueprintEntity, ...],
    logistics: _SolidLogistics,
) -> tuple[tuple[BlueprintEntity, ...], BlueprintPort]:
    try:
        return _emit_row_buffer_source_network(
            ir,
            catalog,
            block_id,
            product,
            output_port,
            buffers,
            logistics,
        )
    except CompactLayoutError as row_error:
        try:
            return _emit_routed_buffer_source_network(
                ir,
                catalog,
                block_id,
                product,
                output_port,
                buffers,
                logistics,
            )
        except CompactLayoutError as route_error:
            raise CompactLayoutError(
                f"block {block_id} cannot collect all output buffers: "
                f"{row_error}; {route_error}"
            ) from route_error


def _emit_row_buffer_source_network(
    ir: BlueprintIR,
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    output_port: BlueprintPort,
    buffers: tuple[BlueprintEntity, ...],
    logistics: _SolidLogistics,
) -> tuple[tuple[BlueprintEntity, ...], BlueprintPort]:
    """Collect every cell-local output chest onto one typed source port."""

    output_inserters = tuple(
        entity
        for entity in ir.entities
        if entity.metadata.get("template_role") == "output-inserter"
    )
    if not output_inserters:
        raise CompactLayoutError(
            f"block {block_id} has output buffers but no output inserters"
        )

    buffer_outward: dict[str, tuple[int, int]] = {}
    for buffer in buffers:
        inserter = min(
            output_inserters,
            key=lambda value: (
                math.hypot(
                    value.position.x - buffer.position.x,
                    value.position.y - buffer.position.y,
                ),
                value.id,
            ),
        )
        delta = (
            int(round(buffer.position.x - inserter.position.x)),
            int(round(buffer.position.y - inserter.position.y)),
        )
        if delta not in {(0, -1), (1, 0), (0, 1), (-1, 0)}:
            raise CompactLayoutError(
                f"block {block_id} output buffer {buffer.id} is not "
                "adjacent to its machine-output inserter"
            )
        buffer_outward[buffer.id] = delta

    grouped: dict[
        tuple[int, float],
        list[BlueprintEntity],
    ] = defaultdict(list)
    for buffer in buffers:
        outward = buffer_outward[buffer.id]
        cross = (
            buffer.position.x * -outward[1]
            + buffer.position.y * outward[0]
        )
        grouped[(_vector_direction(outward), round(cross, 6))].append(
            buffer
        )

    primary_buffer = min(
        buffers,
        key=lambda value: (
            math.hypot(
                value.position.x - output_port.position.x,
                value.position.y - output_port.position.y,
            ),
            value.id,
        ),
    )
    primary_outward = buffer_outward[primary_buffer.id]
    primary_cross = (
        primary_buffer.position.x * -primary_outward[1]
        + primary_buffer.position.y * primary_outward[0]
    )
    primary_key = (
        _vector_direction(primary_outward),
        round(primary_cross, 6),
    )

    occupied = _occupied_tiles(ir.entities)
    occupied.update(_incompatible_belt_exit_tiles(ir.entities, product))
    row_networks: list[
        tuple[
            tuple[int, float],
            tuple[BlueprintEntity, ...],
            tuple[BlueprintEntity, ...],
            BlueprintPort,
        ]
    ] = []
    terminal_extension = max(1, len(grouped))
    for row_index, (key, row_buffers) in enumerate(
        sorted(grouped.items()),
        1,
    ):
        outward = _direction_vector(key[0])
        ordered_buffers = tuple(
            sorted(
                row_buffers,
                key=lambda value: (
                    value.position.x * outward[0]
                    + value.position.y * outward[1],
                    value.id,
                ),
            )
        )
        projections = tuple(
            value.position.x * outward[0]
            + value.position.y * outward[1]
            for value in ordered_buffers
        )
        span = int(round(max(projections) - min(projections)))
        if abs(span - (max(projections) - min(projections))) > 1e-6:
            raise CompactLayoutError(
                f"block {block_id} output buffers do not share a tile grid"
            )
        preferred_side = (outward[1], -outward[0])
        selected: tuple[
            tuple[BlueprintEntity, ...],
            tuple[BlueprintEntity, ...],
            BlueprintPort,
        ] | None = None
        for side in (
            preferred_side,
            (-preferred_side[0], -preferred_side[1]),
        ):
            route_id = f"{block_id}:source:row:{row_index:02d}"
            first_lane_position = _offset(
                ordered_buffers[0].position,
                side,
                2,
            )
            lane_positions = tuple(
                _offset(first_lane_position, outward, index)
                for index in range(span + terminal_extension + 1)
            )
            source_position = _offset(
                lane_positions[-1],
                outward,
                1,
            )
            inserter_positions = tuple(
                _offset(buffer.position, side, 1)
                for buffer in ordered_buffers
            )
            candidate_tiles = {
                _tile(position)
                for position in (*inserter_positions, *lane_positions)
            }
            if (
                candidate_tiles & occupied
                or _tile(source_position) in occupied
                or _tile(source_position) in candidate_tiles
            ):
                continue

            is_primary = key == primary_key
            egresses: list[BlueprintEntity] = []
            egress_by_lane_tile: dict[tuple[int, int], str] = {}
            for buffer_index, (buffer, position) in enumerate(
                zip(ordered_buffers, inserter_positions),
                1,
            ):
                egress = BlueprintEntity(
                    (
                        f"{block_id}:source:row:{row_index:02d}:"
                        f"inserter:{buffer_index:03d}"
                    ),
                    logistics.inserter_name,
                    position,
                    _vector_direction((-side[0], -side[1])),
                    entity_type="inserter",
                    metadata={
                        "item": _entity_item(
                            catalog,
                            logistics.inserter_name,
                        ),
                        "filter_item": product,
                        "block_id": block_id,
                        "template_role": "source-egress-inserter",
                        "source_network_primary": is_primary,
                        "depends_on": [buffer.id],
                    },
                )
                egresses.append(egress)
                egress_by_lane_tile[_tile(_offset(buffer.position, side, 2))] = (
                    egress.id
                )

            belts: list[BlueprintEntity] = []
            for route_index, position in enumerate(lane_positions):
                dependencies: list[str] = []
                if route_index:
                    dependencies.append(belts[-1].id)
                egress_id = egress_by_lane_tile.get(_tile(position))
                if egress_id:
                    dependencies.append(egress_id)
                belts.append(
                    BlueprintEntity(
                        (
                            f"{block_id}:source:row:{row_index:02d}:"
                            f"belt:{route_index:04d}"
                        ),
                        "transport-belt",
                        position,
                        key[0],
                        entity_type="transport-belt",
                        metadata={
                            "item": "transport-belt",
                            "material_item": product,
                            "block_id": block_id,
                            "flow_id": route_id,
                            "template_role": "source-egress-belt",
                            "source_network_route": True,
                            "source_network_primary": is_primary,
                            "source_route_index": route_index,
                            "depends_on": dependencies,
                        },
                    )
                )
            port = BlueprintPort(
                (
                    f"{block_id}:source:{product}"
                    if is_primary
                    else f"{route_id}:merge-source"
                ),
                "item",
                "output",
                source_position,
                key[0],
                900,
                product,
            )
            selected = (tuple(egresses), tuple(belts), port)
            break
        if selected is None:
            raise CompactLayoutError(
                f"block {block_id} output row {row_index} has no clear "
                "collector corridor"
            )
        egresses, belts, port = selected
        row_networks.append((key, egresses, belts, port))
        occupied.update(_occupied_tiles((*egresses, *belts)))

    primary = next(
        value for value in row_networks if value[0] == primary_key
    )
    primary_belts = primary[2]
    primary_port = primary[3]
    generated: list[BlueprintEntity] = [
        entity
        for _key, egresses, belts, _port in row_networks
        for entity in (*egresses, *belts)
    ]
    tunnel_occupancy: set[tuple[int, int, int]] = set()
    endpoint_occupancy: set[tuple[int, int, int]] = set()
    _register_underground_occupancy(
        ir.entities,
        tunnel_occupancy,
        endpoint_occupancy,
    )
    reserved_ports = {
        _tile(port.position) for _key, _egresses, _belts, port in row_networks
    }
    primary_route = BlueprintIR(
        label=f"{block_id} primary output collector",
        entities=primary_belts,
        capability_fingerprint=ir.capability_fingerprint,
    )
    secondary_rows = tuple(
        value for value in row_networks if value[0] != primary_key
    )
    for merge_index, (_key, _egresses, belts, source) in enumerate(
        secondary_rows,
        1,
    ):
        route_id = f"{block_id}:source:row-merge:{merge_index:02d}"
        branch, _merge_entity_id = _route_endpoint_merge(
            route_id,
            source,
            primary_route,
            (occupied | reserved_ports) - {_tile(source.position)},
            _underground_belts_available(catalog),
            tunnel_occupancy,
            endpoint_occupancy,
            ir.capability_fingerprint,
            False,
        )
        annotated: list[BlueprintEntity] = []
        previous_id = belts[-1].id
        for entity in sorted(
            branch.entities,
            key=lambda value: (
                int(value.metadata.get("route_index", 0)),
                value.id,
            ),
        ):
            annotated_entity = replace(
                entity,
                metadata={
                    **entity.metadata,
                    "material_item": product,
                    "block_id": block_id,
                    "source_network_route": True,
                    "source_network_primary": False,
                    "depends_on": [previous_id],
                },
            )
            annotated.append(annotated_entity)
            previous_id = annotated_entity.id
        branch_entities = tuple(annotated)
        generated.extend(branch_entities)
        _register_underground_occupancy(
            branch_entities,
            tunnel_occupancy,
            endpoint_occupancy,
        )
        occupied.update(_occupied_tiles(branch_entities))
        reserved_ports.discard(_tile(source.position))

    combined = BlueprintIR(
        label=f"{block_id} output collector",
        entities=(*ir.entities, *generated),
        capability_fingerprint=ir.capability_fingerprint,
    )
    combined.validate(catalog).require()
    return tuple(generated), primary_port


def _emit_routed_buffer_source_network(
    ir: BlueprintIR,
    catalog: PrototypeCatalog,
    block_id: str,
    product: str,
    output_port: BlueprintPort,
    buffers: tuple[BlueprintEntity, ...],
    logistics: _SolidLogistics,
) -> tuple[tuple[BlueprintEntity, ...], BlueprintPort]:
    output_inserters = tuple(
        entity
        for entity in ir.entities
        if entity.metadata.get("template_role") == "output-inserter"
    )
    if not output_inserters:
        raise CompactLayoutError(
            f"block {block_id} has output buffers but no output inserters"
        )
    outward_by_buffer: dict[str, tuple[int, int]] = {}
    for buffer in buffers:
        inserter = min(
            output_inserters,
            key=lambda value: (
                math.hypot(
                    value.position.x - buffer.position.x,
                    value.position.y - buffer.position.y,
                ),
                value.id,
            ),
        )
        outward = (
            int(round(buffer.position.x - inserter.position.x)),
            int(round(buffer.position.y - inserter.position.y)),
        )
        if outward not in {(0, -1), (1, 0), (0, 1), (-1, 0)}:
            raise CompactLayoutError(
                f"block {block_id} output buffer {buffer.id} has no "
                "cardinal machine-output inserter"
            )
        outward_by_buffer[buffer.id] = outward

    primary_buffer = min(
        buffers,
        key=lambda value: (
            math.hypot(
                value.position.x - output_port.position.x,
                value.position.y - output_port.position.y,
            ),
            value.id,
        ),
    )
    occupied = _occupied_tiles(ir.entities)
    occupied.update(_incompatible_belt_exit_tiles(ir.entities, product))
    primary_outward = outward_by_buffer[primary_buffer.id]
    output_outward = _direction_vector(output_port.facing)
    primary_directions = tuple(
        dict.fromkeys(
            (
                output_outward,
                primary_outward,
                (primary_outward[1], -primary_outward[0]),
                (-primary_outward[1], primary_outward[0]),
                (-primary_outward[0], -primary_outward[1]),
            )
        )
    )
    trunk_length = max(2, math.ceil((len(buffers) - 1) / 2) + 1)
    primary_geometry: tuple[
        BlueprintEntity,
        tuple[BlueprintEntity, ...],
        BlueprintPort,
    ] | None = None
    for outward in primary_directions:
        inserter_position = _offset(primary_buffer.position, outward, 1)
        belt_positions = tuple(
            _offset(primary_buffer.position, outward, distance)
            for distance in range(2, 2 + trunk_length)
        )
        source_position = _offset(
            primary_buffer.position,
            outward,
            2 + trunk_length,
        )
        candidate_tiles = {
            _tile(position)
            for position in (inserter_position, *belt_positions)
        }
        if (
            candidate_tiles & occupied
            or _tile(source_position) in occupied
            or _tile(source_position) in candidate_tiles
        ):
            continue
        direction = _vector_direction(outward)
        egress = BlueprintEntity(
            f"{block_id}:source:inserter",
            logistics.inserter_name,
            inserter_position,
            (direction + 8) % 16,
            entity_type="inserter",
            metadata={
                "item": _entity_item(catalog, logistics.inserter_name),
                "filter_item": product,
                "block_id": block_id,
                "template_role": "source-egress-inserter",
                "source_network_primary": True,
                "depends_on": [primary_buffer.id],
            },
        )
        trunk: list[BlueprintEntity] = []
        for route_index, position in enumerate(belt_positions):
            trunk.append(
                BlueprintEntity(
                    (
                        f"{block_id}:source:belt"
                        if route_index == 0
                        else f"{block_id}:source:trunk:{route_index:03d}"
                    ),
                    "transport-belt",
                    position,
                    direction,
                    entity_type="transport-belt",
                    metadata={
                        "item": "transport-belt",
                        "material_item": product,
                        "block_id": block_id,
                        "flow_id": f"{block_id}:source:trunk",
                        "template_role": "source-egress-belt",
                        "source_network_route": True,
                        "source_network_primary": True,
                        "source_route_index": route_index,
                        "depends_on": [
                            egress.id if route_index == 0 else trunk[-1].id
                        ],
                    },
                )
            )
        primary_geometry = (
            egress,
            tuple(trunk),
            BlueprintPort(
                f"{block_id}:source:{product}",
                "item",
                "output",
                source_position,
                direction,
                900,
                product,
            ),
        )
        break
    if primary_geometry is None:
        raise CompactLayoutError(
            f"block {block_id} primary output buffer has no clear egress"
        )

    primary_egress, primary_belts, primary_port = primary_geometry
    generated: list[BlueprintEntity] = [
        primary_egress,
        *primary_belts,
    ]
    occupied.update(_occupied_tiles(generated))
    primary_route = BlueprintIR(
        label=f"{block_id} output trunk",
        entities=primary_belts,
        capability_fingerprint=ir.capability_fingerprint,
    )
    tunnel_occupancy: set[tuple[int, int, int]] = set()
    endpoint_occupancy: set[tuple[int, int, int]] = set()
    _register_underground_occupancy(
        ir.entities,
        tunnel_occupancy,
        endpoint_occupancy,
    )
    errors: list[str] = []
    secondary_buffers = tuple(
        sorted(
            (value for value in buffers if value.id != primary_buffer.id),
            key=lambda value: value.id,
        )
    )
    primary_side_tiles = tuple(
        (
            _tile(belt.position)[0] + side[0],
            _tile(belt.position)[1] + side[1],
        )
        for belt in primary_belts
        for side in (
            (
                -_direction_vector(belt.direction)[1],
                _direction_vector(belt.direction)[0],
            ),
            (
                _direction_vector(belt.direction)[1],
                -_direction_vector(belt.direction)[0],
            ),
        )
    )
    for buffer_index, buffer in enumerate(secondary_buffers, 1):
        local_outward = outward_by_buffer[buffer.id]
        drop_directions = tuple(
            dict.fromkeys(
                (
                    (local_outward[1], -local_outward[0]),
                    (-local_outward[1], local_outward[0]),
                    local_outward,
                    (-local_outward[0], -local_outward[1]),
                )
            )
        )
        selected: tuple[BlueprintEntity, BlueprintEntity, tuple[BlueprintEntity, ...]] | None = None
        for drop in drop_directions:
            inserter_position = _offset(buffer.position, drop, 1)
            belt_position = _offset(buffer.position, drop, 2)
            if {
                _tile(inserter_position),
                _tile(belt_position),
            } & occupied:
                continue
            forward_directions = sorted(
                ((0, -1), (1, 0), (0, 1), (-1, 0)),
                key=lambda value: (
                    min(
                        abs(_tile(_offset(belt_position, value, 1))[0] - target[0])
                        + abs(_tile(_offset(belt_position, value, 1))[1] - target[1])
                        for target in primary_side_tiles
                    ),
                    _vector_direction(value),
                ),
            )
            for forward in forward_directions:
                source_position = _offset(belt_position, forward, 1)
                source_tile = _tile(source_position)
                if (
                    source_tile in occupied
                    or source_tile == _tile(inserter_position)
                    or source_tile == _tile(primary_port.position)
                ):
                    continue
                egress = BlueprintEntity(
                    (
                        f"{block_id}:source:collector:{buffer_index:03d}:"
                        "inserter"
                    ),
                    logistics.inserter_name,
                    inserter_position,
                    _vector_direction((-drop[0], -drop[1])),
                    entity_type="inserter",
                    metadata={
                        "item": _entity_item(
                            catalog,
                            logistics.inserter_name,
                        ),
                        "filter_item": product,
                        "block_id": block_id,
                        "template_role": "source-egress-inserter",
                        "source_network_primary": False,
                        "depends_on": [buffer.id],
                    },
                )
                stub = BlueprintEntity(
                    (
                        f"{block_id}:source:collector:{buffer_index:03d}:"
                        "belt"
                    ),
                    "transport-belt",
                    belt_position,
                    _vector_direction(forward),
                    entity_type="transport-belt",
                    metadata={
                        "item": "transport-belt",
                        "material_item": product,
                        "block_id": block_id,
                        "flow_id": (
                            f"{block_id}:source:collector:"
                            f"{buffer_index:03d}:stub"
                        ),
                        "template_role": "source-egress-belt",
                        "source_network_route": True,
                        "source_network_primary": False,
                        "source_route_index": 0,
                        "depends_on": [egress.id],
                    },
                )
                source = BlueprintPort(
                    (
                        f"{block_id}:source:collector:{buffer_index:03d}:"
                        "merge-source"
                    ),
                    "item",
                    "output",
                    source_position,
                    stub.direction,
                    900,
                    product,
                )
                try:
                    branch, _merge_entity_id = _route_endpoint_merge(
                        (
                            f"{block_id}:source:collector:"
                            f"{buffer_index:03d}:route"
                        ),
                        source,
                        primary_route,
                        (
                            occupied
                            | {
                                _tile(inserter_position),
                                _tile(belt_position),
                                _tile(primary_port.position),
                            }
                        )
                        - {source_tile},
                        _underground_belts_available(catalog),
                        tunnel_occupancy,
                        endpoint_occupancy,
                        ir.capability_fingerprint,
                        False,
                    )
                except CompactLayoutError as exc:
                    errors.append(str(exc))
                    continue
                annotated: list[BlueprintEntity] = []
                previous_id = stub.id
                for entity in sorted(
                    branch.entities,
                    key=lambda value: (
                        int(value.metadata.get("route_index", 0)),
                        value.id,
                    ),
                ):
                    annotated_entity = replace(
                        entity,
                        metadata={
                            **entity.metadata,
                            "material_item": product,
                            "block_id": block_id,
                            "source_network_route": True,
                            "source_network_primary": False,
                            "depends_on": [previous_id],
                        },
                    )
                    annotated.append(annotated_entity)
                    previous_id = annotated_entity.id
                selected = (egress, stub, tuple(annotated))
                break
            if selected is not None:
                break
        if selected is None:
            raise CompactLayoutError(
                f"block {block_id} output buffer {buffer.id} cannot reach "
                "the shared source trunk: "
                + "; ".join(errors[-3:])
            )
        egress, stub, branch_entities = selected
        generated.extend((egress, stub, *branch_entities))
        _register_underground_occupancy(
            branch_entities,
            tunnel_occupancy,
            endpoint_occupancy,
        )
        occupied.update(
            _occupied_tiles((egress, stub, *branch_entities))
        )

    combined = BlueprintIR(
        label=f"{block_id} routed output collector",
        entities=(*ir.entities, *generated),
        capability_fingerprint=ir.capability_fingerprint,
    )
    combined.validate(catalog).require()
    return tuple(generated), primary_port


def _source_collector_route_contracts(
    ir: BlueprintIR,
) -> tuple[dict[str, Any], ...]:
    routes: dict[str, list[BlueprintEntity]] = defaultdict(list)
    for entity in ir.entities:
        route_id = str(entity.metadata.get("flow_id", ""))
        if route_id and entity.metadata.get("source_network_route") is True:
            routes[route_id].append(entity)
    return tuple(
        {
            "id": route_id,
            "kind": "internal-output",
            "material_name": str(
                values[0].metadata.get(
                    "material_item",
                    values[0].metadata.get("material_name", ""),
                )
            ),
            "entity_ids": [
                value.id
                for value in sorted(
                    values,
                    key=lambda entity: (
                        int(entity.metadata.get("route_index", 0)),
                        entity.id,
                    ),
                )
            ],
            "tile_count": len(values),
        }
        for route_id, values in sorted(routes.items())
    )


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
    tunnel_occupancy: set[tuple[int, int, int]],
    endpoint_occupancy: set[tuple[int, int, int]],
    capability_fingerprint: str,
    strict_source_facing: bool = True,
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
                    tunnel_occupancy=tunnel_occupancy,
                    endpoint_occupancy=endpoint_occupancy,
                    strict_source_facing=strict_source_facing,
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


def _register_underground_occupancy(
    entities: Iterable[BlueprintEntity],
    tunnel_occupancy: set[tuple[int, int, int]],
    endpoint_occupancy: set[tuple[int, int, int]],
) -> None:
    routes: dict[str, list[BlueprintEntity]] = defaultdict(list)
    for entity in entities:
        route_id = str(entity.metadata.get("flow_id", ""))
        if entity.name == "underground-belt" and route_id:
            routes[route_id].append(entity)
    for route_id, values in sorted(routes.items()):
        ordered = sorted(
            values,
            key=lambda value: (
                int(value.metadata.get("route_index", 0)),
                value.id,
            ),
        )
        for entrance, exit_entity in zip(ordered, ordered[1:]):
            if (
                entrance.belt_to_ground_type != "input"
                or exit_entity.belt_to_ground_type != "output"
            ):
                continue
            entrance_tile = _tile(entrance.position)
            exit_tile = _tile(exit_entity.position)
            if (
                entrance_tile[0] != exit_tile[0]
                and entrance_tile[1] != exit_tile[1]
            ):
                raise CompactLayoutError(
                    f"underground route {route_id} has diagonal endpoints"
                )
            axis = 0 if entrance_tile[1] == exit_tile[1] else 1
            minimum = min(entrance_tile[axis], exit_tile[axis])
            maximum = max(entrance_tile[axis], exit_tile[axis])
            fixed = entrance_tile[1 - axis]
            occupied = {
                (
                    value if axis == 0 else fixed,
                    fixed if axis == 0 else value,
                    axis,
                )
                for value in range(minimum, maximum + 1)
            }
            conflict = occupied & tunnel_occupancy
            if conflict:
                tile = min(conflict)
                raise CompactLayoutError(
                    f"underground route {route_id} overlaps another "
                    f"same-axis tunnel at {tile[0]},{tile[1]}"
                )
            tunnel_occupancy.update(occupied)
            endpoint_occupancy.update(
                {
                    (*entrance_tile, axis),
                    (*exit_tile, axis),
                }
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
) -> tuple[
    BlueprintIR,
    tuple[dict[str, Any], ...],
    dict[str, dict[str, Any]],
]:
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
    target_parents: dict[str, dict[str, Any]] = {}
    connected: list[tuple[Position, str, str]] = [
        (source_position, source_name, "")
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
        parent_position, parent_name, parent_entity_id = parent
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
                        "power_parent_entity_id": parent_entity_id,
                        "depends_on": (
                            [parent_entity_id]
                            if parent_entity_id
                            else []
                        ),
                    },
                )
                entities.append(pole)
                route_ids.append(pole.id)
                occupied.update(_occupied_tiles((pole,)))
                connected.append((position, pole_name, pole.id))
                parent_position = position
                parent_name = pole_name
                parent_entity_id = pole.id
        target_parents[target.id] = {
            "power_parent_position": parent_position.to_dict(),
            "power_parent_entity": parent_name,
            "power_parent_entity_id": parent_entity_id,
        }
        connected.append((target.position, target.name, target.id))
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
        target_parents,
    )


def _bind_power_parent(
    entity: BlueprintEntity,
    parent: dict[str, Any] | None,
) -> BlueprintEntity:
    if not parent:
        return entity
    metadata = dict(entity.metadata)
    metadata.update(parent)
    parent_entity_id = str(parent.get("power_parent_entity_id", ""))
    dependencies = list(metadata.get("depends_on", []))
    if parent_entity_id and parent_entity_id not in dependencies:
        dependencies.append(parent_entity_id)
    metadata["depends_on"] = dependencies
    return replace(entity, metadata=metadata)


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
        and (
            (
                port.material_kind == "item"
                and port.material_name in value.prepared.input_order
            )
            or (
                port.material_kind == "fluid"
                and port.material_name
                in value.prepared.fluid_input_order
            )
        )
    ]
    input_by_material = {
        (port.material_kind, port.material_name): port
        for port in inputs
    }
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
                "id": input_by_material[material_kind, item].id,
                "item": item,
                "rate_per_minute": value.prepared.input_rates[item],
                "kind": (
                    f"template-input-{index}"
                    if material_kind == "item"
                    else f"template-fluid-input-{index}"
                ),
                "material_kind": material_kind,
            }
            for index, (material_kind, item) in enumerate(
                (
                    *(('item', item) for item in value.prepared.input_order),
                    *(
                        ('fluid', fluid)
                        for fluid in value.prepared.fluid_input_order
                    ),
                ),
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
    entity_tiles = _occupied_tiles(value.local_ir.entities)
    route_tiles = _material_port_service_tiles(value.local_ir.ports) - entity_tiles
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
        route_tiles=tuple(
            sorted((x - left, y - top) for x, y in route_tiles)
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


def _prototype_footprint_tiles(
    catalog: PrototypeCatalog,
    entity_name: str,
    position: Position,
) -> set[tuple[int, int]]:
    prototype = catalog.entities.get(entity_name)
    if prototype is None:
        prototype = catalog.machines.get(entity_name)
    width = max(1, int(getattr(prototype, "width", 1)))
    height = max(1, int(getattr(prototype, "height", 1)))
    left = math.floor(position.x - width / 2)
    top = math.floor(position.y - height / 2)
    return {
        (left + x, top + y)
        for x in range(width)
        for y in range(height)
    }


def _fluid_port_service_tiles(
    ports: Iterable[BlueprintPort],
) -> set[tuple[int, int]]:
    return _material_port_service_tiles(
        port for port in ports if port.material_kind == "fluid"
    )


def _material_port_service_tiles(
    ports: Iterable[BlueprintPort],
) -> set[tuple[int, int]]:
    result: set[tuple[int, int]] = set()
    for port in ports:
        if port.material_kind not in {"item", "fluid"}:
            continue
        vector = _direction_vector(port.facing)
        clearance = 2 if port.material_kind == "fluid" else 1
        for distance in range(1, clearance + 1):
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
        if entity.name not in {"transport-belt", "underground-belt"}:
            continue
        if (
            entity.name == "underground-belt"
            and entity.belt_to_ground_type == "input"
        ):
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


def _incompatible_belt_exit_tiles(
    entities: Iterable[BlueprintEntity],
    material: str,
) -> set[tuple[int, int]]:
    result: set[tuple[int, int]] = set()
    for entity in entities:
        if entity.name not in {"transport-belt", "underground-belt"}:
            continue
        if (
            entity.name == "underground-belt"
            and entity.belt_to_ground_type == "input"
        ):
            continue
        carried = str(
            entity.metadata.get(
                "material_item",
                entity.metadata.get("material_name", ""),
            )
        )
        if not carried or carried == material:
            continue
        tile = _tile(entity.position)
        vector = _direction_vector(entity.direction)
        result.add((tile[0] + vector[0], tile[1] + vector[1]))
    return result


def _input_port(ir: BlueprintIR, item: str) -> BlueprintPort:
    return _material_input_port(ir, "item", item)


def _material_input_port(
    ir: BlueprintIR,
    material_kind: str,
    material_name: str,
) -> BlueprintPort:
    candidates = [
        value
        for value in ir.ports
        if value.material_kind == material_kind
        and value.direction == "input"
        and value.material_name == material_name
    ]
    if not candidates:
        raise CompactLayoutError(
            f"{ir.label} has no {material_kind} input port for "
            f"{material_name}"
        )
    return min(candidates, key=lambda value: value.id)


def _material_port_route_tiles(
    port: BlueprintPort,
) -> set[tuple[int, int]]:
    position = _tile(port.position)
    vector = _direction_vector(port.facing)
    return {
        position,
        (position[0] + vector[0], position[1] + vector[1]),
    }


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
    network_belts = sorted(
        (
            value
            for value in ir.entities
            if value.metadata.get("template_role")
            == "source-egress-belt"
            and value.metadata.get("source_network_primary") is True
            and value.metadata.get("material_item") == item
        ),
        key=lambda value: (
            int(value.metadata.get("source_route_index", 0)),
            value.id,
        ),
    )
    if network_belts:
        network_inserters = sorted(
            (
                value
                for value in ir.entities
                if value.metadata.get("template_role")
                == "source-egress-inserter"
                and value.metadata.get("source_network_primary") is True
                and value.metadata.get("filter_item") == item
            ),
            key=lambda value: value.id,
        )
        return (
            *(value.id for value in network_inserters),
            *(value.id for value in network_belts),
        )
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
    compile_fluid_pipe_routes,
