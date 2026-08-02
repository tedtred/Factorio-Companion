from __future__ import annotations

from factorio_companion.bootstrap.types import (
    BOOTSTRAP_MATERIAL_BUDGET,
    BOOTSTRAP_RADIUS,
    FreshBootstrapError,
)
from factorio_companion.contracts.models.enums import MissionStatus
from factorio_companion.contracts.models.mission import (
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
)


def bootstrap_mission(
    run_id: str,
    capability_fingerprint: str,
    *,
    owner_player: int = 1,
    force: str = "player",
    surface: str = "nauvis",
    steam_blocks: int = 1,
) -> MissionState:
    if steam_blocks not in {1, 2}:
        raise FreshBootstrapError(
            "fresh bootstrap supports one or two compact steam blocks"
        )
    mission_id = f"fc-fresh-bootstrap-{run_id}"
    material_budget = dict(BOOTSTRAP_MATERIAL_BUDGET)
    if steam_blocks == 2:
        material_budget.update(
            {
                "boiler": 2,
                "electric-mining-drill": 10,
                "pipe": 128,
                "small-electric-pole": 120,
                "steam-engine": 4,
                "transport-belt": 520,
            }
        )
    spec = MissionSpec(
        mission_id,
        (
            "Starting only from the live Freeplay inventory, establish "
            "steam power, a supply depot, electric extraction, and plates."
        ),
        "Fresh-world powered plates",
        owner_player,
        force,
        preferred_surfaces=(surface,),
        constraints={
            "bootstrap_radius": BOOTSTRAP_RADIUS,
            "enemy_bases": False,
            "world_mutation": False,
            "steam_blocks": steam_blocks,
            "allowed_technologies": ["automation", "electric-mining-drill"],
        },
        completion_metrics={
            "iron-plate": 54,
            "copper-plate": 27,
            "coal": 27,
            "stone": 13.5,
        },
    )
    envelope = MissionEnvelope(
        mission_id,
        owner_player,
        force,
        (surface,),
        (
            {
                "id": "fresh-bootstrap-zone",
                "surface": surface,
                "left_top_x": -BOOTSTRAP_RADIUS,
                "left_top_y": -BOOTSTRAP_RADIUS,
                "right_bottom_x": BOOTSTRAP_RADIUS,
                "right_bottom_y": BOOTSTRAP_RADIUS,
            },
        ),
        allowed_actions=(
            "construction",
            "configuration",
            "gathering",
            "hand-crafting",
            "research",
        ),
        material_budget=material_budget,
        power_budget_kw=1800 * steam_blocks,
        area_budget_tiles=BOOTSTRAP_RADIUS * BOOTSTRAP_RADIUS * 4,
        tolerance=0.15,
    )
    stages = (
        MissionStage(
            "stage-010-survey",
            mission_id,
            10,
            "construction",
            "Physically survey resources, water, and a starter district.",
            verification={"domain": "survey"},
        ),
        MissionStage(
            "stage-020-starter",
            mission_id,
            20,
            "construction",
            "Produce the live iron and copper technology triggers.",
            dependencies=("stage-010-survey",),
            verification={"domain": "starter"},
        ),
        MissionStage(
            "stage-030-power",
            mission_id,
            30,
            "construction",
            "Construct steam power, a lab, and a compact supply depot.",
            dependencies=("stage-020-starter",),
            verification={"domain": "power"},
        ),
        MissionStage(
            "stage-035-research",
            mission_id,
            35,
            "research",
            "Research automation and electric mining drills legally.",
            dependencies=("stage-030-power",),
            required_capabilities=("automation", "electric-mining-drill"),
            verification={"domain": "research"},
        ),
        MissionStage(
            "stage-037-supply",
            mission_id,
            37,
            "construction",
            "Craft and stock the post-unlock construction depot.",
            dependencies=("stage-035-research",),
            verification={"domain": "supply"},
        ),
        MissionStage(
            "stage-040-plates",
            mission_id,
            40,
            "construction",
            "Build electric mining and compact measured smelting.",
            dependencies=("stage-037-supply",),
            verification={"domain": "plates"},
        ),
    )
    return MissionState(
        spec,
        envelope,
        stages,
        status=MissionStatus.DRAFTED,
        capability_fingerprint=capability_fingerprint,
    )
