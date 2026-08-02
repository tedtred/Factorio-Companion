from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.bridge import BridgeError, FactorioBridge
from factorio_companion.copilot_models import (
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
)
from factorio_companion.capabilities.rocket_launch import RocketLaunchCapabilityPlanner
from factorio_companion.mission_engine import (
    RuleBasedMissionStrategist,
)
from factorio_companion.models import PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.procedural_planner import PrototypeCatalog
from factorio_companion.tasks import StepType, TaskStatus
from scripts.run_headless_60spm import HeadlessScenario
from scripts.run_headless_fluid import mutate


def prepare_world(scenario: HeadlessScenario) -> dict:
    mutate(
        scenario,
        {
            "action": "research_technologies",
            "force": "player",
            "technologies": ["rocket-silo"],
        },
    )
    return mutate(
        scenario,
        {
            "action": "create_ready_silo",
            "surface": "nauvis",
            "force": "player",
            "position": {"x": 24, "y": 0},
        },
    )


def make_plan(bridge: FactorioBridge):
    capabilities = bridge.capabilities("player")
    snapshot = WorldSnapshot(
        bridge.ping()["tick"],
        [
            PlayerSnapshot(
                1,
                "headless-rocket-fixture",
                "player",
                "nauvis",
                Position(0, 0),
            )
        ],
        site_context=bridge.site_context(
            "nauvis",
            "player",
            {"x": 0, "y": 0},
            96,
        ),
    )
    spec = MissionSpec(
        "headless-rocket-launch",
        "Launch one prepared rocket through an approved physical worker action.",
        "Approved rocket launch",
        1,
        "player",
    )
    envelope = MissionEnvelope(
        spec.id,
        1,
        "player",
        ("nauvis",),
        (
            {
                "id": "launch-zone",
                "surface": "nauvis",
                "left_top_x": -64,
                "left_top_y": -64,
                "right_bottom_x": 96,
                "right_bottom_y": 96,
            },
        ),
        material_budget={},
        power_budget_kw=1000,
        area_budget_tiles=25600,
    )
    stage = MissionStage(
        "rocket-launch",
        spec.id,
        1,
        "construction",
        "Launch one rocket and verify the force launch statistic.",
        verification={"domain": "rocket-launch"},
    )
    mission = MissionState(spec, envelope, (stage,))
    sketch = RuleBasedMissionStrategist().plan_sketch(
        mission,
        stage,
        capabilities,
        (),
    )
    planner = RocketLaunchCapabilityPlanner(
        mission,
        stage,
        snapshot,
        PrototypeCatalog.from_dict(
            bridge.prototype_catalog("player", page_size=200)
        ),
    )
    supported, reasons = planner.supports(sketch, capabilities)
    if not supported:
        raise RuntimeError("; ".join(reasons))
    return planner.compile(sketch, capabilities), mission


def drive(
    scenario: HeadlessScenario,
    task_id: str,
    timeout: float,
) -> tuple[FactorioBridge, dict[str, bool]]:
    bridge = scenario.bridge()
    deadline = time.monotonic() + timeout
    reconnected_service = False
    reloaded_save = False
    last_progress = 0.0
    while time.monotonic() < deadline:
        task = next(item for item in bridge.tasks() if item.id == task_id)
        if task.status == TaskStatus.COMPLETE:
            return bridge, {
                "service_restart": reconnected_service,
                "save_reload": reloaded_save,
            }
        if task.status == TaskStatus.BLOCKED:
            raise RuntimeError(f"task blocked: {task.blocker or task.progress_note}")
        step = task.next_step()
        if step is None:
            raise RuntimeError("launch task has no next step but is not complete")
        now = time.monotonic()
        if now - last_progress >= 3:
            package = task.work_packages[0] if task.work_packages else {}
            print(
                f"{task.status.value} step={task.current_step} "
                f"package={package.get('status', '-')}/"
                f"{package.get('current_batch', 0)}:"
                f"{package.get('current_action', 0)} | "
                f"{task.progress_note}",
                flush=True,
            )
            last_progress = now

        if step.type == StepType.EXECUTE_PACKAGES:
            package = task.work_packages[0]
            bridge.work_package_step(task.id, str(package["id"]))
            report = scenario.remote(
                "factorio_companion_test_helper",
                "report",
                task_id,
            )
            if report.get("committed_actions") == 1 and not reloaded_save:
                scenario.save_and_reload("fc-rocket-launch-in-flight")
                bridge = scenario.bridge()
                reloaded_save = True
        else:
            bridge.worker_step(task.id, step)
            if step.type == StepType.INSPECT and not reconnected_service:
                bridge = scenario.bridge()
                reconnected_service = True
        time.sleep(0.02)
    raise TimeoutError(
        f"rocket launch workflow did not complete within {timeout:g} seconds"
    )


