from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.copilot_models import (
    FactoryArchitecture,
    MissionState,
    MissionStatus,
)
from factorio_companion.mission_engine import MissionEngine
from factorio_companion.models import (
    BridgeEvent,
    PlayerSnapshot,
    Position,
    WorldSnapshot,
)
from factorio_companion.reasoners import ReasonerDecision
from factorio_companion.state_store import CompanionStateStore
from factorio_companion.tasks import StepType, TaskStatus
from scripts.run_headless_60spm import (
    FIXTURES,
    PRODUCTION_MOD,
    TEST_HELPER_MOD,
    HeadlessScenario,
)
from scripts.run_headless_fluid import mutate


MISSION_EVENT_ID = 1_000_001
GAME_PORT = 34197
WORK_PACKAGE_BURST = 8
STARTER_STOCK = {
    "assembling-machine-1": 40,
    "assembling-machine-2": 4,
    "boiler": 20,
    "burner-mining-drill": 40,
    "cargo-wagon": 12,
    "coal": 1000,
    "electric-mining-drill": 240,
    "fast-inserter": 500,
    "inserter": 400,
    "iron-chest": 100,
    "lab": 20,
    "locomotive": 6,
    "long-handed-inserter": 200,
    "medium-electric-pole": 600,
    "offshore-pump": 8,
    "pipe": 600,
    "pipe-to-ground": 100,
    "rail": 4000,
    "rail-chain-signal": 100,
    "rail-signal": 200,
    "small-electric-pole": 600,
    "splitter": 100,
    "steam-engine": 40,
    "steel-chest": 260,
    "stone-furnace": 160,
    "transport-belt": 4000,
    "train-stop": 8,
    "underground-belt": 400,
    "wooden-chest": 100,
}

CAMPAIGN_AREAS = (
    ((-256, -1280), (255, -769)),
    ((256, -1280), (767, -769)),
    ((768, -1280), (1023, -769)),
    ((-256, -768), (255, -257)),
    ((256, -768), (767, -257)),
    ((768, -768), (1023, -257)),
)


def resource_grid(
    center_x: float,
    center_y: float,
    columns: int,
    rows: int,
    spacing: float,
) -> list[dict[str, float]]:
    left = center_x - (columns - 1) * spacing / 2
    top = center_y - (rows - 1) * spacing / 2
    return [
        {
            "x": left + column * spacing,
            "y": top + row * spacing,
        }
        for row in range(rows)
        for column in range(columns)
    ]


def campaign_resource_patches() -> dict[str, list[dict[str, float]]]:
    return {
        "iron-ore": (
            resource_grid(-90, -430, 12, 10, 5)
            + resource_grid(-190, -730, 20, 15, 5)
            + resource_grid(-190, -1080, 20, 15, 5)
        ),
        "copper-ore": (
            resource_grid(5, -430, 10, 8, 5)
            + resource_grid(190, -730, 16, 14, 5)
            + resource_grid(190, -1080, 16, 14, 5)
        ),
        "coal": resource_grid(90, -430, 8, 7, 5),
        "stone": resource_grid(150, -430, 8, 6, 5),
        "uranium-ore": resource_grid(-150, -700, 8, 7, 5),
        "crude-oil": resource_grid(110, -700, 6, 5, 10),
    }


def prepare_world(
    scenario: HeadlessScenario,
    *,
    speed: int,
) -> dict[str, Any]:
    areas = [
        mutate(
            scenario,
            {
                "action": "prepare_campaign_area",
                "surface": "nauvis",
                "force": "player",
                "left_top": {
                    "x": left_top[0],
                    "y": left_top[1],
                },
                "right_bottom": {
                    "x": right_bottom[0],
                    "y": right_bottom[1],
                },
                "game_speed": speed,
                "peaceful": True,
            },
        )
        for left_top, right_bottom in CAMPAIGN_AREAS
    ]
    depot = mutate(
        scenario,
        {
            "action": "create_powered_depot",
            "surface": "nauvis",
            "force": "player",
            "position": {"x": 0, "y": -512},
            "owner_player": 1,
            "supplies": STARTER_STOCK,
        },
    )
    starter_research = mutate(
        scenario,
        {
            "action": "research_technologies",
            "force": "player",
            "technologies": ["electric-mining-drill"],
        },
    )
    water = mutate(
        scenario,
        {
            "action": "set_water",
            "surface": "nauvis",
            "left_top": {"x": 128, "y": -560},
            "right_bottom": {"x": 174, "y": -514},
        },
    )
    fish = mutate(
        scenario,
        {
            "action": "create_fish",
            "surface": "nauvis",
            "positions": [
                {"x": 134.5, "y": -552.5},
                {"x": 134.5, "y": -540.5},
                {"x": 134.5, "y": -528.5},
                {"x": 134.5, "y": -516.5},
            ],
        },
    )
    patches = campaign_resource_patches()
    created: dict[str, int] = {}
    for name, positions in patches.items():
        created[name] = 0
        for offset in range(0, len(positions), 64):
            response = mutate(
                scenario,
                {
                    "action": "create_resources",
                    "surface": "nauvis",
                    "name": name,
                    "amount": 20_000_000,
                    "positions": positions[offset : offset + 64],
                },
            )
            created[name] += len(response.get("positions", []))
    return {
        "areas": areas,
        "prepared_tiles": sum(int(area.get("tiles", 0)) for area in areas),
        "depot": depot,
        "starter_research": starter_research,
        "water_tiles": int(water.get("tiles", 0)),
        "fish": list(fish.get("fish", [])),
        "resource_entities": created,
    }


def stage_campaign(
    bridge,
    store: CompanionStateStore,
    architecture: FactoryArchitecture,
) -> tuple[MissionEngine, MissionState, MissionState]:
    engine = MissionEngine(bridge=bridge, state_store=store)
    tick = int(bridge.ping()["tick"])
    player = PlayerSnapshot(
        1,
        "headless-legacy-campaign-fixture",
        "player",
        "nauvis",
        Position(0, -512),
    )
    snapshot = WorldSnapshot(
        tick=tick,
        players=[player],
        surfaces=["nauvis"],
    )
    event = BridgeEvent(
        MISSION_EVENT_ID,
        "user_order",
        tick,
        {
            "player_index": player.index,
            "player_name": player.name,
            "force": player.force,
            "surface": player.surface,
            "position": player.position.to_dict(),
            "text": (
                "Build a complete autonomous Factorio 1.0 factory, research "
                "every finite technology, stock every craftable item, establish "
                "long-range rail supply, and finish with a rocket launch."
            ),
        },
    )
    decision = ReasonerDecision(
        intent="create_mission",
        reply="I will stage the bounded civilian and military campaigns.",
        skill="",
        title="Base 1.0 autonomous modular factory",
        mission_kind="legacy_catalog_campaign",
        mission_objective=str(event.payload["text"]),
        completion_target="rocket-launch",
        completion_amount=1,
        mission_surface="nauvis",
        allow_research=True,
        mission_architecture=architecture.value,
    )
    civilian = engine.stage_from_decision(event, snapshot, decision)
    military = next(
        mission
        for mission in bridge.missions()
        if mission.spec.id == civilian.spec.linked_military_mission_id
    )
    return engine, civilian, military


