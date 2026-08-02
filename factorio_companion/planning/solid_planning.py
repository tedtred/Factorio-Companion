from __future__ import annotations

from typing import Any

from factorio_companion.contracts.models.world import (
    GoalSpec,
    InputEndpoint,
)
from factorio_companion.contracts.models.planning import (
    InputAllocation,
    PlanRevision,
    VerificationSpec,
)
from factorio_companion.geometry.routing import (
    position_distance,
    position_tile,
    site_belt_exit_tiles,
    site_blocker_tiles,
)
from factorio_companion.models import Position, WorldSnapshot

from .catalog import PrototypeCatalog
from .packages import make_work_packages, validate_action_dependencies
from .solid_geometry import (
    construction_boundary_tiles,
    solid_candidate_anchors,
    validate_actions_in_bounds,
)
from .types import LayoutTopologyError, ProductionNode
from .validation import (
    material_flow_verification_timing,
    validate_material_flows,
)


def connected_general_solid_plan(
    planner: Any,
    goal: GoalSpec,
    snapshot: WorldSnapshot,
    catalog: PrototypeCatalog,
    anchor: Position,
    revision: int,
    target_item: str,
    target_rate: float,
    endpoints: tuple[InputEndpoint, ...],
    allocations: tuple[InputAllocation, ...],
    nodes: list[ProductionNode],
) -> PlanRevision:
    power_poles = sorted(
        list((snapshot.site_context or {}).get("power_poles", [])),
        key=lambda pole: (
            position_distance(anchor, Position.from_dict(pole.get("position"))),
            str(pole.get("name", "")),
        ),
    )
    if not power_poles:
        raise ValueError(
            "a reachable existing electric pole is required near the plan site"
        )
    planner._require_solid_entities(catalog, nodes)

    compact = _compact_plan(
        planner, goal, snapshot, catalog, anchor, revision, target_item,
        target_rate, endpoints, allocations, nodes,
    )
    if compact is not None:
        return compact

    construction_bounds = goal.constraints.get("construction_bounds")
    site_blocker_values = tuple(goal.constraints.get("site_blockers") or ())
    site_blocked = site_blocker_tiles(site_blocker_values)
    site_blocked.update(site_belt_exit_tiles(site_blocker_values))
    site_blocked.update(construction_boundary_tiles(construction_bounds))
    existing_underground_tunnels = frozenset(
        (tile[0], tile[1], axis)
        for value in site_blocker_values
        if str(value.get("name", "")) == "underground-belt"
        for tile in (position_tile(Position.from_dict(value.get("position"))),)
        for axis in (0, 1)
    )
    last_error: ValueError | None = None
    compiled = None
    for spacing in (16, 24, 32):
        spacing_invalid = False
        candidates = solid_candidate_anchors(
            goal,
            anchor,
            nodes,
            endpoints,
            allocations,
            spacing,
            Position.from_dict(power_poles[0].get("position")),
        )
        if goal.constraints.get("site_blockers"):
            candidate_budget = 12
        elif len(nodes) > 2:
            candidate_budget = 8
        else:
            candidate_budget = 4
        candidates = candidates[:candidate_budget]
        for candidate in candidates:
            for route_variant in range(2):
                try:
                    ordered_power_poles = sorted(
                        power_poles,
                        key=lambda pole: (
                            pole.get("electric_network_id") is None,
                            position_distance(
                                candidate,
                                Position.from_dict(pole.get("position")),
                            ),
                            str(pole.get("name", "")),
                        ),
                    )
                    selected_power_pole = ordered_power_poles[0]
                    selected_network_id = selected_power_pole.get("electric_network_id")
                    existing_power_anchors: tuple[Position, ...]
                    if selected_network_id is None:
                        existing_power_anchors = (
                            Position.from_dict(selected_power_pole.get("position")),
                        )
                    else:
                        existing_power_anchors = tuple(
                            Position.from_dict(pole.get("position"))
                            for pole in ordered_power_poles
                            if pole.get("electric_network_id") == selected_network_id
                        )
                    candidate_layout = planner._compile_solid_layout(
                        goal,
                        nodes,
                        candidate,
                        spacing,
                        endpoints,
                        allocations,
                        existing_power_anchors[0],
                        catalog,
                        route_variant,
                        existing_power_anchors=existing_power_anchors,
                        site_blocked=site_blocked,
                        existing_underground_tunnels=(existing_underground_tunnels),
                    )
                    validate_actions_in_bounds(
                        candidate_layout[1],
                        construction_bounds,
                    )
                    validate_action_dependencies(candidate_layout[1])
                    validate_material_flows(
                        candidate_layout[1],
                        candidate_layout[5],
                    )
                    compiled = candidate_layout
                    break
                except ValueError as exc:
                    last_error = exc
                    if isinstance(exc, LayoutTopologyError):
                        spacing_invalid = True
                        break
            if compiled is not None:
                break
            if spacing_invalid:
                break
        if compiled is not None:
            break
    if compiled is None:
        raise ValueError(
            f"no connected solid-item layout could be routed: {last_error}"
        )

    (
        selected_anchor,
        actions,
        previews,
        required_items,
        blocks,
        flows,
    ) = compiled
    validate_action_dependencies(actions)
    validate_material_flows(actions, flows)
    packages = make_work_packages(
        list(actions),
        catalog,
        selected_anchor,
        package_count=2,
    )
    targets = planner._verification_targets(target_item, target_rate, nodes)
    verification_warmup, verification_deadline = material_flow_verification_timing(
        actions,
        flows,
        catalog,
    )
    estimated_power = sum(
        node.machine_count * node.machine.energy_usage_kw for node in nodes
    )
    return PlanRevision(
        plan_id=f"fc-plan-{goal.created_event_id or goal.id}",
        revision=revision,
        goal=GoalSpec(
            **{
                **goal.to_dict(),
                "target_item": target_item,
                "target_rate": target_rate,
            }
        ),
        title=goal.title or f"Produce {target_item}",
        summary=(
            f"General Nauvis solid-item layout for {target_rate:g} {target_item} "
            f"per minute using {len(blocks)} production blocks and two worker packages."
        ),
        actions=actions,
        entity_previews=previews,
        required_items=dict(required_items),
        acceptance_criteria=(
            "All approved blocks, dedicated material flows, recipes, and power "
            "connections exist.",
            f"Measured {target_item} production remains at or above "
            f"{target_rate * 0.9:g} per minute.",
            "Every critical intermediate remains at or above 80 percent of its "
            "calculated rate.",
            "Both workers commit construction actions without duplicate mutations.",
        ),
        risk=planner._assess_risk(
            goal,
            [
                (node, block.anchor, 0)
                for node, block in zip(
                    sorted(nodes, key=lambda item: item.recipe.name),
                    sorted(blocks, key=lambda item: item.recipe),
                    strict=False,
                )
            ],
            estimated_power,
        ),
        anchor=selected_anchor,
        expected_metrics={
            target.item: target.target_rate_per_minute for target in targets
        }
        | {"estimated_power_kw": estimated_power},
        planner_version="nauvis-solid-v3",
        input_endpoints=tuple(
            endpoint
            for endpoint in endpoints
            if any(
                allocation.endpoint_id == endpoint.id
                and allocation.allocated_rate_per_minute > 0
                for allocation in allocations
            )
        ),
        work_packages=tuple(packages),
        verification=VerificationSpec(
            target_item,
            target_rate,
            target_rate * 0.9,
            warmup_ticks=verification_warmup,
            deadline_ticks=verification_deadline,
            targets=targets,
        ),
        revision_schema=6,
        production_blocks=blocks,
        material_flows=flows,
        input_allocations=allocations,
    )


