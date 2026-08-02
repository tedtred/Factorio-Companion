from __future__ import annotations

import math
from collections import Counter
from typing import Any

from factorio_companion.capabilities.site_support import (
    SMELTING_STEADY_STATE_BUFFER_TICKS,
    area_for_previews,
)
from factorio_companion.capabilities.smelting_actions import (
    SmeltingBuildWorkspace,
)
from factorio_companion.capabilities.smelting_layout import SmeltingLayout
from factorio_companion.capabilities.smelting_routing import (
    SmeltingRoutingResult,
)
from factorio_companion.capabilities.smelting_rows import SmeltingRows
from factorio_companion.contracts.models.enums import RiskLevel
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.planning import (
    PlanRevision,
    VerificationSpec,
    VerificationTarget,
)
from factorio_companion.contracts.models.topology import PlanSketch
from factorio_companion.contracts.models.world import GoalSpec, RiskAssessment
from factorio_companion.models import Position
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.packages import make_work_packages


def record_routable_layout(
    layout: SmeltingLayout,
    workspace: SmeltingBuildWorkspace,
    layout_search_stats: dict[str, Any],
) -> None:
    layout_search_stats["routable_candidates"] = (
        int(layout_search_stats["routable_candidates"]) + 1
    )
    best_belt_count = layout_search_stats["best_belt_count"]
    if best_belt_count is not None and workspace.required["transport-belt"] >= int(
        best_belt_count
    ):
        return
    breakdown = Counter(
        str(action.payload.get("block_id", "unassigned"))
        for action in workspace.actions
        if action.type == "build" and action.payload.get("entity") == "transport-belt"
    )
    layout_search_stats["best_belt_count"] = workspace.required["transport-belt"]
    layout_search_stats["best_anchor"] = {
        "x": layout.anchor_x,
        "y": layout.row_y,
    }
    layout_search_stats["best_belt_breakdown"] = dict(sorted(breakdown.items()))


def transport_belt_budget(
    mission: MissionState,
) -> int:
    budget_total = int(
        math.floor(
            mission.envelope.material_budget.get("transport-belt", 0)
            * (1 + mission.envelope.tolerance)
            + 1e-6
        )
    )
    return budget_total - int(mission.consumed_materials.get("transport-belt", 0))


def exceeds_transport_belt_budget(
    mission: MissionState,
    workspace: SmeltingBuildWorkspace,
) -> bool:
    budget_total = int(
        math.floor(
            mission.envelope.material_budget.get("transport-belt", 0)
            * (1 + mission.envelope.tolerance)
            + 1e-6
        )
    )
    return budget_total > 0 and workspace.required[
        "transport-belt"
    ] > transport_belt_budget(mission)


def _verification(
    layout: SmeltingLayout,
    workspace: SmeltingBuildWorkspace,
    rows: SmeltingRows,
    routing: SmeltingRoutingResult,
    catalog: PrototypeCatalog,
) -> tuple[VerificationSpec, int]:
    draft = layout.draft
    targets = tuple(
        VerificationTarget(item, rate, rate * 0.9, "final")
        for item, rate in draft.outputs.items()
    )
    primary_output = draft.ordered_outputs[0]
    belt = catalog.entities.get("transport-belt")
    belt_speed = (
        belt.belt_speed if belt is not None and belt.belt_speed > 0 else 0.03125
    )
    row_distribution_tiles = max(
        abs(math.floor(rows.common_input_x) - math.floor(rows.row_starts[item].x))
        for item in draft.ordered_outputs
    )
    coal_trunk_tiles = max(rows.coal_row_ys) - min(rows.coal_row_ys)
    internal_distribution_ticks = math.ceil(
        (row_distribution_tiles + coal_trunk_tiles) / belt_speed
    )
    warmup_ticks = max(
        3600,
        routing.longest_input_transit_ticks
        + internal_distribution_ticks
        + SMELTING_STEADY_STATE_BUFFER_TICKS,
    )
    deadline_ticks = max(21600, warmup_ticks + 14400)
    verification = VerificationSpec(
        primary_output,
        draft.outputs[primary_output],
        draft.outputs[primary_output] * 0.9,
        targets=targets,
        domain="smelting-outputs",
        warmup_ticks=warmup_ticks,
        deadline_ticks=deadline_ticks,
        contracts={
            "endpoints": workspace.output_contracts,
            "pause_and_release_inputs_on_complete": draft.batch_production,
        },
    )
    return verification, internal_distribution_ticks