def approve_campaigns(
    scenario: HeadlessScenario,
    civilian: MissionState,
    military: MissionState,
) -> None:
    for mission in (civilian, military):
        response = scenario.remote(
            "factorio_companion_test_helper",
            "approve_mission",
            mission.spec.id,
        )
        if not response.get("ok"):
            raise RuntimeError(
                f"fixture approval failed for {mission.spec.id}: {response}"
            )


def mission_by_id(bridge, mission_id: str) -> MissionState:
    return next(
        mission for mission in bridge.missions() if mission.spec.id == mission_id
    )


def progress_key(
    bridge,
    mission_ids: tuple[str, ...],
    *,
    missions: list[MissionState] | None = None,
    tasks: list[Any] | None = None,
) -> str:
    if missions is None:
        by_id = {mission.spec.id: mission for mission in bridge.missions()}
        missions = [by_id[mission_id] for mission_id in mission_ids]
    if tasks is None:
        tasks = bridge.tasks()
    task_states = [
        {
            "id": task.id,
            "status": task.status.value,
            "step": task.current_step,
            "packages": [
                {
                    "id": package.get("id"),
                    "status": package.get("status"),
                    "batch": package.get("current_batch"),
                    "action": package.get("current_action"),
                }
                for package in task.work_packages
            ],
        }
        for task in tasks
        if task.mission_id in mission_ids
    ]
    return json.dumps(
        {
            "missions": [
                {
                    "id": mission.spec.id,
                    "status": mission.status.value,
                    "stage": mission.current_stage_id,
                    "catalog": (
                        len(mission.catalog_ledger.completed_items)
                        if mission.catalog_ledger
                        else 0
                    ),
                }
                for mission in missions
            ],
            "tasks": task_states,
        },
        sort_keys=True,
    )


def advance_campaign_task(bridge, task) -> int:
    latest_worker_progress_tick = 0

    def record_worker_progress(response: Any) -> None:
        nonlocal latest_worker_progress_tick
        if not isinstance(response, dict):
            return
        worker = response.get("worker")
        if not isinstance(worker, dict):
            return
        latest_worker_progress_tick = max(
            latest_worker_progress_tick,
            int(worker.get("last_progress_tick", 0) or 0),
        )

    step = task.next_step()
    if step is None:
        return latest_worker_progress_tick
    if step.type == StepType.EXECUTE_PACKAGES:
        for package in task.work_packages:
            if str(package.get("status", "pending")) != "complete":
                previous_completed = int(
                    package.get(
                        "completed_action_count",
                        package.get("current_action", 0),
                    )
                    or 0
                )
                for _ in range(WORK_PACKAGE_BURST):
                    response = bridge.work_package_step(
                        task.id,
                        str(package["id"]),
                        compact=True,
                        max_actions=16,
                    )
                    record_worker_progress(response)
                    canonical_task = response.get("task", {})
                    if str(canonical_task.get("status", "")) == "blocked":
                        raise RuntimeError(
                            f"task {task.id} blocked: "
                            f"{canonical_task.get('blocker') or canonical_task.get('progress_note')}"
                        )
                    canonical_package = response.get("package") or {}
                    if str(canonical_package.get("status", "")) == "complete":
                        break
                    completed = int(
                        canonical_package.get(
                            "completed_action_count",
                            previous_completed,
                        )
                        or 0
                    )
                    if completed <= previous_completed:
                        break
                    previous_completed = completed
        return latest_worker_progress_tick
    record_worker_progress(bridge.worker_step(task.id, step))
    return latest_worker_progress_tick


def task_progress_label(tasks: list[Any], mission_ids: tuple[str, ...]) -> str:
    labels: list[str] = []
    for task in tasks:
        if task.mission_id not in mission_ids or task.status not in {
            TaskStatus.ACTIVE,
            TaskStatus.WORKING,
        }:
            continue
        package_labels: list[str] = []
        for package in task.work_packages:
            completed = int(
                package.get(
                    "completed_action_count",
                    sum(
                        len(batch)
                        for batch in (
                            package.get("supply_batches") or []
                        )[
                            : int(package.get("current_batch", 0) or 0)
                        ]
                    )
                    + int(package.get("current_action", 0) or 0),
                )
            )
            total = int(
                package.get(
                    "action_count",
                    len(package.get("action_ids") or []),
                )
            )
            package_labels.append(f"{completed}/{total}")
        packages = "+".join(package_labels)
        labels.append(
            f"{task.mission_stage_id or task.id}:{packages or task.current_step}"
        )
    return ",".join(labels) or "idle"


def committed_package_actions(
    tasks: list[Any],
    mission_ids: tuple[str, ...],
) -> int:
    committed = 0
    for task in tasks:
        if task.mission_id not in mission_ids:
            continue
        for package in task.work_packages:
            if "completed_action_count" in package:
                committed += int(package["completed_action_count"] or 0)
                continue
            batches = package.get("supply_batches") or []
            current_batch = int(package.get("current_batch", 0) or 0)
            committed += sum(len(batch) for batch in batches[:current_batch])
            committed += int(package.get("current_action", 0) or 0)
    return committed


