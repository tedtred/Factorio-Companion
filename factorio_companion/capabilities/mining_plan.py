from __future__ import annotations

from typing import Any

from factorio_companion.capabilities.mining_context import MiningPlanContext
from factorio_companion.capabilities.mining_policy import mining_output_rates
from factorio_companion.capabilities.site_support import area_for_previews
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.enums import RiskLevel
from factorio_companion.contracts.models.planning import (
    PlanRevision,
    VerificationSpec,
    VerificationTarget,
)
from factorio_companion.contracts.models.world import GoalSpec, RiskAssessment
from factorio_companion.models import Position
from factorio_companion.planning.packages import make_work_packages


def assemble_mining_plan(
    ctx: MiningPlanContext,
    planner_id: str,
    power_anchor: Position,
    fluid_route_contracts: list[dict[str, Any]],
) -> PlanRevision:
    packages = make_work_packages(
        ctx.workspace.actions,
        ctx.catalog,
        power_anchor,
        package_count=2,
    )
    goal = GoalSpec(
        id=f"{ctx.mission.spec.id}-{ctx.stage.id}-goal",
        text=ctx.stage.objective,
        title=ctx.stage.objective,
        player_index=ctx.mission.spec.owner_player,
        force=ctx.mission.spec.force,
        surface=ctx.sketch.surfaces[0],
    )
    aggregate_rates = mining_output_rates(ctx.stage)
    mining_targets = tuple(
        VerificationTarget(item, rate, rate * 0.9, "final")
        for item, rate in sorted(ctx.build_rates.items())
        if rate > 1e-6
    )
    if not mining_targets:
        raise MissionStrategyRequired(
            "registered mining endpoints already satisfy this stage"
        )
    verification = VerificationSpec(
        mining_targets[0].item,
        mining_targets[0].target_rate_per_minute,
        mining_targets[0].minimum_rate_per_minute,
        targets=mining_targets,
        domain="mining-outputs",
        contracts={
            "endpoints": ctx.workspace.endpoint_contracts,
            "aggregate_rates": aggregate_rates,
            "fluid_inputs": [
                endpoint.to_dict() for endpoint in ctx.used_fluid_endpoints
            ],
            "fluid_routes": fluid_route_contracts,
        },
    )
    quote = {
        "materials": dict(ctx.workspace.required),
        "power_kw": ctx.workspace.required["electric-mining-drill"] * 90.0,
        "area_tiles": area_for_previews(ctx.workspace.previews),
        "fluid_inputs": dict(ctx.fluid_requirements),
        "preferred_resource_patch_ids": sorted(
            str(value)
            for value in ctx.sketch.strategy_preferences.get(
                "preferred_resource_patch_ids",
                (),
            )
            if str(value)
        ),
    }
    return PlanRevision(
        plan_id=f"fc-plan-{ctx.mission.spec.id}-{ctx.stage.id}",
        revision=1,
        goal=goal,
        title=ctx.stage.objective,
        summary=(
            "Capability-aware electric mining cells with physical output "
            "buffers and registered stage contracts."
        ),
        actions=tuple(ctx.workspace.actions),
        entity_previews=tuple(ctx.workspace.previews),
        required_items=dict(ctx.workspace.required),
        acceptance_criteria=(
            "Every approved mining drill and output chest exists and is powered.",
            "Every output chest is registered at its deterministic ore rate.",
            "Both physical workers commit construction actions.",
        ),
        risk=RiskAssessment(RiskLevel.LOW),
        anchor=power_anchor,
        expected_metrics=aggregate_rates,
        planner_version=planner_id,
        work_packages=tuple(packages),
        verification=verification,
        revision_schema=6,
        fluid_endpoints=ctx.used_fluid_endpoints,
        fluid_allocations=ctx.fluid_allocations,
        mission_id=ctx.mission.spec.id,
        mission_stage_id=ctx.stage.id,
        mission_envelope_hash=ctx.mission.envelope.envelope_hash,
        mission_quote=quote,
    )
