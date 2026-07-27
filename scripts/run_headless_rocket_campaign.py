from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.bridge import BridgeError, FactorioBridge
from factorio_companion.copilot_models import (
    MissionStage,
    MissionStageStatus,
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
from factorio_companion.tasks import CompanionTask, StepType, TaskStatus
from scripts.run_headless_60spm import HeadlessScenario
from scripts.run_headless_fluid import mutate


MISSION_EVENT_ID = 99001
ZONE = {
    "left_top": {"x": -128, "y": -256},
    "right_bottom": {"x": 384, "y": 256},
}


def grid(
    x: float,
    y: float,
    columns: int,
    rows: int,
    spacing: float,
) -> list[dict[str, float]]:
    return [
        {
            "x": x + column * spacing,
            "y": y + row * spacing,
        }
        for row in range(rows)
        for column in range(columns)
    ]


def prepare_world(scenario: HeadlessScenario) -> dict[str, Any]:
    prepared = mutate(
        scenario,
        {
            "action": "prepare_campaign_area",
            "surface": "nauvis",
            "force": "player",
            **ZONE,
            "game_speed": 64,
            "peaceful": True,
        },
    )
    starter_technology = mutate(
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
            "left_top": {"x": 48, "y": -144},
            "right_bottom": {"x": 80, "y": -112},
        },
    )
    patches = {
        "iron-ore": grid(-112.5, 168.5, 11, 10, 6),
        "copper-ore": grid(-44.5, 168.5, 10, 6, 6),
        "coal": grid(24.5, 168.5, 8, 6, 6),
        "stone": grid(78.5, 168.5, 8, 6, 6),
        "crude-oil": grid(-112.5, -96.5, 6, 6, 10),
    }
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
                    "amount": 10_000_000,
                    "positions": positions[offset : offset + 64],
                },
            )
            created[name] += len(response.get("positions", []))
    return {
        "prepared": prepared,
        "starter_technologies": list(
            starter_technology.get("technologies", [])
        ),
        "water_tiles": int(water.get("tiles", 0)),
        "resource_entities": created,
    }


def canonical_mission(
    bridge: FactorioBridge,
    mission_id: str,
) -> MissionState:
    return next(
        mission
        for mission in bridge.missions()
        if mission.spec.id == mission_id
    )


def current_stage(mission: MissionState) -> MissionStage | None:
    return next(
        (
            stage
            for stage in mission.stages
            if stage.id == mission.current_stage_id
        ),
        None,
    )


def stage_task(
    bridge: FactorioBridge,
    mission_id: str,
    stage_id: str,
) -> CompanionTask | None:
    matches = [
        task
        for task in bridge.tasks()
        if task.mission_id == mission_id
        and task.mission_stage_id == stage_id
        and task.status != TaskStatus.CANCELLED
    ]
    if not matches:
        return None
    if len(matches) != 1:
        raise AssertionError(
            f"stage {stage_id} has {len(matches)} authoritative tasks"
        )
    return matches[0]


def drive_verification(
    bridge: FactorioBridge,
    task_id: str,
    timeout: float,
) -> CompanionTask:
    deadline = time.monotonic() + timeout
    last_note = ""
    last_reported_at = 0.0
    while time.monotonic() < deadline:
        task = next(item for item in bridge.tasks() if item.id == task_id)
        if task.status == TaskStatus.COMPLETE:
            return task
        if task.status == TaskStatus.BLOCKED:
            raise RuntimeError(
                f"{task.mission_stage_id} blocked: "
                f"{task.blocker or task.progress_note}"
            )
        step = task.next_step()
        if step is None:
            raise RuntimeError(
                f"{task.mission_stage_id} has no current verification step"
            )
        if step.type != StepType.VERIFY:
            raise RuntimeError(
                f"fixture left {task.mission_stage_id} at {step.type.value}, "
                "not verification"
            )
        bridge.worker_step(task.id, step)
        now = time.monotonic()
        if task.progress_note != last_note and (
            "measuring" in task.progress_note
            or "warming" in task.progress_note
        ) and now - last_reported_at >= 2:
            print(
                f"  {task.mission_stage_id}: {task.progress_note}",
                flush=True,
            )
            last_note = task.progress_note
            last_reported_at = now
        time.sleep(0.01)
    raise TimeoutError(
        f"{task_id} did not verify within {timeout:g} seconds"
    )