def drive_campaign(
    scenario: HeadlessScenario,
    bridge,
    store: CompanionStateStore,
    engine: MissionEngine,
    civilian_id: str,
    military_id: str,
    *,
    timeout: float,
    stall_timeout: float,
    repair_stale_science: bool = False,
) -> tuple[dict[str, Any], Any]:
    mission_ids = (civilian_id, military_id)
    deadline = time.monotonic() + timeout
    initial_missions_by_id = {
        mission.spec.id: mission for mission in bridge.missions()
    }
    initial_missions = [
        initial_missions_by_id[mission_id] for mission_id in mission_ids
    ]
    initial_tasks = bridge.tasks(runtime_summary=True)
    last_progress = progress_key(
        bridge,
        mission_ids,
        missions=initial_missions,
        tasks=initial_tasks,
    )
    last_progress_at = time.monotonic()
    last_worker_progress_tick = 0
    last_report_at = 0.0
    service_restarted = False
    save_reloaded = False
    checkpoint_stage_id = ""
    checkpoint_action_bucket = -1
    last_checkpoint_at = time.monotonic()
    repaired_research_stages: set[str] = set()
    while time.monotonic() < deadline:
        missions_by_id = {mission.spec.id: mission for mission in bridge.missions()}
        missions = [missions_by_id[mission_id] for mission_id in mission_ids]
        if all(mission.status == MissionStatus.COMPLETE for mission in missions):
            return (
                {
                    "service_restart": service_restarted,
                    "save_reload": save_reloaded,
                    "diagnostic_research_repairs": sorted(repaired_research_stages),
                },
                bridge,
            )
        blocked = [
            mission
            for mission in missions
            if mission.status
            in {
                MissionStatus.BLOCKED,
                MissionStatus.CANCELLED,
            }
        ]
        resumable = [
            mission
            for mission in blocked
            if mission.status == MissionStatus.BLOCKED
            and (
                (
                    mission.blocker.startswith("not enough unreserved ")
                    and " in companion supplies" in mission.blocker
                )
                or mission.blocker.startswith(
                    "structural verification waiting for power:"
                )
            )
        ]
        if resumable:
            if any(
                mission.blocker.startswith("structural verification waiting for power:")
                for mission in resumable
            ):
                time.sleep(1)
            for mission in resumable:
                engine.advance_mission(mission.spec.id)
            missions_by_id = {mission.spec.id: mission for mission in bridge.missions()}
            missions = [missions_by_id[mission_id] for mission_id in mission_ids]
            blocked = [
                mission
                for mission in missions
                if mission.status
                in {
                    MissionStatus.BLOCKED,
                    MissionStatus.CANCELLED,
                }
            ]
        if blocked:
            details = "; ".join(
                f"{mission.spec.id}: {mission.blocker}" for mission in blocked
            )
            raise RuntimeError(f"campaign blocked: {details}")

        # The civilian mission owns shared infrastructure. The military
        # mission begins strategic work when the civilian side reaches its
        # explicit linked-mission gate.
        civilian = missions[0]
        active_ids = [civilian_id]
        if civilian.current_stage_id == "stage-220-linked-military":
            active_ids.append(military_id)
        if repair_stale_science:
            for mission in missions:
                if mission.spec.id not in active_ids:
                    continue
                stage = next(
                    (
                        candidate
                        for candidate in mission.stages
                        if candidate.id == mission.current_stage_id
                    ),
                    None,
                )
                repair_key = (
                    f"{mission.spec.id}:{stage.id}" if stage is not None else ""
                )
                if (
                    stage is not None
                    and stage.kind == "research"
                    and stage.research_plan_id
                    and repair_key not in repaired_research_stages
                ):
                    mutate(
                        scenario,
                        {
                            "action": "complete_mission_research",
                            "mission_id": mission.spec.id,
                            "stage_id": stage.id,
                        },
                    )
                    repaired_research_stages.add(repair_key)
                    print(
                        f"Applied helper-gated stale-science recovery to {repair_key}.",
                        flush=True,
                    )
        current_tasks = bridge.tasks(runtime_summary=True)
        busy_missions = {
            task.mission_id
            for task in current_tasks
            if task.status
            in {
                TaskStatus.ACTIVE,
                TaskStatus.WORKING,
            }
        }
        strategy_advanced = False
        for mission_id in active_ids:
            if mission_id in busy_missions:
                continue
            advanced = engine.advance_mission(mission_id)
            strategy_advanced = strategy_advanced or advanced is not None
            if (
                advanced is not None
                and advanced.status == MissionStatus.PAUSED_STRATEGY
                and advanced.blocker
                and "typed construction strategy is required"
                not in advanced.blocker.lower()
                and "typed research strategy is required"
                not in advanced.blocker.lower()
            ):
                raise RuntimeError(
                    f"campaign strategy failed at "
                    f"{advanced.current_stage_id}: "
                    f"{advanced.blocker}"
                )
        if strategy_advanced:
            current_tasks = bridge.tasks(runtime_summary=True)

        worker_progress_tick = 0
        committed_actions = committed_package_actions(
            current_tasks,
            tuple(active_ids),
        )
        for task in current_tasks:
            if task.mission_id not in active_ids:
                continue
            if task.status == TaskStatus.BLOCKED:
                raise RuntimeError(
                    f"task {task.id} blocked: {task.blocker or task.progress_note}"
                )
            if task.status not in {
                TaskStatus.ACTIVE,
                TaskStatus.WORKING,
            }:
                continue
            worker_progress_tick = max(
                worker_progress_tick,
                advance_campaign_task(bridge, task),
            )

        now = time.monotonic()
        checkpoint_bucket = committed_actions // 250
        if (
            civilian.current_stage_id != checkpoint_stage_id
            or checkpoint_bucket > checkpoint_action_bucket
            or now - last_checkpoint_at >= 60
        ):
            scenario.save("fc-campaign-resume")
            checkpoint_stage_id = civilian.current_stage_id
            checkpoint_action_bucket = checkpoint_bucket
            last_checkpoint_at = now
            print(
                "Campaign checkpoint saved at "
                f"{checkpoint_stage_id} ({committed_actions} actions).",
                flush=True,
            )

        current_progress = progress_key(
            bridge,
            mission_ids,
            missions=missions,
            tasks=current_tasks,
        )
        if current_progress != last_progress:
            last_progress = current_progress
            last_progress_at = now
        if worker_progress_tick > last_worker_progress_tick:
            last_worker_progress_tick = worker_progress_tick
            last_progress_at = now
        if now - last_report_at >= 5:
            status = scenario.remote(
                "factorio_companion_test_helper",
                "spectator_status",
                {},
            )
            current = first_campaign_status(status)
            task_label = task_progress_label(
                current_tasks,
                mission_ids,
            )
            path_label = (
                ",".join(
                    (
                        f"{worker.get('id', '?')}:"
                        f"{worker.get('path_status') or worker.get('status', '?')}"
                    )
                    for worker in status.get("workers", [])
                )
                or "none"
            )
            print(
                (
                    f"tick={status.get('tick', 0)} "
                    f"stage={current.get('current_stage_id', '')} "
                    f"status={current.get('status', '')} "
                    f"catalog={current.get('catalog_completed', 0)}/"
                    f"{current.get('catalog_total', 0)} "
                    f"workers={len(status.get('workers', []))} "
                    f"trains={len(status.get('trains', []))} "
                    f"tasks={task_label} paths={path_label}"
                ),
                flush=True,
            )
            last_report_at = now
        if not service_restarted and any(
            task.current_step > 1
            for task in current_tasks
            if task.mission_id == civilian_id
        ):
            bridge.close()
            bridge = scenario.bridge()
            engine = MissionEngine(bridge=bridge, state_store=store)
            service_restarted = True
            print("Python supervisor restarted from Factorio state.", flush=True)
        refreshed = civilian
        if (
            not save_reloaded
            and refreshed.catalog_ledger is not None
            and len(refreshed.catalog_ledger.completed_items) > 0
        ):
            bridge.close()
            scenario.save_and_reload("fc-legacy-campaign-mid-catalog")
            bridge = scenario.bridge()
            engine = MissionEngine(bridge=bridge, state_store=store)
            save_reloaded = True
            print(
                "Save reload complete; reconnect at 127.0.0.1:34197.",
                flush=True,
            )
        if now - last_progress_at > stall_timeout:
            civilian = mission_by_id(bridge, civilian_id)
            summary = store.mission_summary(civilian_id) or {}
            raise TimeoutError(
                "campaign made no authoritative progress for "
                f"{stall_timeout:g}s at {civilian.current_stage_id}: "
                f"{summary.get('summary', civilian.blocker)}"
            )
        time.sleep(0.05)
    raise TimeoutError(f"legacy campaign did not complete within {timeout:g} seconds")


def first_campaign_status(status: dict[str, Any]) -> dict[str, Any]:
    for mission in status.get("missions", []):
        if not str(mission.get("id", "")).endswith("-military"):
            return dict(mission)
    return {}