def _compact_plan(
    planner: Any,
    goal: GoalSpec,
    snapshot: WorldSnapshot,
    catalog: PrototypeCatalog,
    anchor: Position,
    revision: int,
    target_item: str,
    target_rate: float,
    endpoints: tuple[InputEndpoint, ...],
    allocations: tuple[InputAllocation, ...],
    nodes: list[ProductionNode],
) -> PlanRevision | None:
    compact_supported = all(
        len(node.recipe.ingredients)
        == sum(
            1 for ingredient in node.recipe.ingredients
            if ingredient.type == "item"
        )
        and 1 <= len(node.recipe.ingredients) <= 3
        for node in nodes
    )
    if goal.constraints.get("legacy_coordinate_planner") or not compact_supported:
        return None
    from factorio_companion.planning.compact import CompactSolidProductionCompiler

    compiled_goal = GoalSpec(**{
        **goal.to_dict(),
        "target_item": target_item,
        "target_rate": target_rate,
    })
    estimated_power = sum(
        node.machine_count * node.machine.energy_usage_kw for node in nodes
    )
    return CompactSolidProductionCompiler().compile(
        compiled_goal,
        snapshot,
        catalog,
        nodes,
        endpoints,
        allocations,
        anchor,
        revision,
        verification_targets=planner._verification_targets(
            target_item, target_rate, nodes
        ),
        risk=planner._assess_risk(
            compiled_goal,
            [(node, anchor, 0) for node in nodes],
            estimated_power,
        ),
        planner_workers=goal.constraints.get("planner_workers"),
    )
