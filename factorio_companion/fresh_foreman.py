from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from factorio_companion.domain.enums import (
    MissionStatus,
)
from factorio_companion.domain.mission import (
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
)

from .models import Position

AUTOMATION_SCIENCE_TARGET_RATE = 60.0
AUTOMATION_SCIENCE_MINIMUM_RATE = 54.0
AUTOMATION_SCIENCE_RESEARCH_BATCH = 20
AUTOMATION_SCIENCE_MODULE_RATE = AUTOMATION_SCIENCE_TARGET_RATE
AUTOMATION_SCIENCE_MODULE_COUNT = 1
FOREMAN_MINING_RATES = {
    "iron-ore": 120.0,
    "copper-ore": 60.0,
    "coal": 60.0,
    "stone": 15.0,
}
FOREMAN_PLATE_RATES = {
    "iron-plate": 120.0,
    "copper-plate": 60.0,
}
AUTOMATION_SCIENCE_MATERIAL_BUDGET = {
    "assembling-machine-1": 16,
    "inserter": 160,
    "iron-chest": 32,
    "lab": 4,
    "long-handed-inserter": 80,
    "small-electric-pole": 160,
    "steel-chest": 32,
    "transport-belt": 1200,
    "underground-belt": 160,
    "wooden-chest": 64,
}


def automation_science_foreman_mission(
    run_id: str,
    capability_fingerprint: str,
    expansion_zones: Iterable[dict[str, Any]],
    *,
    planning_center: Position | None = None,
    owner_player: int = 1,
    force: str = "player",
    surface: str = "nauvis",
    research_complete: bool = False,
) -> MissionState:
    mission_id = f"fc-fresh-red-science-{run_id}-compact-v2"
    zones = tuple(dict(value) for value in expansion_zones)
    if not zones:
        raise ValueError("automation science mission requires an approved zone")
    constraints: dict[str, Any] = {
        "mission_kind": "fresh_automation_science",
        "allowed_technologies": ["logistics"],
        "source_contracts": {
            "iron-plate": FOREMAN_PLATE_RATES["iron-plate"],
            "copper-plate": FOREMAN_PLATE_RATES["copper-plate"],
        },
        "production_strategy": "single-compact-60-spm",
        "research_complete_at_creation": bool(research_complete),
    }
    if planning_center is not None:
        constraints["planning_center"] = planning_center.to_dict()
    spec = MissionSpec(
        mission_id,
        (
            "Use the registered plate supply to build and operate a compact "
            "60 SPM automation-science factory, feed powered labs, and "
            "complete logistics research."
        ),
        "Fresh-world automation science",
        owner_player,
        force,
        preferred_surfaces=(surface,),
        constraints=constraints,
        completion_metrics={
            "automation-science-pack": AUTOMATION_SCIENCE_MINIMUM_RATE,
        },
    )
    envelope = MissionEnvelope(
        mission_id,
        owner_player,
        force,
        (surface,),
        zones,
        allowed_actions=(
            "construction",
            "configuration",
            "gathering",
            "hand-crafting",
            "research",
        ),
        material_budget=dict(AUTOMATION_SCIENCE_MATERIAL_BUDGET),
        power_budget_kw=3600,
        area_budget_tiles=200000,
        tolerance=0.15,
    )
    stages: list[MissionStage] = []
    production_dependencies: tuple[str, ...] = ()
    if not research_complete:
        stages.extend(
            (
                MissionStage(
                    "stage-010-research-batch",
                    mission_id,
                    10,
                    "construction",
                    (
                        "Withdraw registered iron and copper plates, "
                        "physically hand-craft the exact logistics research "
                        "batch, and load the existing powered bootstrap lab."
                    ),
                    verification={
                        "domain": "physical-research-batch",
                        "target_item": "automation-science-pack",
                        "target_count": AUTOMATION_SCIENCE_RESEARCH_BATCH,
                        "destination": "existing-powered-lab",
                    },
                ),
                MissionStage(
                    "stage-020-logistics-research",
                    mission_id,
                    20,
                    "research",
                    (
                        "Queue and complete the unlocked nonmilitary "
                        "logistics technology."
                    ),
                    dependencies=("stage-010-research-batch",),
                    required_capabilities=("logistics",),
                    verification={"domain": "research"},
                ),
            )
        )
        production_dependencies = ("stage-020-logistics-research",)
    stages.append(
        MissionStage(
            "stage-030-red-science-production",
            mission_id,
            30,
            "construction",
            (
                "Compile and build one compact 60 SPM automation-science "
                "factory from the refreshed live logistics capabilities."
            ),
            dependencies=production_dependencies,
            verification={
                "domain": "solid-assembly",
                "target_item": "automation-science-pack",
                "target_rate_per_minute": AUTOMATION_SCIENCE_TARGET_RATE,
                "minimum_output_buffers": 2,
                "production_strategy": "single-compact-60-spm",
            },
        )
    )
    return MissionState(
        spec,
        envelope,
        tuple(stages),
        status=MissionStatus.DRAFTED,
        capability_fingerprint=capability_fingerprint,
    )