def validate_completion(
    bridge,
    civilian_id: str,
    military_id: str,
) -> dict[str, Any]:
    missions = [
        mission_by_id(bridge, civilian_id),
        mission_by_id(bridge, military_id),
    ]
    failures: list[str] = []
    for mission in missions:
        if mission.status != MissionStatus.COMPLETE:
            failures.append(f"{mission.spec.id} is {mission.status.value}")
        if mission.grant is None or (
            mission.grant.envelope_hash != mission.envelope.envelope_hash
        ):
            failures.append(f"{mission.spec.id} lacks a matching immutable grant")
        ledger = mission.catalog_ledger
        if ledger is None or len(ledger.completed_items) != len(ledger.targets):
            failures.append(f"{mission.spec.id} catalog ledger is incomplete")
    rail_networks = bridge.rail_networks(mission_id=civilian_id)
    if not rail_networks:
        failures.append("civilian campaign has no authoritative rail network")
    status = bridge.catalog_status(civilian_id)
    if status.final_launch_tick <= 0:
        failures.append("catalog ledger has no final proof launch")
    worker_ids: set[str] = set()
    for task in bridge.tasks():
        if task.mission_id not in {civilian_id, military_id}:
            continue
        for package in task.work_packages:
            worker = str(package.get("assigned_worker", ""))
            if worker:
                worker_ids.add(worker)
    if len(worker_ids) < 2:
        failures.append("both physical workers did not contribute")
    if failures:
        raise AssertionError("; ".join(failures))
    return {
        "catalog_targets": sum(
            len(mission.catalog_ledger.targets)
            for mission in missions
            if mission.catalog_ledger is not None
        ),
        "rail_networks": len(rail_networks),
        "workers": sorted(worker_ids),
    }


def steam_library_paths_from_vdf(text: str) -> tuple[Path, ...]:
    paths: list[Path] = []
    for match in re.finditer(r'"path"\s+"([^"]+)"', text):
        path = Path(match.group(1).replace("\\\\", "\\"))
        if path not in paths:
            paths.append(path)
    return tuple(paths)


def steam_install_paths() -> tuple[Path, ...]:
    roots: list[Path] = []
    configured = os.environ.get("STEAM_PATH", "").strip()
    if configured:
        roots.append(Path(configured))
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            roots.append(Path(winreg.QueryValueEx(key, "SteamPath")[0]))
    except (ImportError, FileNotFoundError, OSError):
        pass
    program_files_x86 = os.environ.get("PROGRAMFILES(X86)", "").strip()
    if program_files_x86:
        roots.append(Path(program_files_x86) / "Steam")
    roots.append(Path(r"C:\Program Files (x86)\Steam"))

    libraries: list[Path] = []
    for root in roots:
        if root not in libraries:
            libraries.append(root)
        library_file = root / "steamapps" / "libraryfolders.vdf"
        try:
            library_text = library_file.read_text(encoding="utf-8")
        except OSError:
            continue
        for library in steam_library_paths_from_vdf(library_text):
            if library not in libraries:
                libraries.append(library)
    return tuple(libraries)


def find_factorio_client() -> Path | None:
    configured = os.environ.get("FACTORIO_CLIENT", "").strip()
    candidates = [
        Path(configured) if configured else None,
        *(
            library / "steamapps" / "common" / "Factorio" / "bin" / "x64"
            / "factorio.exe"
            for library in steam_install_paths()
        ),
        Path(r"C:\Program Files\Factorio\bin\x64\factorio.exe"),
    ]
    return next(
        (
            candidate
            for candidate in candidates
            if candidate is not None and candidate.exists()
        ),
        None,
    )


def factorio_client_command(
    client: Path,
    mod_directory: Path | None = None,
) -> list[str]:
    command = [str(client)]
    if mod_directory is not None:
        command.extend(
            [
                "--mod-directory",
                str(mod_directory.resolve()),
            ]
        )
    command.extend(
        [
            "--mp-connect",
            f"127.0.0.1:{GAME_PORT}",
        ]
    )
    return command


def open_factorio_client(mod_directory: Path | None = None) -> None:
    client = find_factorio_client()
    if client is None:
        raise RuntimeError(
            "Factorio client was not found; set FACTORIO_CLIENT to factorio.exe"
        )
    subprocess.Popen(
        factorio_client_command(client, mod_directory),
        cwd=client.parent,
    )