def fast_forward_production_verification(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    task: CompanionTask,
    timeout: float,
) -> CompanionTask:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = mutate(
            scenario,
            {
                "action": "instant_verify",
                "task_id": task.id,
            },
        )
        if result.get("ok"):
            return next(item for item in bridge.tasks() if item.id == task.id)
        if not result.get("pending"):
            raise RuntimeError(
                f"{task.mission_stage_id} fixture verification failed: "
                f"{result.get('error', result)}"
            )
        time.sleep(0.05)
    raise TimeoutError(
        f"{task.id} fixture verification did not settle within "
        f"{timeout:g} seconds"
    )


def stage_record(
    scenario: HeadlessScenario,
    store: CompanionStateStore,
    stage: MissionStage,
    task: CompanionTask,
) -> dict[str, Any]:
    if not stage.plan_ids:
        raise AssertionError(f"{stage.id} completed without a plan")
    plan = store.load_plan(stage.plan_ids[-1])
    if plan is None:
        raise AssertionError(f"SQLite did not retain {stage.plan_ids[-1]}")
    if plan.revision_hash != task.revision_hash:
        raise AssertionError(
            f"{stage.id} plan/task hashes differ: "
            f"{plan.revision_hash} != {task.revision_hash}"
        )
    if plan.mission_envelope_hash == "":
        raise AssertionError(f"{stage.id} has no mission envelope binding")
    report = scenario.remote(
        "factorio_companion_test_helper",
        "report",
        task.id,
    )
    return {
        "stage_id": stage.id,
        "domain": str(stage.verification.get("domain", "")),
        "plan_id": plan.plan_id,
        "planner_version": plan.planner_version,
        "revision_hash": plan.revision_hash,
        "capability_fingerprint": str(
            plan.mission_quote.get("capability_fingerprint", "")
        ),
        "actions": len(plan.actions),
        "built_actions": int(report.get("built_actions", 0)),
        "committed_actions": int(report.get("committed_actions", 0)),
        "committed_by_worker": dict(
            report.get("committed_by_worker", {})
        ),
        "measured_rates": dict(report.get("measured_rates", {})),
        "progress_note": task.progress_note,
    }


def build_mission(
    bridge: FactorioBridge,
    engine: MissionEngine,
) -> MissionState:
    tick = int(bridge.ping()["tick"])
    player = PlayerSnapshot(
        1,
        "headless-rocket-campaign-fixture",
        "player",
        "nauvis",
        Position(0, 0),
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
            "player_index": 1,
            "player_name": player.name,
            "force": player.force,
            "surface": player.surface,
            "position": player.position.to_dict(),
            "text": "Launch one rocket from raw Nauvis resources.",
        },
    )
    decision = ReasonerDecision(
        intent="create_mission",
        reply="I will manage this as one bounded mission.",
        skill="",
        title="Launch a rocket",
        mission_kind="rocket_launch",
        mission_objective="Launch one rocket from raw Nauvis resources.",
        completion_target="rocket-launch",
        completion_amount=1,
        mission_surface="nauvis",
        allow_research=True,
    )
    return engine.stage_from_decision(event, snapshot, decision)


