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
from factorio_companion.models import Position

from .catalog import PrototypeCatalog
from .solid_layout_compiler import compile_solid_layout_impl
from .types import ProductionNode


def compile_solid_layout(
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
    return compile_solid_layout_impl(
        planner,
        goal,
        nodes,
        anchor,
        column_spacing,
        endpoints,
        allocations,
        power_anchor,
        catalog,
        route_variant=route_variant,
        existing_power_anchors=existing_power_anchors,
        site_blocked=site_blocked,
        existing_underground_tunnels=existing_underground_tunnels,
    )


__all__ = ["compile_solid_layout"]