def assemble_smelting_plan(
    mission: MissionState,
    stage: MissionStage,
    sketch: PlanSketch,
    catalog: PrototypeCatalog,
    planner_id: str,
    layout: SmeltingLayout,
    workspace: SmeltingBuildWorkspace,
    rows: SmeltingRows,
    routing: SmeltingRoutingResult,
    power_anchor: Position,
    layout_retry_count: int,
) -> PlanRevision:
    draft = layout.draft
    packages = make_work_packages(
        workspace.actions,
        catalog,
        power_anchor,
        package_count=2,
    )
    goal = GoalSpec(
        id=f"{mission.spec.id}-{stage.id}-goal",
        text=stage.objective,
        title=stage.objective,
        player_index=mission.spec.owner_player,
        force=mission.spec.force,
        surface=sketch.surfaces[0],
    )
    verification, internal_distribution_ticks = _verification(
        layout, workspace, rows, routing, catalog
    )
    configured_center = draft.configured_center
    quote = {
        "materials": dict(workspace.required),
        "power_kw": (
            workspace.required["inserter"] * 13.0
            + workspace.required["long-handed-inserter"] * 20.0
        ),
        "area_tiles": area_for_previews(workspace.previews),
        "layout_row_y": layout.row_y,
        "layout_anchor_x": layout.anchor_x,
        "layout_retry_count": layout_retry_count,
        "planning_bounds": {
            key: float(draft.bounds[key])
            for key in (
                "left_top_x",
                "left_top_y",
                "right_bottom_x",
                "right_bottom_y",
            )
        },
        "planning_center": {
            "x": (
                float(configured_center["x"])
                if isinstance(configured_center, dict)
                and configured_center.get("x") is not None
                else (
                    float(draft.bounds["left_top_x"])
                    + float(draft.bounds["right_bottom_x"])
                )
                / 2
            ),
            "y": draft.center_y,
        },
        "natural_obstacle_clearing": draft.allow_natural_clearing,
        "input_transit_ticks": routing.longest_input_transit_ticks,
        "internal_distribution_ticks": internal_distribution_ticks,
    }
    used_inputs = tuple(
        {endpoint.id: endpoint for endpoint in routing.used_inputs}.values()
    )
    return PlanRevision(
        plan_id=f"fc-plan-{mission.spec.id}-{stage.id}",
        revision=1,
        goal=goal,
        title=stage.objective,
        summary=(
            "Burner-furnace smelting rows use separate ore, fuel, and "
            "collection belts with routable output buffers."
        ),
        actions=tuple(workspace.actions),
        entity_previews=tuple(workspace.previews),
        required_items=dict(workspace.required),
        acceptance_criteria=(
            "Every furnace receives its approved ingredient and coal from "
            "dedicated capacity-bounded belts.",
            "Every product leaves on a separate collection belt.",
            "Every smelting output buffer is registered for downstream stages.",
            "Measured smelting production reaches the approved rates.",
        ),
        risk=RiskAssessment(RiskLevel.LOW),
        anchor=Position(layout.anchor_x, layout.row_y),
        expected_metrics=draft.outputs,
        planner_version=planner_id,
        input_endpoints=used_inputs,
        input_allocations=routing.allocations,
        work_packages=tuple(packages),
        verification=verification,
        revision_schema=6,
        mission_id=mission.spec.id,
        mission_stage_id=stage.id,
        mission_envelope_hash=mission.envelope.envelope_hash,
        mission_quote=quote,
    )
