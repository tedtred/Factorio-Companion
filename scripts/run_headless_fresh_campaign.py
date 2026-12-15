from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import sys
import time
import uuid
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# ruff: noqa: E402

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.adapters.mission_coordinator import (
    MissionCoordinator,
)
from factorio_companion.bridge import FactorioBridge
from factorio_companion.capabilities.mining import MiningCapabilityPlanner
from factorio_companion.capabilities.smelting import SmeltingCapabilityPlanner
from factorio_companion.contracts import execution_id_for_plan
from factorio_companion.copilot_models import (
    MissionStage,
    MissionState,
    MissionStatus,
    PlanRevision,
    PlanSketch,
)
from factorio_companion.domain.execution import ExecutionPhase, PackageStatus
from factorio_companion.fresh_bootstrap import (
    BOOTSTRAP_RADIUS,
    BootstrapSite,
    FreshBootstrapError,
    bootstrap_mission,
    bootstrap_worker_supply_targets,
    compile_power_direction_repair,
    compile_power_fuel_buffer,
    compile_power_fuel_delivery,
    compile_power_layout,
    inventory_preparation_plan,
    power_plan_has_fuel_buffer,
    select_bootstrap_site,
    site_reaches_water,
    starter_plan,
    survey_plan,
    survey_requirements_met,
    survey_sector_centers,
    temporary_furnace_positions,
)
from factorio_companion.fresh_foreman import (
    AUTOMATION_SCIENCE_RESEARCH_BATCH,
    FOREMAN_MINING_RATES,
    FOREMAN_PLATE_RATES,
    automation_science_foreman_mission,
)
from factorio_companion.geometry_templates import (
    GeometryTemplateRegistry,
)
from factorio_companion.headless import (
    FIXTURES,
    FRESH_TEST_MARKER_MOD,
    PRODUCTION_MOD,
    TEST_HELPER_MOD,
    HeadlessScenario,
)
from factorio_companion.headless.execution import load_execution
from factorio_companion.mission_planner import TechnologyGraph
from factorio_companion.models import PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.procedural_planner import (
    ProceduralPlanner,
    PrototypeCatalog,
)
from factorio_companion.state_store import CompanionStateStore
from scripts.run_headless_legacy_campaign import open_factorio_client

GAME_PORT = 34197
PHASES = ("survey", "starter", "power", "plates", "red-science")
CHECKPOINT_PHASES = (
    "survey",
    "starter",
    "power-stock",
    "power",
    "research",
    "supply",
    "fuel",
    "prime",
    "mining",
    "smelting-stock",
    "plates",
    "foreman-approved",
    "research-batch",
    "logistics-unlocked",
    "logistics-research",
    "red-production-stock",
    "red-production",
    "red-science",
)
STARTER_TRIGGER_TECHNOLOGIES = ("electronics", "steam-power")
MISSION_RESEARCH_TECHNOLOGIES = (
    "automation",
    "electric-mining-drill",
)
MINING_RATES = {
    "iron-ore": 60.0,
    "copper-ore": 30.0,
    "coal": 30.0,
    "stone": 15.0,
}
PLATE_RATES = {
    "iron-plate": 60.0,
    "copper-plate": 30.0,
}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Bootstrap powered plates from the live Freeplay inventory on "
            "a unique, unprepared Base 2.1.25 world."
        )
    )
    parser.add_argument(
        "--image",
        default="factoriotools/factorio:2.1.25",
    )
    parser.add_argument("--seed", type=int, default=424242)
    parser.add_argument("--rcon-port", type=int, default=27042)
    parser.add_argument(
        "--artifact-dir",
        type=Path,
        help=(
            "Parent directory for a unique run. Defaults to "
            "artifacts/headless-fresh-campaign."
        ),
    )
    parser.add_argument(
        "--resume",
        type=Path,
        help="Explicitly resume an existing run artifact directory.",
    )
    parser.add_argument(
        "--resume-from",
        choices=CHECKPOINT_PHASES,
        help=(
            "Resume an explicit saved phase within --resume instead of "
            "the latest checkpoint."
        ),
    )
    parser.add_argument(
        "--stop-after",
        choices=PHASES,
        default="plates",
    )
    parser.add_argument(
        "--planner-workers",
        type=int,
        default=min(4, max(1, (os.cpu_count() or 2) - 1)),
    )
    parser.add_argument(
        "--joined-audit",
        action="store_true",
        help="Wait for the mission owner and transfer the real player inventory.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=900,
        help="Per-plan wall-clock timeout.",
    )
    parser.add_argument(
        "--speed",
        type=int,
        choices=(1, 4, 10, 64),
        default=64,
    )
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--open-client", action="store_true")
    parser.add_argument("--keep-container", action="store_true")
    parser.add_argument(
        "--clear-wrecks",
        action="store_true",
        help=(
            "Allow approved plans to physically clear neutral small "
            "Freeplay crash-site debris."
        ),
    )
    parser.add_argument(
        "--skip-restarts",
        action="store_true",
        help="Skip the service reconnect and save-reload recovery exercises.",
    )
    args = parser.parse_args(argv)
    if args.resume is not None and args.artifact_dir is not None:
        parser.error("--resume and --artifact-dir are mutually exclusive")
    if args.resume_from is not None and args.resume is None:
        parser.error("--resume-from requires --resume")
    if args.planner_workers < 1 or args.planner_workers > 4:
        parser.error("--planner-workers must be between 1 and 4")
    if args.joined_audit:
        args.watch = True
    return args


def run_id() -> str:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{timestamp}-{uuid.uuid4().hex[:8]}"


def resolve_artifact_dir(
    args: argparse.Namespace,
) -> tuple[Path, str, bool]:
    if args.resume is not None:
        path = args.resume
        if not path.is_absolute():
            path = ROOT / path
        path = path.resolve()
        progress = read_json(path / "progress.json")
        if not path.is_dir() or not progress:
            raise RuntimeError(
                "--resume must name a prior run containing progress.json"
            )
        return path, str(progress["run_id"]), True
    identifier = run_id()
    parent = args.artifact_dir or Path(
        "artifacts/headless-fresh-campaign"
    )
    if not parent.is_absolute():
        parent = ROOT / parent
    return (parent / identifier).resolve(), identifier, False


def fresh_scenario(
    args: argparse.Namespace,
    artifact_dir: Path | None = None,
    identifier: str = "",
) -> HeadlessScenario:
    if artifact_dir is None:
        artifact_dir, identifier, _ = resolve_artifact_dir(args)
    watch = bool(args.watch or args.open_client or args.joined_audit)
    return HeadlessScenario(
        args.image,
        args.rcon_port,
        artifact_dir,
        args.keep_container or watch,
        game_port=GAME_PORT if watch else None,
        mod_list_name="mod-list-fresh-base.json",
        server_settings_name=(
            "server-settings-watch.json"
            if watch
            else "server-settings.json"
        ),
        container_label=f"fresh-{identifier or 'campaign'}",
        extra_mods=(FRESH_TEST_MARKER_MOD,),
        map_gen_settings_name="map-gen-settings-fresh.json",
        map_gen_seed=args.seed,
    )


def refresh_resume_mods(scenario: HeadlessScenario) -> None:
    scenario.mods.mkdir(parents=True, exist_ok=True)
    for source in (
        PRODUCTION_MOD,
        TEST_HELPER_MOD,
        *scenario.extra_mods,
    ):
        shutil.copytree(
            source,
            scenario.mods / source.name,
            dirs_exist_ok=True,
        )
    shutil.copy2(
        FIXTURES / scenario.mod_list_name,
        scenario.mods / "mod-list.json",
    )


def resume_working_copy(
    scenario: HeadlessScenario,
    checkpoint_save: Path,
    identifier: str,
) -> Path:
    working = scenario.saves / (
        f"{identifier}-resume-{uuid.uuid4().hex[:8]}.zip"
    )
    shutil.copy2(checkpoint_save, working)
    return working


def assert_pristine_world(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    seed: int,
) -> dict[str, Any]:
    profile = bridge.world_profile("nauvis", "player")
    if profile.seed != seed:
        raise AssertionError(
            f"fresh-world seed mismatch: expected {seed}, got {profile.seed}"
        )
    if profile.enemy_bases_enabled:
        raise AssertionError("fresh bootstrap world has enemy bases enabled")
    active_mods = set(profile.active_mods)
    required_mods = {
        "base",
        "factorio-companion",
        "factorio-companion-test-helper",
        "factorio-companion-fresh-test-marker",
    }
    if not required_mods.issubset(active_mods):
        raise AssertionError(
            "fresh-world mod set is incomplete: "
            f"{sorted(required_mods - active_mods)}"
        )
    forbidden_mods = {"space-age", "quality", "elevated-rails"}
    if active_mods.intersection(forbidden_mods):
        raise AssertionError(
            "fresh Base-only run loaded expansion mods: "
            f"{sorted(active_mods.intersection(forbidden_mods))}"
        )
    helper_status = scenario.remote(
        "factorio_companion_test_helper",
        "fresh_status",
        "status",
    )
    if not helper_status.get("marker_enabled"):
        raise AssertionError("fresh-world marker is not active")
    if helper_status.get("fixture_initialized"):
        raise AssertionError("legacy fixture initialization ran")
    if helper_status.get("researched_technologies"):
        raise AssertionError(
            "fresh force contains pre-researched technologies"
        )
    snapshot = bridge.snapshot()
    if snapshot.executions or snapshot.workers or snapshot.supply_chests:
        raise AssertionError(
            "fresh save already contains executions, workers, or depots"
        )
    mutation = scenario.remote(
        "factorio_companion_test_helper",
        "mutate",
        {
            "action": "prepare_campaign_area",
            "surface": "nauvis",
            "force": "player",
            "left_top": {"x": -4, "y": -4},
            "right_bottom": {"x": 4, "y": 4},
        },
    )
    if mutation.get("ok") or "fresh-world mode" not in str(
        mutation.get("error", "")
    ):
        raise AssertionError("fresh-world fixture mutation guard failed")
    return {
        "profile": profile.to_dict(),
        "helper_status": helper_status,
        "mutation_guard": mutation,
    }


def stage_plan(
    bridge: FactorioBridge,
    plan: PlanRevision,
    artifact_dir: Path,
) -> None:
    write_json(
        artifact_dir / f"{plan.plan_id}.json",
        plan.to_dict(),
    )
    validation = bridge.validate_plan(plan)
    if str(validation.get("status", "")) != "valid":
        raise RuntimeError(
            f"Factorio rejected {plan.plan_id}: {validation}"
        )
    staged = bridge.stage_plan(plan)
    if str(staged.get("status", "approved")) not in {
        "approved",
        "",
    }:
        raise RuntimeError(f"plan staging failed: {staged}")


