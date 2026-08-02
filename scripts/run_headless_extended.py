from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from factorio_companion.headless import (
    ROOT,
    HeadlessScenario,
    depot_inventory,
    make_science_plan,
)
from factorio_companion.bridge import FactorioBridge
from factorio_companion.contracts import execution_id_for_plan
from factorio_companion.domain.execution import ExecutionPhase, PackageStatus
from factorio_companion.headless.execution import load_execution


TEST_INTERFACE = "factorio_companion_test_helper"


def stage_and_approve(bridge: FactorioBridge, scenario: HeadlessScenario, event_id: int):
    plan = make_science_plan(bridge, event_id)
    validation = bridge.validate_plan(plan)
    if validation.get("status") != "valid":
        raise AssertionError(f"plan {plan.plan_id} failed validation: {validation}")
    bridge.stage_plan(plan)
    approval = scenario.remote(TEST_INTERFACE, "approve", plan.plan_id)
    if not approval.get("ok"):
        raise AssertionError(f"could not approve {plan.plan_id}: {approval}")
    return plan, execution_id_for_plan(plan.to_dict())


def advance_phase(
    bridge: FactorioBridge,
    execution_id: str,
    expected: ExecutionPhase,
) -> dict:
    execution = load_execution(bridge, execution_id)
    if execution.phase != expected:
        raise AssertionError(
            f"{execution_id} expected {expected.value}, got "
            f"{execution.phase.value}"
        )
    if not execution.packages:
        raise AssertionError(f"{execution_id} has no work packages")
    return bridge.work_package_step(execution_id, execution.packages[0].id)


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

    advance_phase(bridge, first_task, ExecutionPhase.INSPECT)
    reserved = advance_phase(bridge, first_task, ExecutionPhase.RESERVE)
    if reserved.get("status") != "complete":
        raise AssertionError(f"first plan did not reserve resources: {reserved}")

    advance_phase(bridge, second_task, ExecutionPhase.INSPECT)
    queued = advance_phase(bridge, second_task, ExecutionPhase.RESERVE)
    if queued.get("status") != "working" or "queued behind" not in str(queued.get("message")):
        raise AssertionError(f"overlapping plan was not queued: {queued}")

    first_report = report(scenario, first_task)
    second_report = report(scenario, second_task)
    if (first_report.get("reservation") or {}).get("status") != "active":
        raise AssertionError("first overlap plan did not own an active reservation")
    if second_report.get("reservation") is not None:
        raise AssertionError("queued overlap plan acquired a reservation")
    if any(
        package.get("assigned_worker")
        for package in second_report["execution"]["work_packages"]
    ):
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
    advance_phase(bridge, task_id, ExecutionPhase.INSPECT)
    before = depot_inventory(report(scenario, task_id))
    obstruction = scenario.remote(
        TEST_INTERFACE,
        "mutate",
        {
            "action": "obstruct",
            "task_id": task_id,
            "surface": plan.goal.surface,
            "force": plan.goal.force,
            "candidates": [
                {
                    "action_id": action.id,
                    "position": action.payload["position"],
                    "item": action.payload.get(
                        "item",
                        action.payload.get("entity", ""),
                    ),
                    "entity": action.payload.get("entity", ""),
                }
                for action in plan.actions
                if action.type == "build" and action.payload.get("position")
            ][:64],
        },
    )
    if not obstruction.get("ok"):
        raise AssertionError(f"could not insert fixture obstruction: {obstruction}")

    blocked = advance_phase(bridge, task_id, ExecutionPhase.RESERVE)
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
    advance_phase(bridge, task_id, ExecutionPhase.INSPECT)
    advance_phase(bridge, task_id, ExecutionPhase.RESERVE)
    before = depot_inventory(report(scenario, task_id))

    filled = scenario.remote(
        TEST_INTERFACE,
        "mutate",
        {"action": "fill_worker", "task_id": task_id},
    )
    if not filled.get("ok"):
        raise AssertionError(f"could not fill package worker inventory: {filled}")
    package_id = plan.work_packages[0].id
    withdrawal_deadline = time.monotonic() + min(timeout, 30)
    waiting = {}
    while time.monotonic() < withdrawal_deadline:
        waiting = bridge.work_package_step(task_id, package_id)
        message = str(waiting.get("message", ""))
        if (
            waiting.get("status") == "working"
            and "inventory needs space" in message
        ):
            break
        if waiting.get("status") not in {"working", "pending"}:
            raise AssertionError(
                "full worker became non-resumable before withdrawal: "
                f"{waiting.get('status')} {message}"
            )
        if depot_inventory(report(scenario, task_id)) != before:
            raise AssertionError("depot changed while full worker returned")
        time.sleep(0.015)
    else:
        raise TimeoutError(
            "full worker did not reach a resumable withdrawal attempt: "
            f"{waiting.get('message', '')}"
        )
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
        execution = load_execution(bridge, task_id)
        if execution.phase == ExecutionPhase.BLOCKED:
            raise AssertionError(
                "construction blocked before cancellation: "
                f"{execution.blocker}"
            )
        for package in execution.packages:
            if package.status != PackageStatus.COMPLETE:
                bridge.work_package_step(task_id, package.id)
        time.sleep(0.015)
        construction = report(scenario, task_id)
    if construction["committed_actions"] < 8:
        raise TimeoutError("workers did not build enough entities for cancellation test")

    built_before = construction["built_actions"]
    cancelled = cancel(scenario, task_id)
    if cancelled["execution"]["status"] != "cancelled":
        raise AssertionError(f"execution did not cancel: {cancelled}")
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
        for package in after_cancel["execution"]["work_packages"]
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
    stage = "startup"
    try:
        stage = "prepare"
        scenario.prepare()
        scenario.start(scenario.create_save())
        bridge = scenario.bridge()
        result = {}
        stage = "overlap-queue"
        result["overlap_queue"] = test_overlap_queue(scenario, bridge)
        stage = "post-approval-obstruction"
        result["post_approval_obstruction"] = test_post_approval_obstruction(
            scenario,
            bridge,
        )
        stage = "inventory-rollback-and-cancel"
        result["inventory_and_cancel"] = test_inventory_rollback_and_cancel(
            scenario,
            bridge,
            args.timeout,
        )
        scenario.assert_clean_logs()
        result_path = scenario.artifact_dir / "result.json"
        result_path.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        scenario.capture_failure(
            exc,
            stage=stage,
            command=(
                "python scripts/run_headless_extended.py "
                f"--timeout {args.timeout:g}"
            ),
        )
        print(f"extended headless scenarios failed: {exc}")
        return 1
    finally:
        scenario.close()


if __name__ == "__main__":
    raise SystemExit(main())