def assert_acceptance(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    plan,
    task_id: str,
    restarts: dict[str, bool],
) -> dict:
    report = scenario.remote(
        "factorio_companion_test_helper",
        "report",
        task_id,
    )
    if not report.get("ok"):
        raise AssertionError(report.get("error", "fixture report failed"))
    if report["task"]["status"] != "complete":
        raise AssertionError(f"launch task did not complete: {report['task']}")
    if report["committed_actions"] != 1:
        raise AssertionError(
            f"expected one committed launch action, got {report['committed_actions']}"
        )
    if int(report.get("rockets_launched", 0)) < 1:
        raise AssertionError("the force launch statistic did not increase")
    if report["plan"]["approved_revision_hash"] != plan.revision_hash:
        raise AssertionError("approved launch revision hash changed")
    if report["task"]["revision_hash"] != plan.revision_hash:
        raise AssertionError("launch task revision hash changed")
    if not all(restarts.values()):
        raise AssertionError(f"restart exercises were not reached: {restarts}")

    launched_before = int(report["rockets_launched"])
    replay = bridge.work_package_step(task_id, plan.work_packages[0].id)
    if replay.get("status") != "complete":
        raise AssertionError(f"completed launch package replay failed: {replay}")
    time.sleep(0.25)
    after = scenario.remote(
        "factorio_companion_test_helper",
        "report",
        task_id,
    )
    if int(after.get("rockets_launched", 0)) != launched_before:
        raise AssertionError("completed launch package replay launched another rocket")
    return {
        "scenario": "rocket-launch",
        "task_id": task_id,
        "revision_hash": plan.revision_hash,
        "worker_ids": sorted(report.get("committed_by_worker", {})),
        "rockets_launched": launched_before,
        "progress_note": report["task"].get("progress_note", ""),
        "restarts": restarts,
        "idempotent_replay": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the pinned approval-bound rocket launch scenario."
    )
    parser.add_argument(
        "--image",
        default="factoriotools/factorio:2.0.77",
    )
    parser.add_argument("--rcon-port", type=int, default=27020)
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--keep-container", action="store_true")
    args = parser.parse_args()

    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        ROOT / "artifacts" / "headless-rocket-launch",
        args.keep_container,
    )
    try:
        scenario.prepare()
        scenario.start(scenario.create_save())
        ready = prepare_world(scenario)
        if not ready.get("ok"):
            raise AssertionError(f"could not prepare fixture silo: {ready}")
        bridge = scenario.bridge()
        plan, mission = make_plan(bridge)
        (scenario.artifact_dir / "plan.json").write_text(
            json.dumps(plan.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        bridge.stage_mission(mission)
        approval = scenario.remote(
            "factorio_companion_test_helper",
            "approve_mission",
            mission.spec.id,
        )
        if not approval.get("ok"):
            raise AssertionError(f"synthetic mission approval failed: {approval}")
        bridge.stage_plan(plan)
        task_id = plan.to_task().id
        bridge, restarts = drive(scenario, task_id, args.timeout)
        result = assert_acceptance(
            scenario,
            bridge,
            plan,
            task_id,
            restarts,
        )
        scenario.assert_clean_logs()
        (scenario.artifact_dir / "result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (AssertionError, BridgeError, RuntimeError, TimeoutError) as exc:
        print(f"headless rocket launch scenario failed: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            scenario.close()
        except Exception as exc:
            print(f"could not collect headless logs: {exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
