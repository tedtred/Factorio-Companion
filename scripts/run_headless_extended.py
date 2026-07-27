from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from run_headless_60spm import (
    ROOT,
    HeadlessScenario,
    depot_inventory,
    make_plan,
)
from factorio_companion.bridge import FactorioBridge
from factorio_companion.tasks import StepType, TaskStatus


TEST_INTERFACE = "factorio_companion_test_helper"


def task_for(bridge: FactorioBridge, task_id: str):
    return next(task for task in bridge.tasks() if task.id == task_id)


def stage_and_approve(bridge: FactorioBridge, scenario: HeadlessScenario, event_id: int):
    plan = make_plan(bridge, event_id)
    validation = bridge.validate_plan(plan)
    if validation.get("status") != "valid":
        raise AssertionError(f"plan {plan.plan_id} failed validation: {validation}")
    bridge.stage_plan(plan)
    approval = scenario.remote(TEST_INTERFACE, "approve", plan.plan_id)
    if not approval.get("ok"):
        raise AssertionError(f"could not approve {plan.plan_id}: {approval}")
    return plan, plan.to_task().id


def advance_current_step(bridge: FactorioBridge, task_id: str, expected: StepType):
    task = task_for(bridge, task_id)
    step = task.next_step()
    if step is None or step.type != expected:
        raise AssertionError(f"{task_id} expected {expected.value}, got {step}")
    return bridge.worker_step(task_id, step)


def cancel(scenario: HeadlessScenario, task_id: str) -> dict:
    result = scenario.remote(TEST_INTERFACE, "cancel", task_id)
    if not result.get("ok"):
        raise AssertionError(f"fixture cancellation failed: {result}")
    return result


def report(scenario: HeadlessScenario, task_id: str) -> dict:
    result = scenario.remote(TEST_INTERFACE, "report", task_id)
    if not result.get("ok"):
        raise AssertionError(f"fixture report failed: {result}")
    return result


def test_overlap_queue(scenario: HeadlessScenario, bridge: FactorioBridge) -> dict:
    first, first_task = stage_and_approve(bridge, scenario, 61001)
    second, second_task = stage_and_approve(bridge, scenario, 61002)
    if first.entity_previews != second.entity_previews:
        raise AssertionError("overlap fixture plans did not use identical build tiles")

    advance_current_step(bridge, first_task, StepType.INSPECT)
    reserved = advance_current_step(bridge, first_task, StepType.RESERVE_MATERIALS)
    if reserved.get("status") != "complete":
        raise AssertionError(f"first plan did not reserve resources: {reserved}")

    advance_current_step(bridge, second_task, StepType.INSPECT)
    queued = advance_current_step(bridge, second_task, StepType.RESERVE_MATERIALS)
    if queued.get("status") != "working" or "queued behind" not in str(queued.get("message")):
        raise AssertionError(f"overlapping plan was not queued: {queued}")

    first_report = report(scenario, first_task)
    second_report = report(scenario, second_task)
    if (first_report.get("reservation") or {}).get("status") != "active":
        raise AssertionError("first overlap plan did not own an active reservation")
    if second_report.get("reservation") is not None:
        raise AssertionError("queued overlap plan acquired a reservation")
    if any(package.get("assigned_worker") for package in second_report["task"]["work_packages"]):
        raise AssertionError("queued overlap plan shared a package worker")
    if second_report["committed_actions"] != 0 or second_report["built_actions"] != 0:
        raise AssertionError("queued overlap plan mutated shared build tiles")

    cancel(scenario, first_task)
    cancel(scenario, second_task)
    return {
        "first_plan": first.plan_id,
        "second_plan": second.plan_id,
        "queued_message": queued["message"],
    }


def test_post_approval_obstruction(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
) -> dict:
    plan, task_id = stage_and_approve(bridge, scenario, 62001)
    advance_current_step(bridge, task_id, StepType.INSPECT)
    before = depot_inventory(report(scenario, task_id))
    obstruction = scenario.remote(
        TEST_INTERFACE,
        "mutate",
        {"action": "obstruct", "task_id": task_id},
    )
    if not obstruction.get("ok"):
        raise AssertionError(f"could not insert fixture obstruction: {obstruction}")

    blocked = advance_current_step(bridge, task_id, StepType.RESERVE_MATERIALS)
    if blocked.get("status") != "blocked" or "new plan revision" not in str(blocked.get("error")):
        raise AssertionError(f"post-approval obstruction did not block revision: {blocked}")
    after = depot_inventory(report(scenario, task_id))
    if after != before:
        raise AssertionError("obstruction consumed construction materials before blocking")

    cancel(scenario, task_id)
    cleared = scenario.remote(
        TEST_INTERFACE,
        "mutate",
        {"action": "clear_obstructions", "task_id": task_id},
    )
    if not cleared.get("ok") or int(cleared.get("removed", 0)) < 1:
        raise AssertionError(f"fixture obstruction was not removed: {cleared}")
    return {
        "plan": plan.plan_id,
        "affected_action": obstruction["action_id"],
        "affected_item": obstruction["affected_item"],
    }