def prepare_resume(scenario: HeadlessScenario, save_name: str) -> Path:
    save = scenario.saves / f"{save_name}.zip"
    database = scenario.artifact_dir / "legacy-campaign.sqlite3"
    if not save.exists():
        raise RuntimeError(f"resume save does not exist: {save}")
    if not database.exists():
        raise RuntimeError(f"resume database does not exist: {database}")
    scenario.mods.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        PRODUCTION_MOD,
        scenario.mods / PRODUCTION_MOD.name,
        dirs_exist_ok=True,
    )
    shutil.copytree(
        TEST_HELPER_MOD,
        scenario.mods / TEST_HELPER_MOD.name,
        dirs_exist_ok=True,
    )
    shutil.copy2(
        FIXTURES / scenario.mod_list_name,
        scenario.mods / "mod-list.json",
    )
    return save


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=("Run the base-only physical Factorio 1.0 compatibility campaign.")
    )
    parser.add_argument(
        "--image",
        default="factoriotools/factorio:2.0.77",
    )
    parser.add_argument(
        "--artifact-dir",
        type=Path,
        default=Path("artifacts/headless-legacy-campaign"),
        help=(
            "Directory for saves, SQLite state, logs, and results. Relative "
            "paths are resolved from the repository root."
        ),
    )
    parser.add_argument("--rcon-port", type=int, default=27040)
    parser.add_argument("--timeout", type=float, default=14_400)
    parser.add_argument("--stall-timeout", type=float, default=600)
    parser.add_argument("--keep-container", action="store_true")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--open-client", action="store_true")
    parser.add_argument("--stage-only", action="store_true")
    parser.add_argument(
        "--resume",
        action="store_true",
        help=(
            "Resume the preserved campaign save and SQLite state instead "
            "of creating a new fixture."
        ),
    )
    parser.add_argument(
        "--resume-save",
        default="fc-60spm",
        help="Save name inside the campaign artifact directory.",
    )
    parser.add_argument(
        "--repair-rail-wait-conditions",
        action="store_true",
        help=(
            "Repair the already-approved diagnostic rail fixture before "
            "resuming. This helper-only migration is forbidden in fresh "
            "acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-stale-science",
        action="store_true",
        help=(
            "Complete only legally queued research in a stale resumed "
            "fixture. This helper-only recovery is forbidden in fresh "
            "acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-stale-power",
        action="store_true",
        help=(
            "Bridge saturated pole networks in an already-built diagnostic "
            "fixture. This helper-only recovery is forbidden in fresh "
            "acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-stale-output",
        action="store_true",
        help=(
            "Clear pre-verification products from an already-full diagnostic "
            "managed buffer. This helper-only recovery is forbidden in fresh "
            "acceptance runs."
        ),
    )
    parser.add_argument(
        "--retry-stale-verification",
        action="store_true",
        help=(
            "Restart the measurement window for an already-built diagnostic "
            "fixture that reached its verification deadline. This helper-only "
            "recovery is forbidden in fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-inactive-flow-filters",
        action="store_true",
        help=(
            "Activate approved inserter filters and remove off-contract belt "
            "contents from an already-blocked diagnostic fixture. This "
            "helper-only recovery is forbidden in fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-stale-batch-supplies",
        action="store_true",
        help=(
            "Pause completed replenishment factories and release their input "
            "allocations in a stale resumed fixture. This helper-only "
            "recovery is forbidden in fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-capacity-bootstrap",
        action="store_true",
        help=(
            "Discard an unstarted blocked capacity-mining proposal and restore "
            "the fixture's corrected starter drill stock. This helper-only "
            "recovery is forbidden in fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--rollback-capacity-stage",
        action="store_true",
        help=(
            "Remove and refund the stage-052 diagnostic layout, including a "
            "completed layout while the mission is strategy-paused, before "
            "resetting that stage. This helper-only recovery is "
            "forbidden in fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--rollback-science-lab-stage",
        action="store_true",
        help=(
            "Rewind zero-progress mission research, then remove and refund "
            "the completed stage-065 diagnostic lab layout. This helper-only "
            "recovery is forbidden in fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-stale-research-cache",
        action="store_true",
        help=(
            "Clear a stale queue-research response from an empty paused "
            "diagnostic mission stage. This helper-only recovery is "
            "forbidden in fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-rail-bootstrap",
        action="store_true",
        help=(
            "Expand the undersized diagnostic material grant and restore "
            "electric drills needed by stage 067. This helper-only recovery "
            "is forbidden in fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--rollback-rail-stage",
        action="store_true",
        help=(
            "Remove and refund a partially executed diagnostic stage-067 rail "
            "layout before recompiling it. This helper-only recovery is "
            "forbidden in fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-orphan-rail-rollback",
        action="store_true",
        help=(
            "Remove unoccupied rail segments left by the older diagnostic "
            "rollback ordering. This helper-only recovery is forbidden in "
            "fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-stale-worker-path",
        action="store_true",
        help=(
            "Retry a path request that timed out in an already-blocked "
            "diagnostic fixture. This helper-only recovery is forbidden in "
            "fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-sealed-worker-access",
        action="store_true",
        help=(
            "Relocate one worker across obsolete sealed infrastructure in "
            "an already-blocked diagnostic fixture. This helper-only "
            "recovery is forbidden in fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-sealed-input-endpoints",
        action="store_true",
        help=(
            "Relocate legacy managed-output chests that predate extraction "
            "corridor contracts. This helper-only recovery is forbidden in "
            "fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--prepare-diagnostic-expansion",
        action="store_true",
        help=(
            "Clear the remaining deterministic campaign fixture cells while "
            "preserving authoritative inputs. This helper-only recovery is "
            "forbidden in fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--repair-stale-intermediate-flow",
        action="store_true",
        help=(
            "Drain stranded intermediate buffers in an already-built "
            "diagnostic fixture. This helper-only recovery is forbidden in "
            "fresh acceptance runs."
        ),
    )
    parser.add_argument(
        "--architecture",
        choices=[
            FactoryArchitecture.AUTO.value,
            FactoryArchitecture.HYBRID_RAIL.value,
            FactoryArchitecture.RAIL_CITY_BLOCK.value,
            FactoryArchitecture.MAIN_BUS.value,
        ],
        default=FactoryArchitecture.HYBRID_RAIL.value,
    )
    parser.add_argument(
        "--speed",
        type=int,
        choices=[1, 4, 10, 64],
        default=4,
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    artifact_dir = args.artifact_dir
    if not artifact_dir.is_absolute():
        artifact_dir = ROOT / artifact_dir
    artifact_dir = artifact_dir.resolve()
    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        artifact_dir,
        args.keep_container,
        game_port=GAME_PORT if args.watch else None,
        mod_list_name="mod-list-base.json",
        server_settings_name=(
            "server-settings-watch.json" if args.watch else "server-settings.json"
        ),
        container_label="legacy-campaign",
    )
    store: CompanionStateStore | None = None
    bridge = None
    result: dict[str, Any] = {}
    try:
        previous_result: dict[str, Any] = {}
        result_path = artifact_dir / "result.json"
        if args.resume and result_path.exists():
            previous_result = json.loads(result_path.read_text(encoding="utf-8"))
        if args.resume:
            scenario.start(prepare_resume(scenario, args.resume_save))
            fixture = dict(previous_result.get("fixture") or {})
        else:
            scenario.prepare()
            scenario.start(scenario.create_save())
            fixture = prepare_world(scenario, speed=args.speed)
        if args.watch:
            watch = scenario.remote(
                "factorio_companion_test_helper",
                "watch",
                {"speed": args.speed},
            )
            if not watch.get("ok"):
                raise RuntimeError(f"spectator mode failed: {watch}")
            print(
                "Spectator server ready at 127.0.0.1:34197 "
                f"(fixed speed {args.speed}).",
                flush=True,
            )
            if args.open_client:
                open_factorio_client(scenario.mods)
        bridge = scenario.bridge()
        store = CompanionStateStore(artifact_dir / "legacy-campaign.sqlite3")
        diagnostic_repairs: dict[str, Any] = dict(
            previous_result.get("diagnostic_repairs") or {}
        )
        if args.prepare_diagnostic_expansion:
            if not args.resume:
                raise RuntimeError(
                    "--prepare-diagnostic-expansion requires --resume"
                )
            expansions = []
            for left_top, right_bottom in CAMPAIGN_AREAS:
                if left_top == (-256, -768):
                    continue
                expansions.append(
                    mutate(
                        scenario,
                        {
                            "action": "prepare_campaign_area",
                            "surface": "nauvis",
                            "force": "player",
                            "left_top": {
                                "x": left_top[0],
                                "y": left_top[1],
                            },
                            "right_bottom": {
                                "x": right_bottom[0],
                                "y": right_bottom[1],
                            },
                            "game_speed": args.speed,
                            "peaceful": True,
                            "preserve_inputs": True,
                        },
                    )
                )
            diagnostic_repairs["campaign_expansion"] = expansions
            print(
                "Prepared the remaining deterministic campaign expansion "
                f"cells ({sum(int(value.get('tiles', 0)) for value in expansions)} tiles).",
                flush=True,
            )
        if args.repair_rail_wait_conditions:
            if not args.resume:
                raise RuntimeError("--repair-rail-wait-conditions requires --resume")
            rail_tasks = [
                task
                for task in bridge.tasks()
                if task.mission_stage_id == "stage-067-remote-resource-rail"
            ]
            if len(rail_tasks) != 1:
                raise RuntimeError(
                    "diagnostic rail repair requires exactly one rail task"
                )
            diagnostic_repairs["rail_wait_conditions"] = mutate(
                scenario,
                {
                    "action": "repair_rail_wait_conditions",
                    "task_id": rail_tasks[0].id,
                },
            )
            print(
                "Applied helper-gated rail wait-condition repair to "
                f"{rail_tasks[0].id}.",
                flush=True,
            )
        if args.repair_stale_science and not args.resume:
            raise RuntimeError("--repair-stale-science requires --resume")
        if args.repair_stale_power:
            if not args.resume:
                raise RuntimeError("--repair-stale-power requires --resume")
            power_tasks = [
                task
                for task in bridge.tasks()
                if "no usable power" in (task.blocker or "")
            ]
            if len(power_tasks) != 1:
                raise RuntimeError(
                    "diagnostic power repair requires exactly one blocked power task"
                )
            diagnostic_repairs["stale_power_networks"] = mutate(
                scenario,
                {
                    "action": "repair_stale_power_networks",
                    "task_id": power_tasks[0].id,
                },
            )
            print(
                "Applied helper-gated stale power-network repair to "
                f"{power_tasks[0].id}.",
                flush=True,
            )
        if args.repair_stale_output:
            if not args.resume:
                raise RuntimeError("--repair-stale-output requires --resume")
            output_tasks = [
                task
                for task in bridge.tasks()
                if "output blocked" in (task.blocker or "")
            ]
            if len(output_tasks) != 1:
                raise RuntimeError(
                    "diagnostic output repair requires exactly one blocked "
                    "output task"
                )
            diagnostic_repairs["stale_output_buffers"] = mutate(
                scenario,
                {
                    "action": "repair_stale_output_buffers",
                    "task_id": output_tasks[0].id,
                },
            )
            print(
                "Applied helper-gated stale output-buffer recovery to "
                f"{output_tasks[0].id}.",
                flush=True,
            )
        if args.repair_inactive_flow_filters:
            if not args.resume:
                raise RuntimeError(
                    "--repair-inactive-flow-filters requires --resume"
                )
            flow_tasks = [
                task
                for task in bridge.tasks()
                if (task.blocker or "").startswith("verification deadline:")
            ]
            if len(flow_tasks) != 1:
                raise RuntimeError(
                    "diagnostic flow-filter repair requires exactly one "
                    "deadline-blocked task"
                )
            diagnostic_repairs["inactive_flow_filters"] = mutate(
                scenario,
                {
                    "action": "repair_inactive_flow_filters",
                    "task_id": flow_tasks[0].id,
                },
            )
            print(
                "Applied helper-gated material-flow filter recovery to "
                f"{flow_tasks[0].id}.",
                flush=True,
            )
        if args.retry_stale_verification:
            if not args.resume:
                raise RuntimeError(
                    "--retry-stale-verification requires --resume"
                )
            verification_tasks = [
                task
                for task in bridge.tasks()
                if (task.blocker or "").startswith("verification deadline:")
            ]
            if len(verification_tasks) != 1:
                raise RuntimeError(
                    "diagnostic verification retry requires exactly one "
                    "deadline-blocked task"
                )
            diagnostic_repairs["stale_verification_window"] = mutate(
                scenario,
                {
                    "action": "retry_stale_verification_window",
                    "task_id": verification_tasks[0].id,
                },
            )
            print(
                "Applied helper-gated verification-window retry to "
                f"{verification_tasks[0].id}.",
                flush=True,
            )
        if args.repair_stale_batch_supplies:
            if not args.resume:
                raise RuntimeError(
                    "--repair-stale-batch-supplies requires --resume"
                )
            diagnostic_repairs["stale_batch_supplies"] = mutate(
                scenario,
                {"action": "repair_stale_batch_supplies"},
            )
            print(
                "Applied helper-gated batch-supply allocation recovery.",
                flush=True,
            )
        if args.rollback_capacity_stage:
            if not args.resume:
                raise RuntimeError("--rollback-capacity-stage requires --resume")
            capacity_tasks = [
                task
                for task in bridge.tasks()
                if (
                    task.mission_stage_id == "stage-052-capacity-mining"
                    and task.status
                    in (
                        TaskStatus.ACTIVE,
                        TaskStatus.WORKING,
                        TaskStatus.BLOCKED,
                        TaskStatus.COMPLETE,
                    )
                )
            ]
            if len(capacity_tasks) != 1:
                raise RuntimeError(
                    "capacity-stage rollback requires exactly one active, "
                    "working, or blocked stage-052 task"
                )
            diagnostic_repairs["capacity_stage_rollback"] = mutate(
                scenario,
                {
                    "action": "rollback_started_fixture_stage",
                    "task_id": capacity_tasks[0].id,
                    "stage_id": "stage-052-capacity-mining",
                    "allow_completed": True,
                },
            )
            print(
                "Rolled back and refunded the partially executed diagnostic "
                f"capacity-mining task {capacity_tasks[0].id}.",
                flush=True,
            )
        if args.rollback_science_lab_stage:
            if not args.resume:
                raise RuntimeError(
                    "--rollback-science-lab-stage requires --resume"
                )
            lab_tasks = [
                task
                for task in bridge.tasks()
                if (
                    task.mission_stage_id
                    == "stage-065-logistic-science-pack-labs"
                    and task.status == TaskStatus.COMPLETE
                )
            ]
            if len(lab_tasks) != 1:
                raise RuntimeError(
                    "science-lab rollback requires exactly one completed "
                    "stage-065 task"
                )
            lab_task = lab_tasks[0]
            rewind = mutate(
                scenario,
                {
                    "action": "rewind_unproductive_fixture_research",
                    "task_id": lab_task.id,
                    "research_stage_id": "stage-066-research-railway",
                },
            )
            rollback = mutate(
                scenario,
                {
                    "action": "rollback_started_fixture_stage",
                    "task_id": lab_task.id,
                    "stage_id": "stage-065-logistic-science-pack-labs",
                    "allow_completed": True,
                },
            )
            diagnostic_repairs["science_lab_stage_rollback"] = {
                "rewind": rewind,
                "rollback": rollback,
            }
            print(
                "Rewound zero-progress railway research and rolled back "
                f"diagnostic science-lab task {lab_task.id}.",
                flush=True,
            )
        if args.repair_stale_research_cache:
            if not args.resume:
                raise RuntimeError(
                    "--repair-stale-research-cache requires --resume"
                )
            civilian_id = str(
                previous_result.get("civilian_mission_id")
                or "fc-mission-1000001"
            )
            diagnostic_repairs["stale_research_cache"] = mutate(
                scenario,
                {
                    "action": "clear_fixture_research_cache",
                    "mission_id": civilian_id,
                    "stage_id": "stage-066-research-railway",
                },
            )
            print(
                "Cleared the stale diagnostic railway-research response.",
                flush=True,
            )
        if args.repair_rail_bootstrap:
            if not args.resume:
                raise RuntimeError("--repair-rail-bootstrap requires --resume")
            civilian_id = str(
                previous_result.get("civilian_mission_id")
                or "fc-mission-1000001"
            )
            mission = next(
                value
                for value in bridge.missions()
                if value.spec.id == civilian_id
            )
            expanded_budget = {
                **mission.envelope.material_budget,
                "electric-mining-drill": 2000,
                "fast-inserter": 20000,
                "inserter": 20000,
                "long-handed-inserter": 10000,
                "medium-electric-pole": 20000,
                "steel-chest": 10000,
                "transport-belt": 100000,
            }
            revised_envelope = replace(
                mission.envelope,
                material_budget=expanded_budget,
            )
            budget = mutate(
                scenario,
                {
                    "action": "expand_fixture_material_budget",
                    "mission_id": civilian_id,
                    "stage_id": "stage-067-remote-resource-rail",
                    "material_budget": expanded_budget,
                    "envelope_hash": revised_envelope.envelope_hash,
                },
            )
            logistics = bridge.observe(
                "logistics",
                force="player",
                surface="nauvis",
            ).data
            raw_supplies = logistics.get("supply_chests") or []
            supplies = (
                list(raw_supplies.get("player") or [])
                if isinstance(raw_supplies, dict)
                else list(raw_supplies)
            )
            if not supplies:
                raise RuntimeError(
                    "rail bootstrap repair found no registered supply chest"
                )
            target_supply = min(
                supplies,
                key=lambda supply: (
                    len(supply.get("inventory") or {}),
                    sum(
                        int(value)
                        for value in (supply.get("inventory") or {}).values()
                    ),
                    float((supply.get("position") or {}).get("y", 0)),
                    float((supply.get("position") or {}).get("x", 0)),
                ),
            )
            stock = mutate(
                scenario,
                {
                    "action": "add_supply_items",
                    "surface": "nauvis",
                    "force": "player",
                    "entity": str(
                        target_supply.get("name") or "steel-chest"
                    ),
                    "position": dict(target_supply["position"]),
                    "items": {
                        "electric-mining-drill": 400,
                        "fast-inserter": 400,
                        "steel-chest": 400,
                    },
                },
            )
            diagnostic_repairs["rail_bootstrap"] = {
                "budget": budget,
                "stock": stock,
            }
            print(
                "Expanded the diagnostic rail budget and restored the "
                "stage-067 drill, chest, and inserter stock.",
                flush=True,
            )
        if args.rollback_rail_stage:
            if not args.resume:
                raise RuntimeError("--rollback-rail-stage requires --resume")
            rail_tasks = [
                task
                for task in bridge.tasks()
                if (
                    task.mission_stage_id == "stage-067-remote-resource-rail"
                    and task.status
                    in (
                        TaskStatus.ACTIVE,
                        TaskStatus.WORKING,
                        TaskStatus.BLOCKED,
                    )
                )
            ]
            if len(rail_tasks) != 1:
                raise RuntimeError(
                    "rail-stage rollback requires exactly one active, "
                    "working, or blocked stage-067 task"
                )
            diagnostic_repairs["rail_stage_rollback"] = mutate(
                scenario,
                {
                    "action": "rollback_started_fixture_stage",
                    "task_id": rail_tasks[0].id,
                    "stage_id": "stage-067-remote-resource-rail",
                },
            )
            print(
                "Rolled back and refunded the partial diagnostic rail task "
                f"{rail_tasks[0].id}.",
                flush=True,
            )
        if args.repair_orphan_rail_rollback:
            if not args.resume:
                raise RuntimeError(
                    "--repair-orphan-rail-rollback requires --resume"
                )
            civilian_id = str(
                previous_result.get("civilian_mission_id")
                or "fc-mission-1000001"
            )
            context = bridge.site_context(
                "nauvis",
                "player",
                {"x": 0, "y": -512},
                384,
            )
            rail_positions = sorted(
                (
                    dict(value["position"])
                    for value in context.get("blockers", [])
                    if str(value.get("name", "")) == "straight-rail"
                ),
                key=lambda position: (
                    float(position.get("y", 0)),
                    float(position.get("x", 0)),
                ),
            )
            if not rail_positions:
                raise RuntimeError(
                    "orphan-rail repair found no diagnostic rail segments"
                )
            repairs = []
            for offset in range(0, len(rail_positions), 64):
                repairs.append(
                    mutate(
                        scenario,
                        {
                            "action": "remove_orphan_fixture_rails",
                            "mission_id": civilian_id,
                            "stage_id": "stage-067-remote-resource-rail",
                            "surface": "nauvis",
                            "positions": rail_positions[offset : offset + 64],
                        },
                    )
                )
            diagnostic_repairs["orphan_rail_rollback"] = repairs
            print(
                f"Removed {len(rail_positions)} orphaned diagnostic rail "
                "segments.",
                flush=True,
            )
        if args.repair_capacity_bootstrap:
            if not args.resume:
                raise RuntimeError(
                    "--repair-capacity-bootstrap requires --resume"
                )
            capacity_tasks = [
                task
                for task in bridge.tasks()
                if (
                    task.mission_stage_id == "stage-052-capacity-mining"
                    and task.status == TaskStatus.BLOCKED
                )
            ]
            if len(capacity_tasks) > 1:
                raise RuntimeError(
                    "capacity-bootstrap repair found more than one blocked "
                    "stage-052 task"
                )
            if capacity_tasks:
                reset = mutate(
                    scenario,
                    {
                        "action": "reset_unstarted_blocked_stage",
                        "task_id": capacity_tasks[0].id,
                    },
                )
            else:
                pending_stages = [
                    stage
                    for mission in bridge.missions()
                    for stage in mission.stages
                    if (
                        stage.id == "stage-052-capacity-mining"
                        and stage.status.value == "pending"
                        and not stage.plan_ids
                    )
                ]
                if len(pending_stages) != 1:
                    raise RuntimeError(
                        "capacity-bootstrap repair found neither a blocked "
                        "proposal nor one already-reset pending stage"
                    )
                reset = {
                    "ok": True,
                    "already_reset": True,
                    "stage_id": pending_stages[0].id,
                }
            logistics = bridge.observe(
                "logistics",
                force="player",
                surface="nauvis",
            ).data
            raw_supplies = logistics.get("supply_chests") or []
            if isinstance(raw_supplies, dict):
                supplies = list(raw_supplies.get("player") or [])
            else:
                supplies = list(raw_supplies)
            drill_supplies = [
                supply
                for supply in supplies
                if int(
                    (supply.get("inventory") or {}).get(
                        "electric-mining-drill",
                        0,
                    )
                )
                > 0
            ]
            if not drill_supplies:
                raise RuntimeError(
                    "capacity-bootstrap repair could not find the fixture's "
                    "electric-mining-drill supply chest"
                )
            existing = sum(
                int(
                    (supply.get("inventory") or {}).get(
                        "electric-mining-drill",
                        0,
                    )
                )
                for supply in supplies
            )
            deficit = max(
                0,
                STARTER_STOCK["electric-mining-drill"] - existing,
            )
            restored: dict[str, Any] = {
                "ok": True,
                "inserted": {},
            }
            if deficit:
                target_supply = sorted(
                    drill_supplies,
                    key=lambda supply: (
                        float((supply.get("position") or {}).get("y", 0)),
                        float((supply.get("position") or {}).get("x", 0)),
                        int(supply.get("unit_number", 0) or 0),
                    ),
                )[0]
                restored = mutate(
                    scenario,
                    {
                        "action": "add_supply_items",
                        "surface": "nauvis",
                        "force": "player",
                        "entity": str(
                            target_supply.get("name") or "steel-chest"
                        ),
                        "position": dict(target_supply["position"]),
                        "items": {
                            "electric-mining-drill": deficit,
                        },
                    },
                )
            diagnostic_repairs["capacity_bootstrap"] = {
                "reset": reset,
                "existing_drills": existing,
                "target_drills": STARTER_STOCK["electric-mining-drill"],
                "restored": restored,
            }
            print(
                "Reset the unstarted capacity-mining proposal and restored "
                f"{deficit} starter drills.",
                flush=True,
            )
        if args.repair_stale_worker_path:
            if not args.resume:
                raise RuntimeError(
                    "--repair-stale-worker-path requires --resume"
                )
            path_tasks = [
                task
                for task in bridge.tasks()
                if (
                    "could not path" in (task.blocker or "")
                    or "path request" in (task.blocker or "")
                    or "remained stuck" in (task.blocker or "")
                )
            ]
            if len(path_tasks) != 1:
                raise RuntimeError(
                    "diagnostic path repair requires exactly one blocked "
                    "worker-path task"
                )
            diagnostic_repairs["stale_worker_path"] = mutate(
                scenario,
                {
                    "action": "repair_stale_worker_path",
                    "task_id": path_tasks[0].id,
                },
            )
            print(
                "Applied helper-gated stale worker-path retry to "
                f"{path_tasks[0].id}.",
                flush=True,
            )
        if args.repair_sealed_worker_access:
            if not args.resume:
                raise RuntimeError(
                    "--repair-sealed-worker-access requires --resume"
                )
            sealed_tasks = [
                task
                for task in bridge.tasks()
                if (
                    "could not path" in (task.blocker or "")
                    or "no physical approach" in (task.blocker or "")
                )
            ]
            if len(sealed_tasks) != 1:
                raise RuntimeError(
                    "diagnostic sealed-access repair requires exactly one "
                    "blocked worker-path task"
                )
            repairs = diagnostic_repairs.setdefault(
                "sealed_worker_access",
                [],
            )
            repairs.append(
                mutate(
                    scenario,
                    {
                        "action": "repair_sealed_worker_access",
                        "task_id": sealed_tasks[0].id,
                    },
                )
            )
            print(
                "Applied helper-gated sealed worker-access relocation to "
                f"{sealed_tasks[0].id}.",
                flush=True,
            )
        if args.repair_sealed_input_endpoints:
            if not args.resume:
                raise RuntimeError(
                    "--repair-sealed-input-endpoints requires --resume"
                )
            current_missions = bridge.missions()
            civilian_id = str(
                previous_result.get("civilian_mission_id", "")
            )
            repair_mission = next(
                mission
                for mission in current_missions
                if (
                    mission.spec.id == civilian_id
                    or (
                        not civilian_id
                        and not mission.spec.id.endswith("-military")
                    )
                )
            )
            endpoint_ids = sorted(
                endpoint.id
                for endpoint in bridge.inputs()
                if endpoint.item
                in {"electronic-circuit", "plastic-bar", "sulfur"}
                and any(
                    f"{repair_mission.spec.id}-{stage_id}-" in endpoint.id
                    for stage_id in ("stage-077", "stage-080")
                )
                and endpoint.egress_inserter_position is None
                and endpoint.egress_belt_position is None
            )
            if not endpoint_ids or len(endpoint_ids) > 8:
                raise RuntimeError(
                    "diagnostic sealed-input repair requires 1 to 8 legacy "
                    "stage-077 or stage-080 managed outputs"
                )
            repairs = diagnostic_repairs.setdefault(
                "sealed_input_endpoints",
                [],
            )
            repairs.append(
                mutate(
                    scenario,
                    {
                        "action": "repair_sealed_input_endpoints",
                        "mission_id": repair_mission.spec.id,
                        "mission_stage_id": repair_mission.current_stage_id,
                        "endpoint_ids": endpoint_ids,
                        "position": {"x": 220.5, "y": -400.5},
                    },
                )
            )
            print(
                "Applied helper-gated extraction-corridor migration to "
                f"{len(endpoint_ids)} legacy managed outputs.",
                flush=True,
            )
        if args.repair_stale_intermediate_flow:
            if not args.resume:
                raise RuntimeError(
                    "--repair-stale-intermediate-flow requires --resume"
                )
            intermediate_tasks = [
                task
                for task in bridge.tasks()
                if "first deficient electronic-circuit" in (task.blocker or "")
            ]
            if len(intermediate_tasks) != 1:
                raise RuntimeError(
                    "diagnostic intermediate-flow repair requires exactly "
                    "one blocked electronic-circuit task"
                )
            diagnostic_repairs["stale_intermediate_flow"] = mutate(
                scenario,
                {
                    "action": "repair_stale_intermediate_flow",
                    "task_id": intermediate_tasks[0].id,
                    "item": "copper-cable",
                    "source_recipe": "copper-cable",
                    "target_recipe": "electronic-circuit",
                },
            )
            print(
                "Applied helper-gated stale intermediate-flow recovery to "
                f"{intermediate_tasks[0].id}.",
                flush=True,
            )
        if args.resume:
            engine = MissionEngine(
                bridge=bridge,
                state_store=store,
            )
            civilian_id = str(previous_result.get("civilian_mission_id", ""))
            military_id = str(previous_result.get("military_mission_id", ""))
            missions = bridge.missions()
            civilian = next(
                mission
                for mission in missions
                if (
                    mission.spec.id == civilian_id
                    or (not civilian_id and not mission.spec.id.endswith("-military"))
                )
            )
            military = next(
                mission
                for mission in missions
                if (
                    mission.spec.id == military_id
                    or (
                        not military_id
                        and mission.spec.id == civilian.spec.linked_military_mission_id
                    )
                )
            )
        else:
            engine, civilian, military = stage_campaign(
                bridge,
                store,
                FactoryArchitecture(args.architecture),
            )
            approve_campaigns(scenario, civilian, military)
        (artifact_dir / "civilian-mission.json").write_text(
            json.dumps(civilian.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        (artifact_dir / "military-mission.json").write_text(
            json.dumps(military.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        result = {
            "scenario": "base-1.0-autonomous-modular-factory",
            "runtime": "Factorio 2.0.77 base-only",
            "architecture": civilian.spec.architecture.value,
            "catalog_profile_hash": civilian.spec.catalog_profile_hash,
            "civilian_mission_id": civilian.spec.id,
            "military_mission_id": military.spec.id,
            "envelope_hash": civilian.envelope.envelope_hash,
            "fixture": fixture,
            "watch": args.watch,
            "resumed": args.resume,
            "speed": args.speed,
            "shortcuts": {
                "instant_complete": False,
                "instant_verify": False,
            },
            "diagnostic_repairs": diagnostic_repairs,
        }
        if not args.stage_only:
            recovery, bridge = drive_campaign(
                scenario,
                bridge,
                store,
                engine,
                civilian.spec.id,
                military.spec.id,
                timeout=args.timeout,
                stall_timeout=args.stall_timeout,
                repair_stale_science=args.repair_stale_science,
            )
            result["recovery"] = recovery
            result["acceptance"] = validate_completion(
                bridge,
                civilian.spec.id,
                military.spec.id,
            )
        else:
            result["status"] = "staged"
        scenario.assert_clean_logs()
        result["status"] = result.get("status", "complete")
        return_code = 0
    except Exception as exc:
        result["status"] = "failed"
        result["error"] = str(exc)
        print(f"Legacy campaign failed: {exc}", file=sys.stderr)
        return_code = 1
    finally:
        if bridge is not None:
            bridge.close()
        if store is not None:
            store.close()
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / "result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        scenario.close()
    print(json.dumps(result, indent=2, sort_keys=True))
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
