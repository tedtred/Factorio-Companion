from __future__ import annotations

from collections import Counter
from typing import Any

from factorio_companion.contracts.models.planning import (
    InputAllocation,
    MaterialFlow,
    PlanAction,
    ProductionBlock,
)
from factorio_companion.contracts.models.world import GoalSpec, InputEndpoint
from factorio_companion.geometry.routing import site_blocker_tiles
from factorio_companion.models import Position

from .catalog import PrototypeCatalog
from .solid_block_emitter import emit_production_blocks, prepare_block_specs
from .solid_flow_preparation import prepare_solid_flows
from .solid_flow_router import route_material_flows
from .solid_layout_state import SolidLayoutState
from .solid_power import connect_solid_power
from .types import ProductionNode
from .validation import validate_dedicated_belt_connections


def compile_solid_layout_impl(
    planner: Any,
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
    existing_underground_tunnels: frozenset[tuple[int, int, int]] = frozenset(),
) -> tuple[
    Position,
    tuple[PlanAction, ...],
    tuple[dict[str, Any], ...],
    Counter[str],
    tuple[ProductionBlock, ...],
    tuple[MaterialFlow, ...],
]:
    del planner
    blocked = (
        set(site_blocked)
        if site_blocked is not None
        else site_blocker_tiles(goal.constraints.get("site_blockers") or [])
    )
    state = SolidLayoutState(
        goal=goal,
        site_blocked=blocked,
        underground_tunnels=set(existing_underground_tunnels),
    )
    product_node, block_specs, maximum_depth = prepare_block_specs(
        nodes,
        anchor,
        column_spacing,
    )
    emit_production_blocks(state, block_specs)
    validate_dedicated_belt_connections(state.actions)
    routing_context = prepare_solid_flows(
        state,
        block_specs,
        product_node,
        endpoints,
        allocations,
    )
    material_flows = route_material_flows(
        state,
        routing_context,
        catalog,
        column_spacing=column_spacing,
        maximum_depth=maximum_depth,
        route_variant=route_variant,
    )
    connect_solid_power(
        state,
        routing_context,
        nodes,
        power_anchor,
        existing_power_anchors,
        catalog,
    )
    blocks = _production_block_contracts(state, block_specs)
    validate_dedicated_belt_connections(state.actions)
    return (
        anchor,
        tuple(state.actions),
        tuple(state.previews),
        state.required,
        blocks,
        material_flows,
    )


def _production_block_contracts(
    state: SolidLayoutState,
    block_specs: dict[str, dict[str, Any]],
) -> tuple[ProductionBlock, ...]:
    blocks: list[ProductionBlock] = []
    for recipe_name in sorted(
        block_specs,
        key=lambda name: (block_specs[name]["depth"], name),
    ):
        spec = block_specs[recipe_name]
        production_node: ProductionNode = spec["node"]
        block_id = str(spec["id"])
        positions = [
            Position.from_dict(action.payload.get("position"))
            for action in state.actions
            if action.payload.get("block_id") == block_id
        ]
        input_rates = {
            ingredient.name: production_node.crafts_per_minute * ingredient.amount
            for ingredient in production_node.recipe.ingredients
        }
        output_rates = {
            product.name: production_node.crafts_per_minute * product.amount
            for product in production_node.recipe.products
        }
        blocks.append(
            ProductionBlock(
                block_id,
                recipe_name,
                production_node.machine.name,
                production_node.machine_count,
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
                tuple(dict.fromkeys(state.action_ids_by_block[block_id])),
                {
                    "left_top_x": min(item.x for item in positions) - 1,
                    "left_top_y": min(item.y for item in positions) - 1,
                    "right_bottom_x": max(item.x for item in positions) + 1,
                    "right_bottom_y": max(item.y for item in positions) + 1,
                },
            )
        )
    return tuple(blocks)