def drive_plan(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    plan: PlanRevision,
    timeout: float,
    *,
    bootstrap_id: str,
    recovery: dict[str, bool],
    exercise_restarts: bool,
    generic_package_restarts: bool = False,
) -> FactorioBridge:
    deadline = time.monotonic() + timeout
    last_report = 0.0
    execution_id = execution_id_for_plan(plan.to_dict())
    action_by_id = {value.id: value for value in plan.actions}
    while time.monotonic() < deadline:
        execution = load_execution(bridge, execution_id)
        if execution.phase == ExecutionPhase.COMPLETE:
            return bridge
        if execution.phase in {
            ExecutionPhase.BLOCKED,
            ExecutionPhase.CANCELLED,
        }:
            raise RuntimeError(
                f"{execution_id} {execution.phase.value}: "
                f"{execution.blocker or execution.progress_note}"
            )
        now = time.monotonic()
        if now - last_report >= 5:
            bootstrap = bridge.bootstrap_status(1, "nauvis", "player")
            package_text = ", ".join(
                f"{package.id}={package.status.value}:"
                f"{len(package.completed_action_ids)}/{len(package.action_ids)}"
                for package in execution.packages
            )
            worker = bootstrap.worker_state if bootstrap else {}
            inventory = (
                bootstrap.inventory_ledger.current
                if bootstrap
                else {}
            )
            print(
                f"[{plan.mission_stage_id}] {execution.phase.value} "
                f"{package_text} "
                f"worker={worker.get('position', {})} "
                f"inventory={inventory} | {execution.progress_note}",
                flush=True,
            )
            last_report = now
        package_completed = sum(
            len(package.completed_action_ids)
            for package in execution.packages
        )
        package_total = sum(
            len(package.action_ids) for package in execution.packages
        )
        if (
            exercise_restarts
            and generic_package_restarts
            and execution.phase == ExecutionPhase.EXECUTE_PACKAGES
            and package_total > 0
            and not recovery["service_restart"]
            and package_completed >= max(1, package_total // 3)
        ):
            bridge.close()
            bridge = scenario.bridge()
            recovery["service_restart"] = True
            continue
        if (
            exercise_restarts
            and generic_package_restarts
            and execution.phase == ExecutionPhase.EXECUTE_PACKAGES
            and package_total > 0
            and not recovery["save_reload"]
            and package_completed >= max(2, package_total * 2 // 3)
        ):
            bridge.close()
            scenario.save_and_reload(
                f"{bootstrap_id}-production-package-reload"
            )
            bridge = scenario.bridge()
            recovery["save_reload"] = True
            continue
        active_packages = tuple(
            package
            for package in execution.packages
            if package.status
            not in {
                PackageStatus.COMPLETE,
                PackageStatus.CANCELLED,
                PackageStatus.BLOCKED,
            }
        )
        current_action: Any = None
        if execution.phase == ExecutionPhase.EXECUTE_PACKAGES:
            for package in active_packages:
                completed = set(package.completed_action_ids)
                action_id = next(
                    (
                        value
                        for value in package.action_ids
                        if value not in completed
                    ),
                    "",
                )
                if action_id:
                    current_action = action_by_id.get(action_id)
                    break
        should_reload = (
            exercise_restarts
            and not recovery["save_reload"]
            and current_action is not None
            and current_action.type == "transfer_inventory"
            and current_action.payload.get("source_inventory")
            == "furnace-result"
        )
        if should_reload:
            bridge.close()
            scenario.save_and_reload(
                f"{bootstrap_id}-starter-smelting-reload"
            )
            bridge = scenario.bridge()
            recovery["save_reload"] = True
            continue
        packages_to_advance = active_packages or execution.packages[:1]
        for package in packages_to_advance:
            response = bridge.bootstrap_step(
                1,
                "nauvis",
                "player",
                execution_id=execution.id,
                package_id=package.id,
                compact=True,
                max_actions=16,
            )
            if response.get("status") == "blocked":
                response_execution = response.get("execution") or {}
                worker_diagnostics = response.get("worker") or {}
                raise RuntimeError(
                    f"{execution_id} blocked: "
                    f"{response.get('error') or response_execution.get('blocker') or 'unknown package blocker'}; "
                    f"worker={json.dumps(worker_diagnostics, sort_keys=True)}"
                )
        if (
            exercise_restarts
            and not recovery["service_restart"]
            and current_action is not None
            and current_action.type == "hand_craft"
        ):
            bridge.close()
            bridge = scenario.bridge()
            recovery["service_restart"] = True
        time.sleep(0.02)
    raise TimeoutError(f"{plan.plan_id} did not complete within {timeout:g} seconds")


def checkpoint(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    store: CompanionStateStore,
    progress: dict[str, Any],
    phase: str,
) -> None:
    bootstrap = bridge.bootstrap_status(1, "nauvis", "player")
    if bootstrap is not None:
        store.save_bootstrap_state(bootstrap)
    save_name = f"{progress['run_id']}-{phase}"
    scenario.save(save_name)
    progress.update(
        {
            "phase": phase,
            "save_name": save_name,
            "updated_at": datetime.now(UTC).isoformat(),
            "bootstrap": bootstrap.to_dict() if bootstrap else None,
        }
    )
    write_json(scenario.artifact_dir / "progress.json", progress)


def advance_mission_stage(
    bridge: FactorioBridge,
    mission_id: str,
) -> None:
    response = bridge.mission_step(mission_id)
    if not response.get("ok", True):
        raise RuntimeError(f"mission stage did not advance: {response}")


def finalize_bootstrap_mission(
    bridge: FactorioBridge,
    mission_id: str,
    bootstrap_id: str,
    envelope_hash: str,
) -> MissionState:
    mission = authoritative_mission(bridge, mission_id)
    for _ in range(3):
        if mission.status == "complete":
            break
        advance_mission_stage(bridge, mission_id)
        mission = authoritative_mission(bridge, mission_id)
    if mission.status != "complete":
        raise RuntimeError(
            "verified bootstrap mission did not become complete: "
            f"{mission.status}"
        )
    response = bridge.bootstrap_step(
        1,
        "nauvis",
        mission.spec.force,
        finalize=True,
        bootstrap_id=bootstrap_id,
        mission_id=mission_id,
        envelope_hash=envelope_hash,
    )
    if not response.get("ok", True) or response.get("status") != "complete":
        raise RuntimeError(f"bootstrap finalization failed: {response}")
    return mission


def with_live_capabilities(
    bridge: FactorioBridge,
    mission: MissionState,
) -> MissionState:
    return replace(
        mission,
        capability_fingerprint=bridge.capabilities(
            mission.spec.force
        ).fingerprint,
    )


def authoritative_mission(
    bridge: FactorioBridge,
    mission_id: str,
) -> MissionState:
    mission = find_authoritative_mission(bridge, mission_id)
    if mission is None:
        raise RuntimeError(
            f"authoritative mission {mission_id} is missing"
        )
    return mission


def find_authoritative_mission(
    bridge: FactorioBridge,
    mission_id: str,
) -> MissionState | None:
    return next(
        (
            value
            for value in bridge.missions()
            if value.spec.id == mission_id
        ),
        None,
    )


def stage_approved_foreman_mission(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    mission: MissionState,
) -> MissionState:
    staged = bridge.stage_mission(mission)
    if str(staged.get("status", "")) != "awaiting_approval":
        raise RuntimeError(f"foreman mission staging failed: {staged}")
    approved = scenario.remote(
        "factorio_companion_test_helper",
        "approve_mission",
        mission.spec.id,
    )
    if not approved.get("ok"):
        raise RuntimeError(
            f"foreman mission approval failed: {approved}"
        )
    return authoritative_mission(bridge, mission.spec.id)


def compile_foreman_stage(
    engine: MissionCoordinator,
    store: CompanionStateStore,
    mission_id: str,
    expected_stage_id: str,
    artifact_dir: Path,
) -> tuple[MissionState, PlanRevision]:
    mission: MissionState | None = None
    stage: MissionStage | None = None
    for _ in range(4):
        mission = engine.advance_mission(mission_id)
        if mission is None:
            break
        stage = next(
            (
                value
                for value in mission.stages
                if value.id == expected_stage_id
            ),
            None,
        )
        if stage is not None and stage.plan_ids:
            break
        if mission.blocker and mission.status in {
            MissionStatus.BLOCKED,
            MissionStatus.PAUSED_STRATEGY,
        }:
            break
    if mission is None:
        raise RuntimeError(
            f"foreman mission {mission_id} returned no state"
        )
    if mission.blocker and mission.status == MissionStatus.BLOCKED:
        raise RuntimeError(
            f"foreman stage {expected_stage_id} is blocked: "
            f"{mission.blocker}"
        )
    if stage is None:
        raise RuntimeError(
            f"foreman mission has no stage {expected_stage_id}"
        )
    if not stage.plan_ids:
        raise RuntimeError(
            f"foreman stage {expected_stage_id} compiled no plan: "
            f"{mission.blocker or 'no strategy diagnostic was recorded'}"
        )
    plan = load_foreman_stage_plan(
        store,
        mission,
        expected_stage_id,
        artifact_dir,
    )
    return mission, plan


def load_foreman_stage_plan(
    store: CompanionStateStore,
    mission: MissionState,
    expected_stage_id: str,
    artifact_dir: Path,
) -> PlanRevision:
    stage = next(
        (
            value
            for value in mission.stages
            if value.id == expected_stage_id
        ),
        None,
    )
    if stage is None or not stage.plan_ids:
        raise RuntimeError(
            f"foreman stage {expected_stage_id} has no compiled plan"
        )
    plan = next(
        (
            stored
            for plan_id in reversed(stage.plan_ids)
            if (stored := store.load_plan(plan_id)) is not None
        ),
        None,
    )
    if plan is None:
        raise RuntimeError(
            f"foreman stage {expected_stage_id} has no SQLite artifact"
        )
    write_json(
        artifact_dir / f"{plan.plan_id}.json",
        plan.to_dict(),
    )
    return plan


def plan_fits_material_budget(
    plan: PlanRevision,
    mission: MissionState,
) -> bool:
    for item, required in plan.required_items.items():
        budget = int(mission.envelope.material_budget.get(item, 0))
        if budget <= 0:
            return False
        allowed = math.floor(
            budget * (1 + mission.envelope.tolerance) + 1e-6
        )
        consumed = int(mission.consumed_materials.get(item, 0))
        if consumed + int(required) > allowed:
            return False
    return True


def bootstrap_inventory(
    bridge: FactorioBridge,
) -> dict[str, int]:
    state = bridge.bootstrap_status(1, "nauvis", "player")
    if state is None:
        raise RuntimeError("authoritative bootstrap state is missing")
    return dict(state.inventory_ledger.current)


def plan_entity_position(
    plan: PlanRevision,
    entity_name: str,
) -> Position:
    action = next(
        (
            value
            for value in plan.actions
            if value.type == "build"
            and value.payload.get("entity") == entity_name
        ),
        None,
    )
    if action is None:
        raise RuntimeError(
            f"{plan.plan_id} has no {entity_name} build action"
        )
    return Position.from_dict(action.payload.get("position"))


def wait_for_technologies(
    bridge: FactorioBridge,
    names: tuple[str, ...],
    timeout: float,
    *,
    label: str,
) -> None:
    deadline = time.monotonic() + timeout
    last_report = 0.0
    while time.monotonic() < deadline:
        technologies = {
            value.name: value
            for value in bridge.technologies("player")
        }
        missing = [
            name
            for name in names
            if name not in technologies
            or not technologies[name].researched
        ]
        if not missing:
            return
        now = time.monotonic()
        if now - last_report >= 5:
            print(
                f"[{label}] waiting for live technology state: "
                f"{', '.join(missing)}",
                flush=True,
            )
            last_report = now
        time.sleep(0.05)
    raise TimeoutError(
        f"{label} did not complete technologies "
        f"{', '.join(names)} within {timeout:g} seconds"
    )


def technologies_researched(
    bridge: FactorioBridge,
) -> set[str]:
    return {
        value.name
        for value in bridge.technologies("player")
        if value.researched
    }


def load_plan(path: Path) -> PlanRevision | None:
    payload = read_json(path)
    return PlanRevision.from_dict(payload) if payload else None


def observed_radius(sectors: list[Any]) -> int:
    if not sectors:
        return 0
    return min(
        BOOTSTRAP_RADIUS,
        int(
            max(
                max(abs(value.center.x), abs(value.center.y))
                + value.radius
                for value in sectors
            )
        ),
    )


def survey_until_ready(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    mission: MissionState,
    bootstrap_id: str,
    profile_fingerprint: str,
    seed: int,
    artifact_dir: Path,
    timeout: float,
    recovery: dict[str, bool],
) -> tuple[FactorioBridge, dict[str, Any], list[Any], list[Any]]:
    centers = survey_sector_centers()
    for ring in range(5):
        ring_centers = tuple(
            value
            for value in centers
            if int(
                max(abs(value.x), abs(value.y)) / 96
            )
            == ring
        )
        existing = {
            (value.center.x, value.center.y)
            for value in bridge.survey_sectors(
                surface="nauvis",
                force="player",
            )
            if value.status == "complete"
        }
        pending = tuple(
            value
            for value in ring_centers
            if (value.x, value.y) not in existing
        )
        if pending:
            plan = survey_plan(
                mission,
                bootstrap_id,
                pending,
                batch_index=ring + 1,
                world_profile_fingerprint=profile_fingerprint,
                seed=seed,
            )
            stage_plan(bridge, plan, artifact_dir)
            bridge = drive_plan(
                scenario,
                bridge,
                plan,
                timeout,
                bootstrap_id=bootstrap_id,
                recovery=recovery,
                exercise_restarts=False,
            )
        sectors = bridge.survey_sectors(
            surface="nauvis",
            force="player",
        )
        patches = bridge.resource_patches(
            surface="nauvis",
            force="player",
        )
        if survey_requirements_met(sectors, patches):
            radius = observed_radius(sectors)
            context = bridge.site_context(
                "nauvis",
                "player",
                {"x": 0, "y": 0},
                radius,
                resource_sample_limit=512,
            )
            try:
                candidate = select_bootstrap_site(context, patches)
                if ring < 4 and not site_reaches_water(candidate):
                    # No district sits beside a usable shoreline yet, so the
                    # starter steam block would have nowhere to go.
                    continue
            except FreshBootstrapError:
                # The surveyed area holds every resource but no buildable
                # district (for example ore fields ringing the spawn). Walk
                # the next ring instead of failing on a legal map.
                if ring < 4:
                    continue
                raise
            return bridge, context, sectors, patches
    raise RuntimeError(
        "physical survey reached the 384-tile mission boundary without "
        "finding iron, copper, coal, stone, and water"
    )


def planning_context(
    bridge: FactorioBridge,
    observed: dict[str, Any],
    center: Position,
    *,
    radius: int = 96,
) -> dict[str, Any]:
    local = bridge.site_context(
        "nauvis",
        "player",
        center.to_dict(),
        radius,
        resource_sample_limit=512,
    )
    patches_by_name: dict[str, list[dict[str, Any]]] = {}
    for patch in sorted(
        bridge.resource_patches(
            surface="nauvis",
            force="player",
        ),
        key=lambda value: (value.resource, value.id),
    ):
        patches_by_name.setdefault(patch.resource, []).append(
            patch.to_dict()
        )
    return {
        **observed,
        "center": center.to_dict(),
        "radius": radius,
        "resource_patches_by_name": patches_by_name,
        "blockers": local.get("blockers", []),
        "blockers_total": local.get("blockers_total", 0),
        "blockers_truncated": local.get("blockers_truncated", False),
        "water_rows": observed.get("water_rows", []),
        "water_samples": observed.get("water_samples", []),
        "offshore_pump_placements": observed.get(
            "offshore_pump_placements",
            [],
        ),
    }


def plan_context_radius(
    plan: PlanRevision,
    center: Position,
) -> int:
    positions = [
        Position.from_dict(preview.get("position"))
        for preview in plan.entity_previews
        if preview.get("position")
    ]
    if not positions:
        return 96
    extent = max(
        max(
            abs(position.x - center.x),
            abs(position.y - center.y),
        )
        for position in positions
    )
    return min(
        BOOTSTRAP_RADIUS,
        max(96, int(math.ceil(extent + 8))),
    )


def compile_domain_plan(
    bridge: FactorioBridge,
    mission: MissionState,
    stage: MissionStage,
    site_center: Position,
    site_bounds: dict[str, float],
    catalog: PrototypeCatalog,
    *,
    domain: str,
    rates: dict[str, float],
    preferred_resource_patch_ids: tuple[str, ...] = (),
) -> PlanRevision:
    capabilities = bridge.capabilities("player")
    context = bridge.site_context(
        "nauvis",
        "player",
        site_center.to_dict(),
        BOOTSTRAP_RADIUS,
        resource_sample_limit=512,
    )
    patches_by_name: dict[str, list[dict[str, Any]]] = {}
    for patch in sorted(
        bridge.resource_patches(
            surface="nauvis",
            force="player",
        ),
        key=lambda value: (value.resource, value.id),
    ):
        patches_by_name.setdefault(patch.resource, []).append(
            patch.to_dict()
        )
    context["resource_patches_by_name"] = patches_by_name
    snapshot = WorldSnapshot(
        tick=int(bridge.ping()["tick"]),
        players=[
            PlayerSnapshot(
                1,
                "fresh-bootstrap-owner",
                "player",
                "nauvis",
                site_center,
            )
        ],
        surfaces=["nauvis"],
        input_endpoints=[
            value.to_dict()
            for value in bridge.inputs("player", "nauvis", 1)
        ],
        fluid_endpoints=[
            value.to_dict()
            for value in bridge.fluid_inputs("player", "nauvis", 1)
        ],
        site_context=context,
    )
    configured_stage = replace(
        stage,
        verification={
            "domain": domain,
            "output_rates": dict(rates),
        },
    )
    planning_bounds = dict(site_bounds)
    if domain == "smelting":
        # The original 96x96 site contains bootstrap power and the depot.
        # Expose one adjacent production district so the compact smelting
        # template can route around permanent mining infrastructure.
        planning_bounds = {
            "left": float(site_bounds["left"]) - 16,
            "top": float(site_bounds["top"]) - 32,
            "right": float(site_bounds["right"]) + 96,
            "bottom": float(site_bounds["bottom"]) + 32,
        }
    local_mission = replace(
        mission,
        spec=replace(
            mission.spec,
            constraints={
                **mission.spec.constraints,
                "planning_center": site_center.to_dict(),
                "planning_bounds": planning_bounds,
            },
        ),
    )
    sketch = PlanSketch(
        f"fresh-{domain}",
        mission.spec.id,
        stage.id,
        configured_stage.objective,
        ("nauvis",),
        zones=mission.envelope.expansion_zones,
        strategy_preferences={
            "domain": domain,
            "output_chest": "wooden-chest",
            "allow_natural_obstacle_clearing": domain == "smelting",
            "source_aligned_rows": domain == "smelting",
            "compact_direct_outputs": False,
            "local_output_buffers": domain == "mining",
            "preferred_resource_patch_ids": (
                list(preferred_resource_patch_ids)
                if domain == "mining"
                else []
            ),
        },
        acceptance_metrics=dict(rates),
        capability_fingerprint=capabilities.fingerprint,
    )
    planner = (
        MiningCapabilityPlanner(
            local_mission,
            configured_stage,
            snapshot,
            catalog,
        )
        if domain == "mining"
        else SmeltingCapabilityPlanner(
            local_mission,
            configured_stage,
            snapshot,
            catalog,
        )
    )
    supported, reasons = planner.supports(sketch, capabilities)
    if not supported:
        raise RuntimeError(
            f"{domain} capability is blocked: {'; '.join(reasons)}"
        )
    plan = planner.compile(sketch, capabilities)
    suffix = "mining" if domain == "mining" else "smelting"
    return replace(
        plan,
        plan_id=f"{plan.plan_id}-{suffix}",
        goal=replace(
            plan.goal,
            id=f"{plan.goal.id}-{suffix}",
            created_event_id=(
                900_000_001 if domain == "mining" else 900_000_002
            ),
        ),
    )


def supply_deficits(
    bridge: FactorioBridge,
    plan: PlanRevision,
) -> dict[str, int]:
    supplies = bridge.snapshot().supply_chests.get("player", [])
    available: dict[str, int] = {}
    for chest in supplies:
        for item, count in (chest.get("inventory") or {}).items():
            available[str(item)] = available.get(str(item), 0) + int(count)
    return {
        item: count - available.get(item, 0)
        for item, count in plan.required_items.items()
        if available.get(item, 0) < count
    }


def assert_supply_covers(
    bridge: FactorioBridge,
    plan: PlanRevision,
) -> None:
    missing = supply_deficits(bridge, plan)
    if missing:
        raise RuntimeError(
            "starter depot stock is below the deterministic domain quote: "
            f"{missing}"
        )


def replenish_domain_supply(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    mission: MissionState,
    bootstrap_id: str,
    site: BootstrapSite,
    observed_context: dict[str, Any],
    catalog: PrototypeCatalog,
    furnace_positions: tuple[Position, ...],
    plan: PlanRevision,
    artifact_dir: Path,
    profile_fingerprint: str,
    seed: int,
    timeout: float,
    recovery: dict[str, Any],
    *,
    domain: str,
    stage_suffix: str = "plates",
) -> FactorioBridge:
    missing = supply_deficits(bridge, plan)
    bootstrap = bridge.bootstrap_status(1, "nauvis", "player")
    if bootstrap is None or not bootstrap.depot:
        raise RuntimeError(
            f"{domain} replenishment has no authoritative depot"
        )
    depot_position = Position.from_dict(
        bootstrap.depot.get("position")
    )
    context = planning_context(
        bridge,
        observed_context,
        site.center,
        radius=plan_context_radius(plan, site.center),
    )
    material_sources = tuple(
        {
            "id": endpoint.id,
            "item": endpoint.item,
            "entity": "wooden-chest",
            "position": endpoint.position.to_dict(),
            "rate_per_minute": endpoint.rate_per_minute,
            "unit_number": endpoint.unit_number,
        }
        for endpoint in bridge.inputs("player", "nauvis", 1)
        if endpoint.id.startswith("fc-mission-input-")
    )
    replenishment_inventory = bootstrap_inventory(bridge)
    replenishment_fingerprint = hashlib.sha256(
        json.dumps(
            {
                "construction_revision_hash": plan.revision_hash,
                "inventory": replenishment_inventory,
                "missing": missing,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:12]
    stock, projection = inventory_preparation_plan(
        mission,
        bootstrap_id,
        replenishment_inventory,
        site,
        context,
        catalog,
        stage_suffix=stage_suffix,
        plan_suffix=(
            f"{domain}-replenishment-v3-"
            f"{plan.revision_hash[:12]}-"
            f"{replenishment_fingerprint}"
        ),
        targets=missing,
        furnace_positions=furnace_positions,
        clear_plan=plan,
        material_sources=material_sources,
        terminal_transfers=(
            {
                "description": (
                    f"Atomically replenish the approved {domain} "
                    "construction deficit."
                ),
                "destination_entity": str(
                    bootstrap.depot.get("entity", "wooden-chest")
                ),
                "destination_position": depot_position.to_dict(),
                "destination_inventory": "chest",
                "items": missing,
            },
        )
        if missing
        else (),
        world_profile_fingerprint=profile_fingerprint,
        seed=seed,
        title=f"Physical {domain} construction replenishment",
        summary=(
            "Gather and hand-craft the exact live depot deficit from "
            "the deterministic domain quote."
        ),
    )
    write_json(
        artifact_dir / f"{domain}-replenishment-projection.json",
        projection.to_dict(),
    )
    if not stock.actions:
        assert_supply_covers(bridge, plan)
        return bridge
    stage_plan(bridge, stock, artifact_dir)
    bridge = drive_plan(
        scenario,
        bridge,
        stock,
        timeout,
        bootstrap_id=bootstrap_id,
        recovery=recovery,
        exercise_restarts=False,
    )
    assert_supply_covers(bridge, plan)
    return bridge


def read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _json_default(value: object) -> object:
    """Observations arrive as frozen mappings that plain ``json`` rejects."""

    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _plain(value: object) -> dict[str, Any]:
    return json.loads(json.dumps(value or {}, default=_json_default))


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, default=_json_default) + "\n",
        encoding="utf-8",
    )


def wait_for_joined_owner(
    bridge: FactorioBridge,
    timeout: float,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(
            value.index == 1
            for value in bridge.snapshot().players
        ):
            return
        print(
            "Waiting for player 1 to join 127.0.0.1:34197 "
            "for the inventory-handoff audit.",
            flush=True,
        )
        time.sleep(5)
    raise TimeoutError("joined-player audit owner did not connect")


def assert_power_gate(
    bridge: FactorioBridge,
    site: BootstrapSite,
    *,
    expected_engine_count: int = 2,
    settle_timeout_seconds: float = 30.0,
    poll_interval_seconds: float = 0.25,
) -> dict[str, Any]:
    context = bridge.site_context(
        "nauvis",
        "player",
        site.center.to_dict(),
        96,
    )
    engines = [
        value
        for value in context.get("power_producers", [])
        if str(value.get("name", "")) == "steam-engine"
    ]
    network_ids = {
        int(value.get("electric_network_id") or 0)
        for value in engines
    }
    if (
        len(engines) != expected_engine_count
        or len(network_ids) != 1
        or 0 in network_ids
    ):
        raise RuntimeError(
            "compact power gate requires "
            f"{expected_engine_count} steam engines on one live "
            f"electric network; engines={engines}"
        )
    capacity_watts = len(engines) * 900_000
    deadline = time.monotonic() + max(0.0, settle_timeout_seconds)
    while True:
        observation = bridge.observe(
            "power",
            player_index=1,
            force="player",
            surface="nauvis",
            radius=192,
        )
        # Observations are frozen all the way down; the evidence is saved
        # and printed as JSON, so it has to be plain values.
        status = _plain(observation.data.get("machine_status"))
        power = _plain(observation.data.get("power"))
        no_power = int(status.get("no_power", 0))
        low_power = int(status.get("low_power", 0))
        generated_watts = float(power.get("generated_watts", 0))
        reserve_ratio = max(
            0.0,
            (capacity_watts - generated_watts) / capacity_watts,
        )
        if not no_power and not low_power and reserve_ratio + 1e-9 >= 0.20:
            power["capacity_watts"] = capacity_watts
            power["reserve_ratio"] = reserve_ratio
            return {
                "steam_engine_count": len(engines),
                "electric_network_id": next(iter(network_ids)),
                "machine_status": status,
                "power": power,
            }
        if time.monotonic() >= deadline:
            raise RuntimeError(
                "compact power gate did not stabilize: "
                f"no_power={no_power}, low_power={low_power}, "
                f"reserve={reserve_ratio:.3f}"
            )
        time.sleep(max(0.0, poll_interval_seconds))


def final_result(
    bridge: FactorioBridge,
    progress: dict[str, Any],
    mission: MissionState,
    site: dict[str, Any],
    recovery: dict[str, bool],
    stop_after: str,
) -> dict[str, Any]:
    bootstrap = bridge.bootstrap_status(1, "nauvis", "player")
    bootstrap_mission_id = str(
        progress.get("bootstrap_mission_id")
        or (progress.get("mission") or {}).get("id", "")
    )
    mission_ids = {
        value
        for value in (bootstrap_mission_id, mission.spec.id)
        if value
    }
    bootstrap_mission = (
        next(
            (
                value
                for value in bridge.missions()
                if value.spec.id == bootstrap_mission_id
            ),
            None,
        )
        if bootstrap_mission_id
        else mission
    )
    executions = [
        value
        for value in bridge.executions()
        if value.mission_id in mission_ids
    ]
    rates: dict[str, float] = {}
    contributing_workers: set[str] = set()
    for execution in executions:
        rates.update(dict(execution.measured_rates))
        for package in execution.packages:
            workers = list(package.worker_history)
            assigned_worker = package.assigned_worker
            if assigned_worker:
                workers.append(assigned_worker)
            contributing_workers.update(workers)
    plate_rate_ok = stop_after not in {
        "plates",
        "red-science",
    } or all(
            rates.get(item, 0) + 0.01 >= minimum
            for item, minimum in {
                "iron-plate": 54,
                "copper-plate": 27,
                "coal": 27,
                "stone": 13.5,
            }.items()
        )
    science_rate_ok = (
        stop_after != "red-science"
        or rates.get("automation-science-pack", 0) + 0.01 >= 54
    )
    completed = stop_after not in {
        "plates",
        "red-science",
    } or (
        bootstrap is not None
        and bootstrap.status == "complete"
        and bootstrap_mission is not None
        and bootstrap_mission.status == MissionStatus.COMPLETE
        and mission.status == "complete"
    )
    power_reserve = float(
        (
            (progress.get("power_gate") or {}).get("power") or {}
        ).get("reserve_ratio", 0)
    )
    power_ok = stop_after not in {
        "plates",
        "red-science",
    } or power_reserve + 1e-9 >= 0.20
    researched = (
        technologies_researched(bridge)
        if stop_after == "red-science"
        else set()
    )
    research_ok = (
        stop_after != "red-science"
        or "logistics" in researched
    )
    return {
        "ok": (
            plate_rate_ok
            and science_rate_ok
            and completed
            and power_ok
            and research_ok
        ),
        "acceptance_scope": f"fresh-world-{stop_after}",
        "run_id": progress["run_id"],
        "seed": progress["seed"],
        "phase": stop_after,
        "mission_id": mission.spec.id,
        "bootstrap_mission_id": bootstrap_mission_id,
        "mission_envelope_hash": mission.envelope.envelope_hash,
        "bootstrap_id": bootstrap.id if bootstrap else "",
        "bootstrap_status": bootstrap.status if bootstrap else "",
        "mission_status": mission.status,
        "starting_inventory": (
            bootstrap.initial_inventory if bootstrap else {}
        ),
        "selected_site": site,
        "depot": bootstrap.depot if bootstrap else {},
        "worker_ids": list(bootstrap.worker_ids) if bootstrap else [],
        "contributing_workers": sorted(contributing_workers),
        "measured_rates": rates,
        "researched_technologies": sorted(researched),
        "power_gate": dict(progress.get("power_gate") or {}),
        "recovery": dict(recovery),
        "fixture_world_mutation": False,
        "enemy_bases_enabled": False,
        "spectator": {
            "enabled": bool(progress.get("spectator")),
            "address": "127.0.0.1:34197",
            "speed": progress["speed"],
        },
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    artifact_dir, identifier, resuming = resolve_artifact_dir(args)
    scenario = fresh_scenario(args, artifact_dir, identifier)
    bridge: FactorioBridge | None = None
    store: CompanionStateStore | None = None
    progress = read_json(artifact_dir / "progress.json")
    campaign_target = str(
        progress.get("campaign_target", args.stop_after)
    )
    if campaign_target not in PHASES:
        raise RuntimeError(
            f"stored campaign target is invalid: {campaign_target}"
        )
    args.stop_after = campaign_target
    extended_foreman = campaign_target == "red-science"
    mining_rates = (
        FOREMAN_MINING_RATES if extended_foreman else MINING_RATES
    )
    plate_rates = (
        FOREMAN_PLATE_RATES if extended_foreman else PLATE_RATES
    )
    clear_wrecks = bool(
        args.clear_wrecks or progress.get("clear_wrecks", False)
    )
    recovery = dict(
        progress.get(
            "recovery",
            {"service_restart": False, "save_reload": False},
        )
    )
    try:
        if resuming:
            if args.resume_from is not None:
                save_name = f"{identifier}-{args.resume_from}"
                progress["phase"] = args.resume_from
                progress["save_name"] = save_name
            else:
                save_name = str(progress.get("save_name", ""))
            save = scenario.saves / f"{save_name}.zip"
            if not save.is_file():
                raise RuntimeError(
                    f"resume checkpoint save is missing: {save}"
                )
            refresh_resume_mods(scenario)
            scenario.start(
                resume_working_copy(
                    scenario,
                    save,
                    identifier,
                )
            )
        else:
            scenario.prepare()
            save = scenario.create_save(f"{identifier}-fresh")
            scenario.start(save)
        watch = scenario.remote(
            "factorio_companion_test_helper",
            "watch",
            {"speed": args.speed},
        )
        if not watch.get("ok"):
            raise RuntimeError(f"spectator setup failed: {watch}")
        bridge = scenario.bridge()
        store = CompanionStateStore(
            scenario.artifact_dir / "fresh-campaign.sqlite3"
        )
        if not resuming:
            pristine = assert_pristine_world(
                scenario,
                bridge,
                args.seed,
            )
            capabilities = bridge.capabilities("player")
            profile = bridge.world_profile("nauvis", "player")
            mission = bootstrap_mission(
                identifier,
                capabilities.fingerprint,
                steam_blocks=2 if extended_foreman else 1,
            )
            staged = bridge.stage_mission(mission)
            if str(staged.get("status", "")) != "awaiting_approval":
                raise RuntimeError(f"mission staging failed: {staged}")
            approved = scenario.remote(
                "factorio_companion_test_helper",
                "approve_mission",
                mission.spec.id,
            )
            if not approved.get("ok"):
                raise RuntimeError(
                    f"bootstrap mission approval failed: {approved}"
                )
            if args.joined_audit:
                wait_for_joined_owner(bridge, args.timeout)
            bootstrap = bridge.bootstrap_start(
                1,
                "nauvis",
                "player",
                mission.spec.id,
                mission.envelope.envelope_hash,
                origin={"x": 0, "y": 0},
                clear_wrecks=clear_wrecks,
            )
            progress = {
                "run_id": identifier,
                "seed": args.seed,
                "speed": args.speed,
                "phase": "start",
                "campaign_target": campaign_target,
                "bootstrap_mission_id": mission.spec.id,
                "mission": mission.to_dict(),
                "profile": profile.to_dict(),
                "pristine": pristine,
                "bootstrap_id": bootstrap.id,
                "planner_workers": args.planner_workers,
                "clear_wrecks": clear_wrecks,
                "spectator": bool(
                    args.watch or args.open_client or args.joined_audit
                ),
                "recovery": recovery,
                "created_at": datetime.now(UTC).isoformat(),
            }
            write_json(artifact_dir / "progress.json", progress)
            write_json(
                artifact_dir / "world-profile.json",
                profile.to_dict(),
            )
        else:
            stored_mission = MissionState.from_dict(progress["mission"])
            mission = authoritative_mission(
                bridge,
                stored_mission.spec.id,
            )
            progress["mission"] = mission.to_dict()
            profile = bridge.world_profile("nauvis", "player")
            bootstrap = bridge.bootstrap_status(1, "nauvis", "player")
            if bootstrap is None:
                raise RuntimeError(
                    "resume save has no authoritative bootstrap state"
                )
            if clear_wrecks and not bootstrap.clear_wrecks:
                bootstrap = bridge.bootstrap_start(
                    1,
                    "nauvis",
                    "player",
                    mission.spec.id,
                    mission.envelope.envelope_hash,
                    origin=bootstrap.origin.to_dict(),
                    clear_wrecks=True,
                )
            clear_wrecks = bool(
                clear_wrecks or bootstrap.clear_wrecks
            )
            progress["clear_wrecks"] = clear_wrecks

        expected_engine_count = (
            int(mission.spec.constraints.get("steam_blocks", 1)) * 2
        )
        if extended_foreman and expected_engine_count != 4:
            raise RuntimeError(
                "red-science acceptance requires the extended "
                "four-engine bootstrap checkpoint"
            )

        completed_phase = str(progress.get("phase", "start"))
        phase_index = (
            CHECKPOINT_PHASES.index(completed_phase)
            if completed_phase in CHECKPOINT_PHASES
            else -1
        )
        site_data = dict(progress.get("selected_site") or {})
        observed_context: dict[str, Any]
        patches: list[Any]
        if phase_index < 0:
            bridge, observed_context, sectors, patches = survey_until_ready(
                scenario,
                bridge,
                mission,
                bootstrap.id,
                profile.profile_fingerprint,
                args.seed,
                artifact_dir,
                args.timeout,
                recovery,
            )
            site = select_bootstrap_site(observed_context, patches)
            site_data = site.to_dict()
            write_json(
                artifact_dir / "survey.json",
                {
                    "sectors": [value.to_dict() for value in sectors],
                    "patches": [value.to_dict() for value in patches],
                    "observed_radius": observed_radius(sectors),
                    "selected_site": site_data,
                },
            )
            advance_mission_stage(bridge, mission.spec.id)
            progress["selected_site"] = site_data
            progress["recovery"] = recovery
            checkpoint(scenario, bridge, store, progress, "survey")
            phase_index = 0
        else:
            survey_artifact = read_json(artifact_dir / "survey.json")
            observed_context = bridge.site_context(
                "nauvis",
                "player",
                {"x": 0, "y": 0},
                int(survey_artifact.get("observed_radius", 192)),
                resource_sample_limit=512,
            )
            patches = bridge.resource_patches(
                surface="nauvis",
                force="player",
            )
            site = BootstrapSite(
                Position.from_dict(site_data.get("center")),
                {
                    str(name): float(value)
                    for name, value in (
                        site_data.get("bounds") or {}
                    ).items()
                },
                dict(site_data.get("offshore_pump") or {}),
                tuple(
                    str(value)
                    for value in site_data.get(
                        "resource_patch_ids",
                        [],
                    )
                ),
                tuple(site_data.get("score") or ()),
            )

        if args.stop_after == "survey":
            result = final_result(
                bridge,
                progress,
                mission,
                site_data,
                recovery,
                "survey",
            )
            write_json(artifact_dir / "result.json", result)
            print(json.dumps(result, indent=2, sort_keys=True))
            return hold_if_watching(args, scenario)

        if phase_index < CHECKPOINT_PHASES.index("starter"):
            catalog = PrototypeCatalog.from_dict(
                bridge.prototype_catalog("player", page_size=200)
            )
            context = planning_context(
                bridge,
                observed_context,
                site.center,
            )
            mission = with_live_capabilities(bridge, mission)
            starter, projection = starter_plan(
                mission,
                bootstrap.id,
                bootstrap_inventory(bridge),
                site,
                context,
                catalog,
                world_profile_fingerprint=profile.profile_fingerprint,
                seed=args.seed,
            )
            furnaces = temporary_furnace_positions(starter)
            progress["temporary_furnaces"] = [
                value.to_dict() for value in furnaces
            ]
            write_json(
                artifact_dir / "starter-inventory-projection.json",
                projection.to_dict(),
            )
            stage_plan(bridge, starter, artifact_dir)
            bridge = drive_plan(
                scenario,
                bridge,
                starter,
                args.timeout,
                bootstrap_id=bootstrap.id,
                recovery=recovery,
                exercise_restarts=not args.skip_restarts,
            )
            wait_for_technologies(
                bridge,
                STARTER_TRIGGER_TECHNOLOGIES,
                args.timeout,
                label="starter technology triggers",
            )
            advance_mission_stage(bridge, mission.spec.id)
            progress["recovery"] = recovery
            checkpoint(scenario, bridge, store, progress, "starter")
            phase_index = CHECKPOINT_PHASES.index("starter")

        if args.stop_after == "starter":
            result = final_result(
                bridge,
                progress,
                mission,
                site_data,
                recovery,
                "starter",
            )
            write_json(artifact_dir / "result.json", result)
            print(json.dumps(result, indent=2, sort_keys=True))
            return hold_if_watching(args, scenario)

        furnace_positions = tuple(
            Position.from_dict(value)
            for value in progress.get("temporary_furnaces", [])
        )
        if len(furnace_positions) != 8:
            raise RuntimeError(
                "starter checkpoint does not contain eight persisted "
                "temporary furnace positions"
            )
        power_path = artifact_dir / "power-plan.json"
        power = load_plan(power_path)
        if (
            power is not None
            and phase_index < CHECKPOINT_PHASES.index("power")
            and (
            power.layout_contract is None
            or power.layout_contract.template_manifest_hash
            != GeometryTemplateRegistry.load_default().manifest_hash
            or (
                expected_engine_count == 4
                and power.mission_quote.get("construction_order")
                != "shoreline-first-v4"
            )
            )
        ):
            power = None
        if power is None:
            catalog = PrototypeCatalog.from_dict(
                bridge.prototype_catalog("player", page_size=200)
            )
            context = planning_context(
                bridge,
                observed_context,
                site.center,
            )
            mission = with_live_capabilities(bridge, mission)
            power = compile_power_layout(
                mission,
                bootstrap.id,
                site,
                context,
                catalog,
                world_profile_fingerprint=profile.profile_fingerprint,
                seed=args.seed,
                depot_stock={},
                include_lab=True,
                clear_wrecks=clear_wrecks,
                steam_blocks=expected_engine_count // 2,
            )
            write_json(power_path, power.to_dict())
            write_json(
                artifact_dir / "selected-blueprint.json",
                {
                    "layout_contract": power.layout_contract.to_dict(),
                    "required_items": dict(power.required_items),
                },
            )

        if phase_index < CHECKPOINT_PHASES.index("power-stock"):
            catalog = PrototypeCatalog.from_dict(
                bridge.prototype_catalog("player", page_size=200)
            )
            context = planning_context(
                bridge,
                observed_context,
                site.center,
            )
            mission = with_live_capabilities(bridge, mission)
            power_targets = bootstrap_worker_supply_targets(power)
            current_inventory = bootstrap_inventory(bridge)
            if (
                "automation-science-pack"
                not in technologies_researched(bridge)
            ):
                power_targets["lab"] = max(
                    power_targets.get("lab", 0),
                    current_inventory.get("lab", 0) + 1,
                )
            power_stock, projection = inventory_preparation_plan(
                mission,
                bootstrap.id,
                current_inventory,
                site,
                context,
                catalog,
                stage_suffix="power",
                plan_suffix=(
                    f"power-stock-{power.revision_hash[:12]}"
                ),
                targets=power_targets,
                furnace_positions=furnace_positions,
                clear_plan=power,
                clear_wrecks=clear_wrecks,
                world_profile_fingerprint=profile.profile_fingerprint,
                seed=args.seed,
                title="Physical compact-power construction stock",
                summary=(
                    "Reuse the temporary furnace bank to craft the exact "
                    "steam, lab, and starter-depot construction stock."
                ),
            )
            write_json(
                artifact_dir / "power-inventory-projection.json",
                projection.to_dict(),
            )
            if power_stock.actions:
                stage_plan(bridge, power_stock, artifact_dir)
                bridge = drive_plan(
                    scenario,
                    bridge,
                    power_stock,
                    args.timeout,
                    bootstrap_id=bootstrap.id,
                    recovery=recovery,
                    exercise_restarts=False,
                )
            wait_for_technologies(
                bridge,
                ("automation-science-pack",),
                args.timeout,
                label="lab crafting trigger",
            )
            progress["recovery"] = recovery
            checkpoint(
                scenario,
                bridge,
                store,
                progress,
                "power-stock",
            )
            phase_index = CHECKPOINT_PHASES.index("power-stock")

        if phase_index < CHECKPOINT_PHASES.index("power"):
            stage_plan(bridge, power, artifact_dir)
            bridge = drive_plan(
                scenario,
                bridge,
                power,
                args.timeout,
                bootstrap_id=bootstrap.id,
                recovery=recovery,
                exercise_restarts=not args.skip_restarts,
            )
            progress["power_gate"] = assert_power_gate(
                bridge,
                site,
                expected_engine_count=expected_engine_count,
            )
            advance_mission_stage(bridge, mission.spec.id)
            progress["recovery"] = recovery
            checkpoint(scenario, bridge, store, progress, "power")
            phase_index = CHECKPOINT_PHASES.index("power")

        progress["power_gate"] = assert_power_gate(
            bridge,
            site,
            expected_engine_count=expected_engine_count,
        )
        if args.stop_after == "power":
            result = final_result(
                bridge,
                progress,
                mission,
                site_data,
                recovery,
                "power",
            )
            write_json(artifact_dir / "result.json", result)
            print(json.dumps(result, indent=2, sort_keys=True))
            return hold_if_watching(args, scenario)

        if phase_index < CHECKPOINT_PHASES.index("research"):
            catalog = PrototypeCatalog.from_dict(
                bridge.prototype_catalog("player", page_size=200)
            )
            context = planning_context(
                bridge,
                observed_context,
                site.center,
            )
            mission = with_live_capabilities(bridge, mission)
            lab_position = plan_entity_position(power, "lab")
            science_stock, projection = inventory_preparation_plan(
                mission,
                bootstrap.id,
                bootstrap_inventory(bridge),
                site,
                context,
                catalog,
                stage_suffix="research",
                plan_suffix="research-science",
                targets={"automation-science-pack": 35},
                furnace_positions=furnace_positions,
                terminal_transfers=(
                    {
                        "description": (
                            "Load the exact mission science bill into "
                            "the powered bootstrap lab."
                        ),
                        "destination_entity": "lab",
                        "destination_position": lab_position.to_dict(),
                        "destination_inventory": "lab-input",
                        "items": {"automation-science-pack": 35},
                    },
                ),
                world_profile_fingerprint=profile.profile_fingerprint,
                seed=args.seed,
                title="Physical bootstrap research science",
                summary=(
                    "Craft and load the exact red-science bill needed "
                    "for legal automation and electric-mining research."
                ),
            )
            write_json(
                artifact_dir / "research-inventory-projection.json",
                projection.to_dict(),
            )
            if science_stock.actions:
                stage_plan(bridge, science_stock, artifact_dir)
                bridge = drive_plan(
                    scenario,
                    bridge,
                    science_stock,
                    args.timeout,
                    bootstrap_id=bootstrap.id,
                    recovery=recovery,
                    exercise_restarts=False,
                )
            capabilities = bridge.capabilities("player")
            research = TechnologyGraph(
                bridge.technologies("player")
            ).make_research_plan(
                mission.spec.id,
                MISSION_RESEARCH_TECHNOLOGIES,
                capabilities.fingerprint,
            )
            required_science = int(
                research.science_requirements.get(
                    "automation-science-pack",
                    0,
                )
            )
            if required_science != 35:
                raise RuntimeError(
                    "live research closure changed: expected 35 "
                    f"automation science packs, got {required_science}"
                )
            write_json(
                artifact_dir / "research-plan.json",
                research.to_dict(),
            )
            queued = bridge.queue_research(
                mission.spec.id,
                next(
                    value.id
                    for value in mission.stages
                    if value.id.endswith("-research")
                ),
                research,
                capabilities.fingerprint,
            )
            if str(queued.get("status", "")) not in {
                "queued",
                "already_researched",
            }:
                raise RuntimeError(
                    f"mission research queue was rejected: {queued}"
                )
            wait_for_technologies(
                bridge,
                MISSION_RESEARCH_TECHNOLOGIES,
                args.timeout,
                label="mission research",
            )
            advance_mission_stage(bridge, mission.spec.id)
            progress["recovery"] = recovery
            checkpoint(scenario, bridge, store, progress, "research")
            phase_index = CHECKPOINT_PHASES.index("research")

        if phase_index < CHECKPOINT_PHASES.index("supply"):
            catalog = PrototypeCatalog.from_dict(
                bridge.prototype_catalog("player", page_size=200)
            )
            context = planning_context(
                bridge,
                observed_context,
                site.center,
            )
            mission = with_live_capabilities(bridge, mission)
            bootstrap = bridge.bootstrap_status(
                1,
                "nauvis",
                "player",
            )
            if bootstrap is None or not bootstrap.depot:
                raise RuntimeError(
                    "power checkpoint has no authoritative starter depot"
                )
            depot_position = Position.from_dict(
                bootstrap.depot.get("position")
            )
            plates_stage = next(
                value
                for value in mission.stages
                if value.id.endswith("-plates")
            )
            mining_path = artifact_dir / "mining-plan.json"
            mining = compile_domain_plan(
                bridge,
                mission,
                plates_stage,
                Position.from_dict(site_data["center"]),
                dict(site_data["bounds"]),
                catalog,
                domain="mining",
                rates=mining_rates,
                preferred_resource_patch_ids=tuple(
                    str(value)
                    for value in site_data.get(
                        "resource_patch_ids",
                        (),
                    )
                ),
            )
            write_json(mining_path, mining.to_dict())
            mining_stock = dict(mining.required_items)
            supply_stock, projection = inventory_preparation_plan(
                mission,
                bootstrap.id,
                bootstrap_inventory(bridge),
                site,
                context,
                catalog,
                stage_suffix="supply",
                plan_suffix="supply-stock",
                targets=mining_stock,
                furnace_positions=furnace_positions,
                terminal_transfers=(
                    {
                        "description": (
                            "Atomically stock the registered construction "
                            "depot from physical worker inventory."
                        ),
                        "destination_entity": str(
                            bootstrap.depot.get(
                                "entity",
                                "wooden-chest",
                            )
                        ),
                        "destination_position": depot_position.to_dict(),
                        "destination_inventory": "chest",
                        "items": mining_stock,
                    },
                ),
                world_profile_fingerprint=profile.profile_fingerprint,
                seed=args.seed,
                title="Post-unlock construction supply",
                summary=(
                    "Use the live unlocked catalog to craft and stock the "
                    "exact deterministic local-buffer mining manifest."
                ),
            )
            write_json(
                artifact_dir / "supply-inventory-projection.json",
                projection.to_dict(),
            )
            if supply_stock.actions:
                stage_plan(bridge, supply_stock, artifact_dir)
                bridge = drive_plan(
                    scenario,
                    bridge,
                    supply_stock,
                    args.timeout,
                    bootstrap_id=bootstrap.id,
                    recovery=recovery,
                    exercise_restarts=False,
                )
            advance_mission_stage(bridge, mission.spec.id)
            progress["recovery"] = recovery
            checkpoint(scenario, bridge, store, progress, "supply")
            phase_index = CHECKPOINT_PHASES.index("supply")

        if phase_index < CHECKPOINT_PHASES.index("fuel"):
            catalog = PrototypeCatalog.from_dict(
                bridge.prototype_catalog("player", page_size=200)
            )
            context = planning_context(
                bridge,
                observed_context,
                site.center,
            )
            mission = with_live_capabilities(bridge, mission)
            if not power_plan_has_fuel_buffer(power):
                fuel_buffer = compile_power_fuel_buffer(
                    mission,
                    bootstrap.id,
                    power,
                    site,
                    context,
                    catalog,
                    world_profile_fingerprint=(
                        profile.profile_fingerprint
                    ),
                    seed=args.seed,
                )
                write_json(
                    artifact_dir / "power-fuel-buffer-plan.json",
                    fuel_buffer.to_dict(),
                )
                fuel_stock, projection = inventory_preparation_plan(
                    mission,
                    bootstrap.id,
                    bootstrap_inventory(bridge),
                    site,
                    context,
                    catalog,
                    stage_suffix="plates",
                    plan_suffix="power-fuel-buffer-stock",
                    targets=bootstrap_worker_supply_targets(
                        fuel_buffer
                    ),
                    furnace_positions=furnace_positions,
                    clear_plan=fuel_buffer,
                    world_profile_fingerprint=(
                        profile.profile_fingerprint
                    ),
                    seed=args.seed,
                    title="Persistent steam-fuel reserve stock",
                    summary=(
                        "Physically gather and craft the exact stock "
                        "for the stored power plan's fuel-buffer retrofit."
                    ),
                )
                write_json(
                    artifact_dir
                    / "power-fuel-buffer-inventory-projection.json",
                    projection.to_dict(),
                )
                if fuel_stock.actions:
                    stage_plan(bridge, fuel_stock, artifact_dir)
                    bridge = drive_plan(
                        scenario,
                        bridge,
                        fuel_stock,
                        args.timeout,
                        bootstrap_id=bootstrap.id,
                        recovery=recovery,
                        exercise_restarts=False,
                    )
                stage_plan(bridge, fuel_buffer, artifact_dir)
                bridge = drive_plan(
                    scenario,
                    bridge,
                    fuel_buffer,
                    args.timeout,
                    bootstrap_id=bootstrap.id,
                    recovery=recovery,
                    exercise_restarts=False,
                )
                progress["power_fuel_buffer"] = {
                    "mode": "checkpoint-retrofit",
                    "plan_id": fuel_buffer.plan_id,
                    "reserve": bootstrap_worker_supply_targets(
                        fuel_buffer
                    ).get("coal", 0),
                    "direction_contract": "corrected-v1",
                }
            else:
                progress["power_fuel_buffer"] = {
                    "mode": "template",
                    "plan_id": power.plan_id,
                    "reserve": bootstrap_worker_supply_targets(
                        power
                    ).get("coal", 0),
                }
            progress["power_gate"] = assert_power_gate(
                bridge,
                site,
                expected_engine_count=expected_engine_count,
            )
            progress["recovery"] = recovery
            checkpoint(scenario, bridge, store, progress, "fuel")
            phase_index = CHECKPOINT_PHASES.index("fuel")

        if phase_index < CHECKPOINT_PHASES.index("prime"):
            fuel_progress = dict(
                progress.get("power_fuel_buffer") or {}
            )
            if (
                fuel_progress.get("mode") == "checkpoint-retrofit"
                and fuel_progress.get("direction_contract")
                != "corrected-v1"
            ):
                catalog = PrototypeCatalog.from_dict(
                    bridge.prototype_catalog(
                        "player",
                        page_size=200,
                    )
                )
                context = planning_context(
                    bridge,
                    observed_context,
                    site.center,
                )
                mission = with_live_capabilities(bridge, mission)
                direction_repair = compile_power_direction_repair(
                    mission,
                    bootstrap.id,
                    power,
                    site,
                    context,
                    catalog,
                    world_profile_fingerprint=(
                        profile.profile_fingerprint
                    ),
                    seed=args.seed,
                )
                write_json(
                    artifact_dir / "power-direction-repair-plan.json",
                    direction_repair.to_dict(),
                )
                stage_plan(bridge, direction_repair, artifact_dir)
                bridge = drive_plan(
                    scenario,
                    bridge,
                    direction_repair,
                    args.timeout,
                    bootstrap_id=bootstrap.id,
                    recovery=recovery,
                    exercise_restarts=False,
                )
                fuel_progress["direction_contract"] = "corrected-v1"
                fuel_progress["repair_plan_id"] = (
                    direction_repair.plan_id
                )
                progress["power_fuel_buffer"] = fuel_progress
            progress["power_gate"] = assert_power_gate(
                bridge,
                site,
                expected_engine_count=expected_engine_count,
            )
            progress["recovery"] = recovery
            checkpoint(scenario, bridge, store, progress, "prime")
            phase_index = CHECKPOINT_PHASES.index("prime")

        plates_stage = next(
            value
            for value in mission.stages
            if value.id.endswith("-plates")
        )
        mining_path = artifact_dir / "mining-plan.json"
        mining = load_plan(mining_path)
        preferred_resource_patch_ids = tuple(
            str(value)
            for value in site_data.get(
                "resource_patch_ids",
                (),
            )
        )
        if (
            mining is not None
            and phase_index < CHECKPOINT_PHASES.index("mining")
            and tuple(
                str(value)
                for value in mining.mission_quote.get(
                    "preferred_resource_patch_ids",
                    (),
                )
            )
            != preferred_resource_patch_ids
        ):
            mining = None
        if phase_index < CHECKPOINT_PHASES.index("mining"):
            catalog = PrototypeCatalog.from_dict(
                bridge.prototype_catalog("player", page_size=200)
            )
            mission = authoritative_mission(
                bridge,
                mission.spec.id,
            )
            mission = with_live_capabilities(bridge, mission)
            if mining is None:
                mining = compile_domain_plan(
                    bridge,
                    mission,
                    plates_stage,
                    Position.from_dict(site_data["center"]),
                    dict(site_data["bounds"]),
                    catalog,
                    domain="mining",
                    rates=mining_rates,
                    preferred_resource_patch_ids=(
                        preferred_resource_patch_ids
                    ),
                )
                write_json(mining_path, mining.to_dict())
            bridge = replenish_domain_supply(
                scenario,
                bridge,
                mission,
                bootstrap.id,
                site,
                observed_context,
                catalog,
                furnace_positions,
                mining,
                artifact_dir,
                profile.profile_fingerprint,
                args.seed,
                args.timeout,
                recovery,
                domain="mining",
            )
            stage_plan(bridge, mining, artifact_dir)
            bridge = drive_plan(
                scenario,
                bridge,
                mining,
                args.timeout,
                bootstrap_id=bootstrap.id,
                recovery=recovery,
                exercise_restarts=False,
            )
            progress["mining_plan"] = {
                "plan_id": mining.plan_id,
                "revision_hash": mining.revision_hash,
            }
            mission = authoritative_mission(
                bridge,
                mission.spec.id,
            )
            progress["mission"] = mission.to_dict()
            progress["recovery"] = recovery
            checkpoint(scenario, bridge, store, progress, "mining")
            phase_index = CHECKPOINT_PHASES.index("mining")

        smelting_path = artifact_dir / "smelting-plan.json"
        smelting = load_plan(smelting_path)
        if phase_index < CHECKPOINT_PHASES.index("smelting-stock"):
            catalog = PrototypeCatalog.from_dict(
                bridge.prototype_catalog("player", page_size=200)
            )
            mission = authoritative_mission(
                bridge,
                mission.spec.id,
            )
            mission = with_live_capabilities(bridge, mission)
            smelting = compile_domain_plan(
                bridge,
                mission,
                plates_stage,
                Position.from_dict(site_data["center"]),
                dict(site_data["bounds"]),
                catalog,
                domain="smelting",
                rates=plate_rates,
            )
            write_json(smelting_path, smelting.to_dict())
            bridge = replenish_domain_supply(
                scenario,
                bridge,
                mission,
                bootstrap.id,
                site,
                observed_context,
                catalog,
                furnace_positions,
                smelting,
                artifact_dir,
                profile.profile_fingerprint,
                args.seed,
                args.timeout,
                recovery,
                domain="smelting",
            )
            progress["smelting_plan"] = {
                "plan_id": smelting.plan_id,
                "revision_hash": smelting.revision_hash,
            }
            progress["recovery"] = recovery
            checkpoint(
                scenario,
                bridge,
                store,
                progress,
                "smelting-stock",
            )
            phase_index = CHECKPOINT_PHASES.index("smelting-stock")

        if phase_index < CHECKPOINT_PHASES.index("plates"):
            fuel_delivery_progress = dict(
                progress.get("power_fuel_delivery") or {}
            )
            if not fuel_delivery_progress.get("complete"):
                catalog = PrototypeCatalog.from_dict(
                    bridge.prototype_catalog("player", page_size=200)
                )
                mission = authoritative_mission(
                    bridge,
                    mission.spec.id,
                )
                mission = with_live_capabilities(bridge, mission)
                coal_endpoints = tuple(
                    sorted(
                        (
                            endpoint
                            for endpoint in bridge.inputs(
                                "player",
                                "nauvis",
                                1,
                            )
                            if endpoint.item == "coal"
                            and endpoint.id.startswith(
                                f"fc-mission-input-{mission.spec.id}-"
                            )
                        ),
                        key=lambda endpoint: (
                            endpoint.position.y,
                            endpoint.position.x,
                            endpoint.id,
                        ),
                    )
                )
                if not coal_endpoints:
                    raise RuntimeError(
                        "smelting has no authoritative powered coal endpoint"
                    )
                fuel_delivery = compile_power_fuel_delivery(
                    mission,
                    bootstrap.id,
                    power,
                    coal_endpoints[0],
                    site,
                    planning_context(
                        bridge,
                        observed_context,
                        site.center,
                    ),
                    catalog,
                    world_profile_fingerprint=(
                        profile.profile_fingerprint
                    ),
                    seed=args.seed,
                )
                write_json(
                    artifact_dir / "power-fuel-delivery-plan.json",
                    fuel_delivery.to_dict(),
                )
                stage_plan(bridge, fuel_delivery, artifact_dir)
                bridge = drive_plan(
                    scenario,
                    bridge,
                    fuel_delivery,
                    args.timeout,
                    bootstrap_id=bootstrap.id,
                    recovery=recovery,
                    exercise_restarts=False,
                )
                progress["power_fuel_delivery"] = {
                    "complete": True,
                    "plan_id": fuel_delivery.plan_id,
                    "revision_hash": fuel_delivery.revision_hash,
                    "source_endpoint_id": coal_endpoints[0].id,
                }
                progress["power_gate"] = assert_power_gate(
                    bridge,
                    site,
                    expected_engine_count=expected_engine_count,
                )
                progress["recovery"] = recovery
                checkpoint(
                    scenario,
                    bridge,
                    store,
                    progress,
                    "smelting-stock",
                )
            if (
                smelting is None
                or smelting.planner_version
                != SmeltingCapabilityPlanner.id
                or not plan_fits_material_budget(
                    smelting,
                    mission,
                )
            ):
                previous_version = (
                    smelting.planner_version
                    if smelting is not None
                    else "missing"
                )
                print(
                    "[smelting-stock] regenerating the unstarted "
                    f"{previous_version} plan with "
                    f"{SmeltingCapabilityPlanner.id}",
                    flush=True,
                )
                catalog = PrototypeCatalog.from_dict(
                    bridge.prototype_catalog("player", page_size=200)
                )
                mission = authoritative_mission(
                    bridge,
                    mission.spec.id,
                )
                mission = with_live_capabilities(bridge, mission)
                write_json(
                    artifact_dir / "smelting-site-context.json",
                    planning_context(
                        bridge,
                        observed_context,
                        site.center,
                    ),
                )
                smelting = compile_domain_plan(
                    bridge,
                    mission,
                    plates_stage,
                    Position.from_dict(site_data["center"]),
                    dict(site_data["bounds"]),
                    catalog,
                    domain="smelting",
                    rates=plate_rates,
                )
                write_json(smelting_path, smelting.to_dict())
                bridge = replenish_domain_supply(
                    scenario,
                    bridge,
                    mission,
                    bootstrap.id,
                    site,
                    observed_context,
                    catalog,
                    furnace_positions,
                    smelting,
                    artifact_dir,
                    profile.profile_fingerprint,
                    args.seed,
                    args.timeout,
                    recovery,
                    domain="smelting",
                )
                progress["smelting_plan"] = {
                    "plan_id": smelting.plan_id,
                    "revision_hash": smelting.revision_hash,
                    "planner_version": smelting.planner_version,
                    "regenerated_from": previous_version,
                }
                progress["updated_at"] = datetime.now(UTC).isoformat()
                write_json(artifact_dir / "progress.json", progress)
            if smelting is None:
                raise RuntimeError(
                    "smelting-stock checkpoint has no persisted plan"
                )
            stage_plan(bridge, smelting, artifact_dir)
            bridge = drive_plan(
                scenario,
                bridge,
                smelting,
                args.timeout,
                bootstrap_id=bootstrap.id,
                recovery=recovery,
                exercise_restarts=False,
            )
            progress["recovery"] = recovery

        if phase_index < CHECKPOINT_PHASES.index("plates"):
            progress["power_gate"] = assert_power_gate(
                bridge,
                site,
                expected_engine_count=expected_engine_count,
            )
            mission = finalize_bootstrap_mission(
                bridge,
                mission.spec.id,
                bootstrap.id,
                mission.envelope.envelope_hash,
            )
            progress["mission"] = mission.to_dict()
            progress["recovery"] = recovery
            checkpoint(scenario, bridge, store, progress, "plates")
            phase_index = CHECKPOINT_PHASES.index("plates")
        else:
            mission = authoritative_mission(
                bridge,
                str(progress["bootstrap_mission_id"]),
            )

        plate_result = final_result(
            bridge,
            progress,
            mission,
            site_data,
            recovery,
            "plates",
        )
        if not plate_result["ok"]:
            raise AssertionError(
                "powered-plate rate acceptance failed: "
                f"{plate_result['measured_rates']}"
            )
        if len(plate_result["worker_ids"]) < 2:
            raise AssertionError(
                "fresh campaign did not activate two physical workers"
            )
        if len(plate_result["contributing_workers"]) < 2:
            raise AssertionError(
                "fresh campaign did not record construction commits from "
                "two physical workers"
            )
        if args.stop_after == "plates":
            scenario.assert_clean_logs()
            write_json(artifact_dir / "result.json", plate_result)
            print(json.dumps(plate_result, indent=2, sort_keys=True))
            return hold_if_watching(args, scenario)

        foreman_id = str(progress.get("foreman_mission_id", ""))
        if phase_index < CHECKPOINT_PHASES.index("foreman-approved"):
            foreman = (
                find_authoritative_mission(bridge, foreman_id)
                if foreman_id
                else None
            )
            if foreman is None:
                capabilities = bridge.capabilities("player")
                foreman = automation_science_foreman_mission(
                    identifier,
                    capabilities.fingerprint,
                    mission.envelope.expansion_zones,
                    planning_center=site.center,
                )
                foreman = stage_approved_foreman_mission(
                    scenario,
                    bridge,
                    foreman,
                )
                foreman_id = foreman.spec.id
            progress["foreman_mission_id"] = foreman_id
            progress["foreman_mission"] = foreman.to_dict()
            checkpoint(
                scenario,
                bridge,
                store,
                progress,
                "foreman-approved",
            )
            phase_index = CHECKPOINT_PHASES.index("foreman-approved")
        else:
            foreman = (
                find_authoritative_mission(bridge, foreman_id)
                if foreman_id
                else None
            )
            if foreman is None and args.resume_from is not None:
                legacy_foreman_id = (
                    f"fc-fresh-red-science-{identifier}"
                )
                foreman = find_authoritative_mission(
                    bridge,
                    legacy_foreman_id,
                )
                if foreman is not None:
                    foreman_id = foreman.spec.id
                    progress["foreman_mission_id"] = foreman_id
            if not foreman_id or foreman is None:
                raise RuntimeError(
                    "foreman-approved checkpoint has no mission ID"
                )
        engine = MissionCoordinator(
            bridge=bridge,
            planner=ProceduralPlanner(),
            state_store=store,
        )

        if phase_index < CHECKPOINT_PHASES.index("research-batch"):
            foreman = authoritative_mission(bridge, foreman_id)
            catalog = PrototypeCatalog.from_dict(
                bridge.prototype_catalog("player", page_size=200)
            )
            context = planning_context(
                bridge,
                observed_context,
                site.center,
            )
            plate_sources = tuple(
                {
                    "id": endpoint.id,
                    "item": endpoint.item,
                    "entity": "wooden-chest",
                    "position": endpoint.position.to_dict(),
                    "rate_per_minute": endpoint.rate_per_minute,
                    "unit_number": endpoint.unit_number,
                }
                for endpoint in bridge.inputs("player", "nauvis", 1)
                if endpoint.item in {"iron-plate", "copper-plate"}
            )
            if {
                value["item"] for value in plate_sources
            } != {"iron-plate", "copper-plate"}:
                raise RuntimeError(
                    "foreman research batch requires live registered "
                    "iron-plate and copper-plate sources"
                )
            lab_position = plan_entity_position(power, "lab")
            research_batch, projection = inventory_preparation_plan(
                foreman,
                bootstrap.id,
                bootstrap_inventory(bridge),
                site,
                context,
                catalog,
                stage_suffix="research-batch",
                plan_suffix="foreman-logistics-research-batch",
                targets={
                    "automation-science-pack": (
                        AUTOMATION_SCIENCE_RESEARCH_BATCH
                    )
                },
                material_sources=plate_sources,
                terminal_transfers=(
                    {
                        "description": (
                            "Load the exact logistics research batch into "
                            "the existing powered bootstrap lab."
                        ),
                        "destination_entity": "lab",
                        "destination_position": lab_position.to_dict(),
                        "destination_inventory": "lab-input",
                        "items": {
                            "automation-science-pack": (
                                AUTOMATION_SCIENCE_RESEARCH_BATCH
                            )
                        },
                    },
                ),
                world_profile_fingerprint=profile.profile_fingerprint,
                seed=args.seed,
                title="Physical logistics research batch",
                summary=(
                    "Withdraw live plate production, hand-craft the exact "
                    "research bill, and reuse the powered bootstrap lab."
                ),
            )
            write_json(
                artifact_dir / "foreman-research-batch-projection.json",
                projection.to_dict(),
            )
            stage_plan(bridge, research_batch, artifact_dir)
            bridge = drive_plan(
                scenario,
                bridge,
                research_batch,
                args.timeout,
                bootstrap_id=bootstrap.id,
                recovery=recovery,
                exercise_restarts=False,
            )
            engine.bridge = bridge
            progress["foreman_research_batch_plan"] = {
                "plan_id": research_batch.plan_id,
                "revision_hash": research_batch.revision_hash,
                "planner_version": research_batch.planner_version,
                "plate_source_ids": [
                    value["id"] for value in plate_sources
                ],
                "target_count": AUTOMATION_SCIENCE_RESEARCH_BATCH,
            }
            progress["foreman_mission"] = authoritative_mission(
                bridge,
                foreman_id,
            ).to_dict()
            progress["recovery"] = recovery
            checkpoint(
                scenario,
                bridge,
                store,
                progress,
                "research-batch",
            )
            phase_index = CHECKPOINT_PHASES.index("research-batch")

        if phase_index < CHECKPOINT_PHASES.index("logistics-unlocked"):
            foreman = None
            research_stage = None
            for _ in range(4):
                foreman = engine.advance_mission(foreman_id)
                if foreman is None:
                    continue
                research_stage = next(
                    value
                    for value in foreman.stages
                    if value.id == "stage-020-logistics-research"
                )
                if research_stage.research_plan_id:
                    break
                if foreman.blocker and foreman.status in {
                    MissionStatus.BLOCKED,
                    MissionStatus.PAUSED_STRATEGY,
                }:
                    raise RuntimeError(
                        "foreman logistics research is blocked: "
                        f"{foreman.blocker}"
                    )
            if (
                foreman is None
                or research_stage is None
                or not research_stage.research_plan_id
            ):
                raise RuntimeError(
                    "foreman did not queue a typed logistics research plan"
                )
            wait_for_technologies(
                bridge,
                ("logistics",),
                args.timeout,
                label="foreman logistics research",
            )
            progress["foreman_mission"] = authoritative_mission(
                bridge,
                foreman_id,
            ).to_dict()
            progress["researched_capability_fingerprint"] = (
                bridge.capabilities("player").fingerprint
            )
            progress["recovery"] = recovery
            checkpoint(
                scenario,
                bridge,
                store,
                progress,
                "logistics-unlocked",
            )
            phase_index = CHECKPOINT_PHASES.index("logistics-unlocked")

        if phase_index < CHECKPOINT_PHASES.index(
            "logistics-research"
        ):
            foreman = engine.advance_mission(foreman_id)
            research_stage = (
                next(
                    (
                        value
                        for value in foreman.stages
                        if value.id
                        == "stage-020-logistics-research"
                    ),
                    None,
                )
                if foreman is not None
                else None
            )
            if (
                foreman is None
                or research_stage is None
                or research_stage.status != "complete"
            ):
                raise RuntimeError(
                    "foreman did not persist completed logistics research"
                )
            progress["foreman_mission"] = foreman.to_dict()
            progress["researched_capability_fingerprint"] = (
                bridge.capabilities("player").fingerprint
            )
            progress["recovery"] = recovery
            checkpoint(
                scenario,
                bridge,
                store,
                progress,
                "logistics-research",
            )
            phase_index = CHECKPOINT_PHASES.index(
                "logistics-research"
            )

        expected_foreman = automation_science_foreman_mission(
            identifier,
            bridge.capabilities("player").fingerprint,
            mission.envelope.expansion_zones,
            planning_center=site.center,
            research_complete=True,
        )
        if foreman_id != expected_foreman.spec.id:
            previous_foreman_id = foreman_id
            foreman = find_authoritative_mission(
                bridge,
                expected_foreman.spec.id,
            )
            if foreman is None:
                if previous_foreman_id:
                    cancelled = bridge.cancel_mission(
                        previous_foreman_id,
                        1,
                    )
                    if not cancelled.get("ok", True):
                        raise RuntimeError(
                            "legacy foreman cancellation failed before "
                            f"compact migration: {cancelled}"
                        )
                foreman = stage_approved_foreman_mission(
                    scenario,
                    bridge,
                    expected_foreman,
                )
            foreman_id = foreman.spec.id
            progress["foreman_mission_id"] = foreman_id
            progress["foreman_migration"] = {
                "from": previous_foreman_id,
                "to": foreman_id,
                "strategy": "single-compact-60-spm",
            }
            progress["foreman_mission"] = foreman.to_dict()
            write_json(artifact_dir / "progress.json", progress)

        production_stage_id = "stage-030-red-science-production"
        if phase_index < CHECKPOINT_PHASES.index(
            "red-production-stock"
        ):
            foreman, production_plan = compile_foreman_stage(
                engine,
                store,
                foreman_id,
                production_stage_id,
                artifact_dir,
            )
            catalog = PrototypeCatalog.from_dict(
                bridge.prototype_catalog("player", page_size=200)
            )
            bridge = replenish_domain_supply(
                scenario,
                bridge,
                foreman,
                bootstrap.id,
                site,
                observed_context,
                catalog,
                furnace_positions,
                production_plan,
                artifact_dir,
                profile.profile_fingerprint,
                args.seed,
                args.timeout,
                recovery,
                domain="red-science-production",
                stage_suffix="red-science-production",
            )
            engine.bridge = bridge
            progress["red_science_plan"] = {
                "plan_id": production_plan.plan_id,
                "revision_hash": production_plan.revision_hash,
                "planner_version": production_plan.planner_version,
                "required_items": dict(production_plan.required_items),
                "status": "stocked",
            }
            progress["foreman_mission"] = authoritative_mission(
                bridge,
                foreman_id,
            ).to_dict()
            progress["recovery"] = recovery
            checkpoint(
                scenario,
                bridge,
                store,
                progress,
                "red-production-stock",
            )
            phase_index = CHECKPOINT_PHASES.index(
                "red-production-stock"
            )
        else:
            foreman = authoritative_mission(bridge, foreman_id)
            production_plan = load_foreman_stage_plan(
                store,
                foreman,
                production_stage_id,
                artifact_dir,
            )
        if phase_index < CHECKPOINT_PHASES.index("red-production"):
            bridge = drive_plan(
                scenario,
                bridge,
                production_plan,
                args.timeout,
                bootstrap_id=bootstrap.id,
                recovery=recovery,
                exercise_restarts=not args.skip_restarts,
                generic_package_restarts=True,
            )
            engine.bridge = bridge
            progress["red_science_plan"] = {
                "plan_id": production_plan.plan_id,
                "revision_hash": production_plan.revision_hash,
                "planner_version": production_plan.planner_version,
                "required_items": dict(production_plan.required_items),
                "status": "complete",
            }
            progress["foreman_mission"] = authoritative_mission(
                bridge,
                foreman_id,
            ).to_dict()
            progress["recovery"] = recovery
            checkpoint(
                scenario,
                bridge,
                store,
                progress,
                "red-production",
            )
            phase_index = CHECKPOINT_PHASES.index("red-production")

        if phase_index < CHECKPOINT_PHASES.index("red-science"):
            foreman = None
            for _ in range(4):
                foreman = engine.advance_mission(foreman_id)
                if (
                    foreman is not None
                    and foreman.status == MissionStatus.COMPLETE
                ):
                    break
            if (
                foreman is None
                or foreman.status != MissionStatus.COMPLETE
            ):
                raise RuntimeError(
                    "foreman mission did not complete after the compact "
                    "60 SPM red-science production stage"
                )
            progress["foreman_mission"] = foreman.to_dict()
            progress["power_gate"] = assert_power_gate(
                bridge,
                site,
                expected_engine_count=expected_engine_count,
            )
            progress["recovery"] = recovery
            checkpoint(
                scenario,
                bridge,
                store,
                progress,
                "red-science",
            )

        foreman = authoritative_mission(bridge, foreman_id)
        scenario.assert_clean_logs()
        result = final_result(
            bridge,
            progress,
            foreman,
            site_data,
            recovery,
            "red-science",
        )
        if not result["ok"]:
            raise AssertionError(
                "automation-science foreman acceptance failed: "
                f"rates={result['measured_rates']}, "
                f"technologies={result['researched_technologies']}"
            )
        write_json(artifact_dir / "result.json", result)
        print(json.dumps(result, indent=2, sort_keys=True))
        return hold_if_watching(args, scenario)
    finally:
        if bridge is not None:
            bridge.close()
        if store is not None:
            store.close()
        scenario.close()


def hold_if_watching(
    args: argparse.Namespace,
    scenario: HeadlessScenario,
) -> int:
    if not (args.watch or args.open_client or args.joined_audit):
        return 0
    print(
        "Fresh-world spectator server is ready at "
        "127.0.0.1:34197. Press Ctrl+C to stop.",
        flush=True,
    )
    if args.open_client:
        open_factorio_client(scenario.mods)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