def run_campaign(
    scenario: HeadlessScenario,
    timeout: float,
    *,
    live_production: bool = False,
    stop_after_stage: str = "",
) -> dict[str, Any]:
    bridge = scenario.bridge()
    database = scenario.artifact_dir / "campaign-supervisor.sqlite"
    store = CompanionStateStore(str(database))
    engine = MissionEngine(bridge=bridge, state_store=store)
    mission = build_mission(bridge, engine)
    mission_id = mission.spec.id
    (scenario.artifact_dir / "mission-draft.json").write_text(
        json.dumps(mission.to_dict(), indent=2, sort_keys=True),
        encoding="utf-8",
    )
    approval = scenario.remote(
        "factorio_companion_test_helper",
        "approve_mission",
        mission_id,
    )
    if not approval.get("ok"):
        raise AssertionError(
            f"synthetic mission approval failed: {approval}"
        )

    initial_capabilities = bridge.capabilities("player")
    initial_researched = sorted(
        technology.name
        for technology in bridge.technologies("player")
        if technology.researched
    )
    construction_results: list[dict[str, Any]] = []
    research_results: list[dict[str, Any]] = []
    completed_task_ids: set[str] = set()
    service_restart = False
    save_reload = False
    deadline = time.monotonic() + timeout

    try:
        while time.monotonic() < deadline:
            mission = canonical_mission(bridge, mission_id)
            if mission.status == MissionStatus.COMPLETE:
                break
            if mission.status in {
                MissionStatus.BLOCKED,
                MissionStatus.CANCELLED,
            }:
                raise RuntimeError(
                    f"mission {mission.status.value}: {mission.blocker}"
                )
            if mission.status == MissionStatus.PAUSED_STRATEGY:
                summary = store.mission_summary(mission_id) or {}
                scenario.save("fc-rocket-campaign-planning-failure")
                raise RuntimeError(
                    f"{mission.current_stage_id} did not compile: "
                    f"{summary.get('summary', mission.blocker)}"
                )

            mission = engine.advance_mission(mission_id) or mission
            mission = canonical_mission(bridge, mission_id)
            stage = current_stage(mission)
            if stage is None:
                continue
            print(
                f"{stage.id} [{stage.kind}/{stage.status.value}]",
                flush=True,
            )

            if stage.kind == "research":
                if stage.status == MissionStageStatus.PLANNING:
                    summary = store.mission_summary(mission_id) or {}
                    raise RuntimeError(
                        f"{stage.id} remained unplanned: "
                        f"{summary.get('summary', mission.blocker)}"
                    )
                if stage.status == MissionStageStatus.RESEARCHING:
                    before = bridge.capabilities("player").fingerprint
                    if (
                        not save_reload
                        and "chemical-science-pack" in stage.id
                    ):
                        scenario.save_and_reload(
                            "fc-rocket-campaign-mid-research"
                        )
                        bridge = scenario.bridge()
                        engine = MissionEngine(
                            bridge=bridge,
                            state_store=store,
                        )
                        save_reload = True
                    completed = mutate(
                        scenario,
                        {
                            "action": "complete_mission_research",
                            "mission_id": mission_id,
                            "stage_id": stage.id,
                        },
                    )
                    after = bridge.capabilities("player").fingerprint
                    research_results.append(
                        {
                            "stage_id": stage.id,
                            "research_plan_id": str(
                                completed.get("research_plan_id", "")
                            ),
                            "technologies": list(
                                completed.get("technologies", [])
                            ),
                            "changed": list(completed.get("changed", [])),
                            "capability_before": before,
                            "capability_after": after,
                        }
                    )
                    engine.advance_mission(mission_id)
                continue

            task = stage_task(bridge, mission_id, stage.id)
            if task is None:
                if mission.status == MissionStatus.PAUSED_STRATEGY:
                    summary = store.mission_summary(mission_id) or {}
                    scenario.save("fc-rocket-campaign-planning-failure")
                    raise RuntimeError(
                        f"{stage.id} did not compile: "
                        f"{summary.get('summary', mission.blocker)}"
                    )
                continue
            if task.status == TaskStatus.BLOCKED:
                raise RuntimeError(
                    f"{stage.id} blocked: "
                    f"{task.blocker or task.progress_note}"
                )
            if task.id not in completed_task_ids:
                next_step = task.next_step()
                if (
                    task.status != TaskStatus.COMPLETE
                    and next_step is not None
                    and next_step.type != StepType.VERIFY
                ):
                    result = mutate(
                        scenario,
                        {
                            "action": "instant_complete",
                            "task_id": task.id,
                        },
                    )
                    if result.get("next_step") != "verify":
                        raise AssertionError(
                            f"{stage.id} fixture stopped at "
                            f"{result.get('next_step')}"
                        )
                verification_timeout = min(
                    240,
                    max(30, deadline - time.monotonic()),
                )
                if task.verification.get("targets") and not live_production:
                    task = fast_forward_production_verification(
                        scenario,
                        bridge,
                        task,
                        verification_timeout,
                    )
                else:
                    task = drive_verification(
                        bridge,
                        task.id,
                        verification_timeout,
                    )
                canonical = canonical_mission(bridge, mission_id)
                canonical_stage = next(
                    value
                    for value in canonical.stages
                    if value.id == stage.id
                )
                construction_results.append(
                    stage_record(
                        scenario,
                        store,
                        canonical_stage,
                        task,
                    )
                )
                completed_task_ids.add(task.id)
                print(f"  complete: {task.progress_note}", flush=True)

                if stop_after_stage == stage.id:
                    response = bridge.mission_step(mission_id)
                    stopped_mission = MissionState.from_dict(
                        dict(response["mission"])
                    )
                    planning_snapshot = engine._planning_snapshot(
                        stopped_mission
                    )
                    planning_fixture = {
                        "mission": stopped_mission.to_dict(),
                        "capabilities": bridge.capabilities(
                            stopped_mission.spec.force
                        ).to_dict(),
                        "technologies": [
                            technology.to_dict()
                            for technology in bridge.technologies(
                                stopped_mission.spec.force
                            )
                        ],
                        "catalog": bridge.prototype_catalog(
                            stopped_mission.spec.force
                        ),
                        "snapshot": {
                            "tick": planning_snapshot.tick,
                            "players": [
                                {
                                    "index": player.index,
                                    "name": player.name,
                                    "force": player.force,
                                    "surface": player.surface,
                                    "position": player.position.to_dict(),
                                    "inventory": dict(player.inventory),
                                    "pollution": player.pollution,
                                    "nearby_entities": dict(
                                        player.nearby_entities
                                    ),
                                    "nearby_enemies": dict(
                                        player.nearby_enemies
                                    ),
                                }
                                for player in planning_snapshot.players
                            ],
                            "forces": dict(planning_snapshot.forces),
                            "surfaces": list(planning_snapshot.surfaces),
                            "planets": list(planning_snapshot.planets),
                            "paused": planning_snapshot.paused,
                            "tasks": list(planning_snapshot.tasks),
                            "supply_chests": dict(
                                planning_snapshot.supply_chests
                            ),
                            "workers": dict(planning_snapshot.workers),
                            "production": dict(
                                planning_snapshot.production
                            ),
                            "fluids": dict(planning_snapshot.fluids),
                            "power": dict(planning_snapshot.power),
                            "logistics": dict(
                                planning_snapshot.logistics
                            ),
                            "machine_status": dict(
                                planning_snapshot.machine_status
                            ),
                            "platforms": list(
                                planning_snapshot.platforms
                            ),
                            "input_endpoints": list(
                                planning_snapshot.input_endpoints
                            ),
                            "site_context": dict(
                                planning_snapshot.site_context
                            ),
                        },
                    }
                    fixture_path = (
                        scenario.artifact_dir
                        / f"planning-after-{stage.id}.json"
                    )
                    fixture_path.write_text(
                        json.dumps(
                            planning_fixture,
                            indent=2,
                            sort_keys=True,
                        ),
                        encoding="utf-8",
                    )
                    return {
                        "scenario": "rocket-campaign-planning-fixture",
                        "stopped_after_stage": stage.id,
                        "next_stage": stopped_mission.current_stage_id,
                        "planning_fixture": str(fixture_path),
                    }

                if not service_restart and len(construction_results) >= 4:
                    store.close()
                    store = CompanionStateStore(str(database))
                    bridge = scenario.bridge()
                    engine = MissionEngine(
                        bridge=bridge,
                        state_store=store,
                    )
                    service_restart = True
            engine.advance_mission(mission_id)
        else:
            raise TimeoutError(
                f"rocket campaign did not complete within {timeout:g} seconds"
            )

        mission = canonical_mission(bridge, mission_id)
        if mission.status != MissionStatus.COMPLETE:
            raise AssertionError(
                f"campaign stopped at {mission.status.value}"
            )
        incomplete = [
            stage.id
            for stage in mission.stages
            if stage.status != MissionStageStatus.COMPLETE
        ]
        if incomplete:
            raise AssertionError(
                f"mission completed with incomplete stages: {incomplete}"
            )
        if mission.grant is None or (
            mission.grant.envelope_hash
            != mission.envelope.envelope_hash
        ):
            raise AssertionError("mission grant changed during the campaign")
        if not service_restart or not save_reload:
            raise AssertionError(
                "campaign did not exercise both service and save recovery"
            )
        for record in construction_results:
            if (
                record["capability_fingerprint"] == ""
                or record["revision_hash"] == ""
            ):
                raise AssertionError(
                    f"{record['stage_id']} lacks capability/hash binding"
                )
        final_capabilities = bridge.capabilities("player")
        launch_task = next(
            task
            for task in bridge.tasks()
            if task.mission_id == mission_id
            and task.mission_stage_id == "stage-150-rocket-launch"
        )
        launch_report = scenario.remote(
            "factorio_companion_test_helper",
            "report",
            launch_task.id,
        )
        if int(launch_report.get("rockets_launched", 0)) != 1:
            raise AssertionError(
                "the authoritative force launch statistic is not exactly one"
            )
        (scenario.artifact_dir / "mission-final.json").write_text(
            json.dumps(mission.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return {
            "scenario": "rocket-campaign-scripted-model",
            "fixture_mode": (
                "authoritative mission/research/structural contracts with "
                + (
                    "live production windows and fixture-fast-forwarded "
                    "construction travel"
                    if live_production
                    else "fixture-fast-forwarded construction travel and "
                    "production windows"
                )
            ),
            "mission_id": mission_id,
            "mission_status": mission.status.value,
            "mission_envelope_hash": mission.envelope.envelope_hash,
            "mission_grant_hash": mission.grant.envelope_hash,
            "stage_count": len(mission.stages),
            "construction_stage_count": len(construction_results),
            "research_stage_count": len(research_results),
            "initial_researched_technologies": initial_researched,
            "initial_capability_fingerprint": initial_capabilities.fingerprint,
            "final_capability_fingerprint": final_capabilities.fingerprint,
            "capability_changed": (
                initial_capabilities.fingerprint
                != final_capabilities.fingerprint
            ),
            "service_restart": service_restart,
            "save_reload_during_research": save_reload,
            "rockets_launched": int(
                launch_report.get("rockets_launched", 0)
            ),
            "consumed_materials": dict(mission.consumed_materials),
            "consumed_power_kw": mission.consumed_power_kw,
            "consumed_area_tiles": mission.consumed_area_tiles,
            "construction_stages": construction_results,
            "research_stages": research_results,
        }
    finally:
        store.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run the fixture-fast-forwarded, one-grant Nauvis rocket campaign."
        )
    )
    parser.add_argument(
        "--image",
        default="factoriotools/factorio:2.0.77",
    )
    parser.add_argument("--rcon-port", type=int, default=27030)
    parser.add_argument("--timeout", type=float, default=1200)
    parser.add_argument("--keep-container", action="store_true")
    parser.add_argument(
        "--live-production",
        action="store_true",
        help=(
            "Measure every production window live instead of relying on "
            "the helper-only campaign fast-forward."
        ),
    )
    parser.add_argument(
        "--stop-after-stage",
        default="",
        help=(
            "Stop after the named stage and export the next live planning "
            "fixture."
        ),
    )
    args = parser.parse_args()

    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        ROOT / "artifacts" / "headless-rocket-campaign",
        args.keep_container,
    )
    try:
        scenario.prepare()
        scenario.start(scenario.create_save())
        fixture = prepare_world(scenario)
        result = run_campaign(
            scenario,
            args.timeout,
            live_production=args.live_production,
            stop_after_stage=args.stop_after_stage,
        )
        result["fixture"] = fixture
        scenario.assert_clean_logs()
        (scenario.artifact_dir / "result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (
        AssertionError,
        BridgeError,
        RuntimeError,
        TimeoutError,
    ) as exc:
        print(
            f"headless rocket campaign failed: {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        try:
            scenario.close()
        except Exception as exc:
            print(
                f"could not collect headless logs: {exc}",
                file=sys.stderr,
            )


if __name__ == "__main__":
    raise SystemExit(main())
