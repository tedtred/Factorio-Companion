from __future__ import annotations

import math
import time
from collections import defaultdict
from dataclasses import replace
from typing import Any

from factorio_companion.compact_layout import (
    MAX_COMPOSE_ATTEMPTS,
    CompactLayoutError,
    CompactLayoutSearch,
    PackedCandidate,
    PackFlow,
    layout_deadline_seconds,
)
from factorio_companion.domain.gameplay import (
    FluidEndpoint,
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
)
from factorio_companion.domain.planning import (
    FluidAllocation,
    InputAllocation,
    PlanRevision,
    VerificationTarget,
)
from factorio_companion.geometry.routing import site_blocker_tiles
from factorio_companion.geometry_emitters import (
    emit_machine_grid,
)
from factorio_companion.geometry_templates import (
    GeometryTemplateError,
    GeometryTemplateRegistry,
)
from factorio_companion.models import Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.types import ProductionNode

from .block_geometry import (
    bind_full_port_ids,
    decorate_solid_block,
    source_collector_route_contracts,
)
from .candidate import compose_candidate
from .contracts import (
    enclosed_output_buffer,
    find_source_port,
    material_input_port,
    pack_block,
    recipe_depths,
    reserved_endpoint_egress_tiles,
)
from .fluid_geometry import (
    emit_fluid_only_machine_grid,
    emit_internal_fluid_manifolds,
    reserve_fluid_input_ports,
)
from .site_routing import (
    compact_anchor_offsets,
    compact_failure_scope,
    core_origin_within_bounds,
    endpoint_coordinate_phase,
    select_solid_logistics,
)
from .types import (
    COMPACT_SOLID_PLANNER_VERSION,
    CompactSiteConstraints,
    PreparedBlock,
    SolidLogistics,
)

# Candidates tried at each further anchor once the first anchors turned out to
# be occupied ground.
CANDIDATES_PER_FALLBACK_ANCHOR = 3


def _is_natural_obstacle(value: Any) -> bool:
    return (
        str(value.get("type", "")) in {"tree", "simple-entity"}
        and str(value.get("force", "neutral")) == "neutral"
    )