def test_inventory_rollback_and_cancel(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    timeout: float,
) -> dict:
    plan, task_id = stage_and_approve(bridge, scenario, 63001)
    advance_current_step(bridge, task_id, StepType.INSPECT)
    advance_current_step(bridge, task_id, StepType.RESERVE_MATERIALS)
    before = depot_inventory(report(scenario, task_id))

    filled = scenario.remote(
        TEST_INTERFACE,
        "mutate",
        {"action": "fill_worker", "task_id": task_id},
    )
    if not filled.get("ok"):
        raise AssertionError(f"could not fill package worker inventory: {filled}")
    package_id = plan.work_packages[0].id
    waiting = bridge.work_package_step(task_id, package_id)
    if waiting.get("status") != "working" or "inventory needs space" not in str(waiting.get("message")):
        raise AssertionError(f"full worker did not remain resumable: {waiting}")
    after = depot_inventory(report(scenario, task_id))
    if after != before:
        raise AssertionError("full-inventory withdrawal changed the depot")

    cleared = scenario.remote(
        TEST_INTERFACE,
        "mutate",
        {"action": "clear_worker", "task_id": task_id},
    )
    if not cleared.get("ok"):
        raise AssertionError(f"could not clear package worker inventory: {cleared}")

    deadline = time.monotonic() + timeout
    construction = report(scenario, task_id)
    while construction["committed_actions"] < 8 and time.monotonic() < deadline:
        task = task_for(bridge, task_id)
        if task.status == TaskStatus.BLOCKED:
            raise AssertionError(f"construction blocked before cancellation: {task.blocker}")
        for package in task.work_packages:
            if package.get("status") != "complete":
                bridge.work_package_step(task_id, str(package["id"]))
        time.sleep(0.015)
        construction = report(scenario, task_id)
    if construction["committed_actions"] < 8:
        raise TimeoutError("workers did not build enough entities for cancellation test")

    built_before = construction["built_actions"]
    cancelled = cancel(scenario, task_id)
    if cancelled["task"]["status"] != "cancelled":
        raise AssertionError(f"task did not cancel: {cancelled}")
    after_cancel = report(scenario, task_id)
    if after_cancel["built_actions"] != built_before:
        raise AssertionError("cancellation removed already-built entities")
    if (after_cancel.get("reservation") or {}).get("status") != "cancelled":
        raise AssertionError("cancellation did not release the area/material reservation")
    for worker in after_cancel["workers"].values():
        if worker.get("current_task") == task_id or worker.get("destination") is not None:
            raise AssertionError(f"worker kept moving after cancellation: {worker}")
    if any(
        package.get("status") not in {"complete", "cancelled"}
        for package in after_cancel["task"]["work_packages"]
    ):
        raise AssertionError("cancellation left a package assigned")
    return {
        "plan": plan.plan_id,
        "filled_worker": filled["worker_id"],
        "built_before_cancel": built_before,
        "depot_rollback": "exact",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run extended package safety scenarios.")
    parser.add_argument("--image", default="factoriotools/factorio:2.0.77")
    parser.add_argument("--rcon-port", type=int, default=27019)
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--keep-container", action="store_true")
    args = parser.parse_args()

    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        ROOT / "artifacts" / "headless-extended",
        args.keep_container,
    )
    try:
        scenario.prepare()
        scenario.start(scenario.create_save())
        bridge = scenario.bridge()
        result = {
            "overlap_queue": test_overlap_queue(scenario, bridge),
            "post_approval_obstruction": test_post_approval_obstruction(scenario, bridge),
            "inventory_and_cancel": test_inventory_rollback_and_cancel(
                scenario,
                bridge,
                args.timeout,
            ),
        }
        scenario.assert_clean_logs()
        result_path = scenario.artifact_dir / "result.json"
        result_path.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        print(f"extended headless scenarios failed: {exc}")
        return 1
    finally:
        scenario.close()


if __name__ == "__main__":
    raise SystemExit(main())
