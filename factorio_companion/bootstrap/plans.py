from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import Any

from factorio_companion.bootstrap.types import (
    FRESH_BOOTSTRAP_PLANNER_VERSION,
    FreshBootstrapError,
)
from factorio_companion.contracts.models.factory import LayoutContract
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.planning import (
    PlanAction,
    PlanRevision,
    WorkPackage,
)
from factorio_companion.contracts.models.world import GoalSpec, RiskAssessment
from factorio_companion.models import Position
from factorio_companion.planning.packages import order_actions_by_dependencies


def bootstrap_work_package(
    package_id: str,
    actions: Iterable[PlanAction],
    required_items: dict[str, int] | None = None,
) -> WorkPackage:
    ordered = order_actions_by_dependencies(actions)
    action_ids = tuple(action.id for action in ordered)
    return WorkPackage(
        package_id,
        action_ids,
        dict(required_items or {}),
        (action_ids,) if action_ids else (),
        supply_mode="bootstrap",
    )


def bootstrap_goal(
    mission: MissionState,
    stage: MissionStage,
    suffix: str,
) -> GoalSpec:
    event_id = int.from_bytes(
        hashlib.sha256(
            f"{mission.spec.id}:{stage.id}:{suffix}".encode()
        ).digest()[:4],
        "big",
    )
    return GoalSpec(
        f"{mission.spec.id}:{stage.id}:{suffix}",
        stage.objective,
        stage.objective,
        mission.spec.owner_player,
        mission.spec.force,
        mission.spec.preferred_surfaces[0],
        created_event_id=event_id,
        constraints={"bootstrap_stage": stage.id},
    )


def mission_stage(mission: MissionState, suffix: str) -> MissionStage:
    stage = next(
        (value for value in mission.stages if value.id.endswith(f"-{suffix}")),
        None,
    )
    if stage is None:
        raise FreshBootstrapError(f"bootstrap mission has no {suffix} stage")
    return stage


def bootstrap_plan(
    mission: MissionState,
    stage: MissionStage,
    suffix: str,
    actions: tuple[PlanAction, ...],
    *,
    anchor: Position,
    title: str,
    summary: str,
    entity_previews: tuple[dict[str, Any], ...] = (),
    required_items: dict[str, int] | None = None,
    layout_contract: LayoutContract,
) -> PlanRevision:
    required = dict(required_items or {})
    goal = bootstrap_goal(mission, stage, suffix)
    package = bootstrap_work_package(
        f"bootstrap-{suffix}-package",
        actions,
        required,
    )
    bounds = layout_contract.bounds
    area = max(0.0, bounds.get("right", 0) - bounds.get("left", 0)) * max(
        0.0, bounds.get("bottom", 0) - bounds.get("top", 0)
    )
    return PlanRevision(
        f"{mission.spec.id}-{suffix}",
        1,
        goal,
        title,
        summary,
        actions,
        entity_previews=entity_previews,
        required_items=required,
        acceptance_criteria=(
            "Every physical action commits exactly once.",
            "Bootstrap inventory accounting remains authoritative.",
        ),
        risk=RiskAssessment(),
        anchor=anchor,
        planner_version=FRESH_BOOTSTRAP_PLANNER_VERSION,
        work_packages=(package,),
        revision_schema=6,
        mission_id=mission.spec.id,
        mission_stage_id=stage.id,
        mission_envelope_hash=mission.envelope.envelope_hash,
        mission_quote={
            "materials": required,
            "power_kw": 0,
            "area_tiles": area,
            "capability_fingerprint": mission.capability_fingerprint,
            "strategy_id": FRESH_BOOTSTRAP_PLANNER_VERSION,
        },
        layout_contract=layout_contract,
    )