def _goal_clears_natural(goal: GoalSpec) -> bool:
    """Whether the goal's own blocker list already leaves trees and rocks out.

    A mission allowed to gather declares its site blockers without them. A
    goal that declares none, or still lists them, keeps every live blocker.
    """

    declared = goal.constraints.get("site_blockers")
    if not declared:
        return False
    return not any(_is_natural_obstacle(value) for value in declared)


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
        capability_fingerprint = str(goal.constraints.get("capability_fingerprint", ""))
        logistics, prepared = self._prepare_recipe_blocks(
            goal, catalog, nodes, capability_fingerprint
        )
        district_size, search = self._search_layout_candidates(
            goal, prepared, started, planner_workers
        )
        site = self._site_constraints(
            snapshot,
            endpoints,
            allocations,
            fluid_endpoints,
            district_size,
            clear_natural=_goal_clears_natural(goal),
        )
        return self._compile_ranked_candidates(
            goal,
            snapshot,
            catalog,
            prepared,
            search,
            site,
            anchor,
            district_size,
            endpoints,
            allocations,
            revision,
            verification_targets,
            risk,
            capability_fingerprint,
            logistics,
            fluid_endpoints,
            fluid_allocations,
            compiler_version,
            started,
        )

    def _prepare_recipe_blocks(
        self,
        goal: GoalSpec,
        catalog: PrototypeCatalog,
        nodes: list[ProductionNode],
        capability_fingerprint: str,
    ) -> tuple[SolidLogistics, tuple[PreparedBlock, ...]]:
        logistics = select_solid_logistics(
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
        depth_by_recipe = recipe_depths(nodes)
        consumers_by_product: dict[str, int] = defaultdict(int)
        products = {product.name for node in nodes for product in node.recipe.products}
        for node in nodes:
            for ingredient in node.recipe.ingredients:
                if ingredient.type == "item" and ingredient.name in products:
                    consumers_by_product[ingredient.name] += 1
        prepared = []
        for node in sorted(
            nodes,
            key=lambda value: (depth_by_recipe[value.recipe.name], value.recipe.name),
        ):
            depth = depth_by_recipe[node.recipe.name]
            is_final = any(
                product.name == goal.target_item for product in node.recipe.products
            )
            prepared.append(
                self._prepare_block(
                    node,
                    depth,
                    consumers_by_product,
                    catalog,
                    capability_fingerprint,
                    logistics,
                    (
                        max(1, int(goal.constraints.get("minimum_output_buffers", 1)))
                        if is_final
                        else 1
                    ),
                    output_buffer=(
                        str(goal.constraints.get("output_buffer_entity", ""))
                        if is_final
                        else ""
                    ),
                )
            )
        return logistics, tuple(prepared)

    def _search_layout_candidates(
        self,
        goal: GoalSpec,
        prepared: tuple[PreparedBlock, ...],
        started: float,
        planner_workers: int | None,
    ) -> tuple[int, Any]:
        pack_blocks = tuple(
            pack_block(value) for value in prepared if value.local_ir.bounds is not None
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
                    find_source_port(source.local_ir, ingredient.name).id
                    if source is not None
                    else ""
                ),
                material_input_port(
                    target.local_ir, ingredient.type, ingredient.name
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
                32 if goal.target_item == "automation-science-pack" else 64,
            )
        )
        search = CompactLayoutSearch(
            maximum_candidates=256,
            deadline_seconds=max(
                0.1,
                layout_deadline_seconds() - (time.monotonic() - started),
            ),
        ).search(
            pack_blocks,
            pack_flows,
            width=district_size,
            height=district_size,
            seed=int(goal.constraints.get("seed", 0)),
            planner_workers=planner_workers,
        )
        return district_size, search

    def _site_constraints(
        self,
        snapshot: WorldSnapshot,
        endpoints: tuple[InputEndpoint, ...],
        allocations: tuple[InputAllocation, ...],
        fluid_endpoints: tuple[FluidEndpoint, ...],
        district_size: int,
        *,
        clear_natural: bool = False,
    ) -> CompactSiteConstraints:
        site_context = snapshot.site_context or {}
        live_blockers = site_context.get("blockers") or ()
        if clear_natural:
            # The mission may clear trees and rocks under its own footprint,
            # so they do not rule a site out.
            live_blockers = [
                value for value in live_blockers if not _is_natural_obstacle(value)
            ]
        blocked = site_blocker_tiles(live_blockers)
        blocked.update(site_blocker_tiles(site_context.get("power_poles") or ()))
        allocated_endpoint_ids = {
            allocation.endpoint_id
            for allocation in allocations
            if allocation.allocated_rate_per_minute > 0
        }
        blocked.update(
            tile
            for endpoint in endpoints
            if endpoint.id not in allocated_endpoint_ids
            for tile in reserved_endpoint_egress_tiles(endpoint)
        )
        existing_power = tuple(
            sorted(
                (
                    (
                        Position.from_dict(value.get("position")),
                        str(value.get("name", "medium-electric-pole")),
                    )
                    for value in site_context.get("power_poles", [])
                ),
                key=lambda value: (value[0].y, value[0].x, value[1]),
            )
        )
        if not existing_power:
            raise CompactLayoutError(
                "compact production requires a live powered pole anchor"
            )
        return CompactSiteConstraints(
            frozenset(blocked),
            existing_power,
            compact_anchor_offsets(district_size),
            endpoint_coordinate_phase(endpoints, allocations),
            frozenset(
                {
                    *(value.item for value in endpoints),
                    *(value.fluid for value in fluid_endpoints),
                }
            ),
        )

    def _compile_ranked_candidates(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        prepared: tuple[PreparedBlock, ...],
        search: Any,
        site: CompactSiteConstraints,
        anchor: Position,
        district_size: int,
        endpoints: tuple[InputEndpoint, ...],
        allocations: tuple[InputAllocation, ...],
        revision: int,
        verification_targets: tuple[VerificationTarget, ...],
        risk: RiskAssessment,
        capability_fingerprint: str,
        logistics: SolidLogistics,
        fluid_endpoints: tuple[FluidEndpoint, ...],
        fluid_allocations: tuple[FluidAllocation, ...],
        compiler_version: str,
        started: float,
    ) -> PlanRevision:
        prepared_by_id = {value.id: value for value in prepared}
        internally_invalid: set[str] = set()
        errors: list[str] = []
        attempts = 0

        def exhausted() -> bool:
            # Counted, not timed, so a slow host tries the same candidates.
            return (
                attempts >= MAX_COMPOSE_ATTEMPTS
                or time.monotonic() - started >= layout_deadline_seconds()
            )

        def compose(
            candidate: Any, evaluation: Any, core_origin: Position
        ) -> PlanRevision:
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
                site.existing_power,
                site.blocked_tiles,
                revision,
                verification_targets,
                risk,
                capability_fingerprint,
                logistics,
                fluid_endpoints,
                fluid_allocations,
                compiler_version,
            )

        def origin_for(offset_x: int, offset_y: int) -> Position | None:
            core_origin = Position(
                round(anchor.x) + offset_x + site.coordinate_phase.x,
                round(anchor.y) + offset_y + site.coordinate_phase.y,
            )
            if not core_origin_within_bounds(
                core_origin,
                district_size,
                goal.constraints.get("construction_bounds"),
            ):
                return None
            return core_origin

        scopes: list[str] = []
        tried_offsets: list[tuple[int, int]] = []
        for offset_x, offset_y in site.anchor_offsets:
            core_origin = origin_for(offset_x, offset_y)
            if core_origin is None:
                continue
            tried_offsets.append((offset_x, offset_y))
            for candidate, evaluation in search.ranked_candidates:
                if candidate.id in internally_invalid:
                    continue
                attempts += 1
                try:
                    return compose(candidate, evaluation, core_origin)
                except (CompactLayoutError, GeometryTemplateError, ValueError) as exc:
                    scope = compact_failure_scope(str(exc), site.endpoint_materials)
                    scopes.append(scope)
                    errors.append(f"[{scope}] {exc}")
                    if scope == "internal":
                        internally_invalid.add(candidate.id)
                    if exhausted():
                        break
            if exhausted():
                break
        if scopes.count("site") * 2 > len(scopes):
            # Most tries ran into something already standing there, such as
            # the line an earlier stage of the same mission built. The
            # candidates are not the problem, the ground is: walk the
            # remaining anchors with the best few candidates each.
            extra = 0
            for offset_x, offset_y in site.anchor_offsets:
                if (offset_x, offset_y) in tried_offsets:
                    continue
                core_origin = origin_for(offset_x, offset_y)
                if core_origin is None:
                    continue
                for candidate, evaluation in search.ranked_candidates[
                    :CANDIDATES_PER_FALLBACK_ANCHOR
                ]:
                    if candidate.id in internally_invalid:
                        continue
                    if extra >= MAX_COMPOSE_ATTEMPTS:
                        break
                    extra += 1
                    attempts += 1
                    try:
                        return compose(candidate, evaluation, core_origin)
                    except (
                        CompactLayoutError,
                        GeometryTemplateError,
                        ValueError,
                    ) as exc:
                        scope = compact_failure_scope(str(exc), site.endpoint_materials)
                        errors.append(f"[{scope}] {exc}")
                        if scope == "internal":
                            internally_invalid.add(candidate.id)
                if extra >= MAX_COMPOSE_ATTEMPTS:
                    break
        detail = "; ".join(dict.fromkeys(errors[-8:]))
        raise CompactLayoutError(
            "no compact BlueprintIR candidate routed and validated "
            f"in {attempts} attempts" + (f": {detail}" if detail else "")
        )

    def _prepare_block(
        self,
        node: ProductionNode,
        depth: int,
        consumers_by_product: dict[str, int],
        catalog: PrototypeCatalog,
        capability_fingerprint: str,
        logistics: SolidLogistics,
        minimum_output_buffers: int,
        *,
        block_id: str = "",
        output_buffer: str = "",
    ) -> PreparedBlock:
        if output_buffer:
            logistics = replace(
                logistics,
                chest_name=self._output_buffer(catalog, logistics, output_buffer),
            )
        ingredients = tuple(
            value for value in node.recipe.ingredients if value.type == "item"
        )
        fluid_ingredients = tuple(
            value for value in node.recipe.ingredients if value.type == "fluid"
        )
        if len(ingredients) + len(fluid_ingredients) != len(node.recipe.ingredients):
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
            f"input-{index}": value.name for index, value in enumerate(ordered, 1)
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
                math.ceil(input_rates[ingredient.name] / node.machine_count / capacity),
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
        machines_per_row = 5 if node.recipe.name == "automation-science-pack" else 4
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
            instances, grid, routes = emit_fluid_only_machine_grid(
                self.registry,
                node,
                block_id,
                product,
                catalog,
                logistics,
                capability_fingerprint,
            )
        if ordered_fluids:
            grid = reserve_fluid_input_ports(
                grid,
                node.machine,
                block_id,
                ordered_fluids,
            )
            grid, fluid_routes = emit_internal_fluid_manifolds(
                grid,
                block_id,
                ordered_fluids,
                input_rates,
                catalog,
                capability_fingerprint,
            )
            routes = (*routes, *fluid_routes)
        decorated = decorate_solid_block(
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
            *source_collector_route_contracts(decorated),
        )
        decorated = bind_full_port_ids(decorated)
        return PreparedBlock(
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

    @staticmethod
    def _output_buffer(
        catalog: PrototypeCatalog,
        logistics: SolidLogistics,
        requested: str,
    ) -> str:
        """The chest a block's product is left in.

        A caller may ask for another one-tile chest, such as a passive
        provider chest for a robot mall. Anything else keeps the usual chest.
        """

        usual = catalog.entities.get(logistics.chest_name)
        spec = catalog.entities.get(requested) if requested else None
        if (
            spec is None
            or not spec.available
            or spec.type not in {"container", "logistic-container"}
            or (spec.width, spec.height)
            != ((usual.width, usual.height) if usual is not None else (1, 1))
        ):
            return logistics.chest_name
        return spec.name

    def _compose_candidate(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        prepared: tuple[PreparedBlock, ...],
        candidate: PackedCandidate,
        evaluation: Any,
        core_origin: Position,
        district_size: int,
        endpoints: tuple[InputEndpoint, ...],
        allocations: tuple[InputAllocation, ...],
        existing_power: tuple[tuple[Position, str], ...],
        site_blocked: frozenset[tuple[int, int]],
        revision: int,
        verification_targets: tuple[VerificationTarget, ...],
        risk: RiskAssessment,
        capability_fingerprint: str,
        logistics: SolidLogistics,
        fluid_endpoints: tuple[FluidEndpoint, ...],
        fluid_allocations: tuple[FluidAllocation, ...],
        compiler_version: str,
    ) -> PlanRevision:
        plan = compose_candidate(
            self.registry,
            goal,
            snapshot,
            catalog,
            prepared,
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
        if goal.constraints.get("require_output_egress"):
            # A route may pass right beside the finished product's buffer.
            # That layout builds, but nothing can ever take the product out,
            # so the next candidate is tried instead.
            final_actions = {
                action_id
                for block in plan.production_blocks
                if block.recipe == goal.target_item
                for action_id in block.action_ids
            }
            buffers = {
                action.id
                for action in plan.actions
                if action.id in final_actions
                and action.type == "build"
                and action.payload.get("template_role") == "output-buffer"
            }
            enclosed = enclosed_output_buffer(
                plan.actions, buffers, catalog, site_blocked
            )
            if enclosed is not None:
                raise CompactLayoutError(
                    f"the {goal.target_item} output buffer endpoint at "
                    f"{enclosed.x:g},{enclosed.y:g} has no clear extraction run"
                )
        return plan
