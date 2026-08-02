from __future__ import annotations

from typing import Any

from factorio_companion.bridge import FactorioBridge

from .execution import drive_execution
from .fixtures import INITIAL_DEPOT
from .harness import HeadlessScenario


def drive(
    scenario: HeadlessScenario,
    execution_id: str,
    timeout: float,
    exercise_restarts: bool,
) -> tuple[FactorioBridge, dict[str, bool]]:
    return drive_execution(
        scenario,
        execution_id,
        timeout,
        exercise_restarts,
        reload_save_name="fc-production-mid-package",
    )


def depot_inventory(report: dict[str, Any]) -> dict[str, int]:
    supplies = report.get("supplies", {}).get("player", [])
    if not supplies:
        raise AssertionError("fixture report did not include the construction depot")
    total: dict[str, int] = {}
    for supply in supplies:
        for name, count in supply.get("inventory", {}).items():
            item = str(name)
            total[item] = total.get(item, 0) + int(count)
    return total


def assert_acceptance(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    plan: Any,
    execution_id: str,
    restarts: dict[str, bool],
    *,
    require_restarts: bool = True,
) -> dict[str, Any]:
    report = scenario.remote(
        "factorio_companion_test_helper",
        "report",
        execution_id,
    )
    if not report.get("ok"):
        raise AssertionError(report.get("error", "fixture report failed"))
    approved_hash = str(report.get("plan", {}).get("approved_revision_hash", ""))
    execution_hash = str(report.get("execution", {}).get("revision_hash", ""))
    if approved_hash != plan.revision_hash or execution_hash != plan.revision_hash:
        raise AssertionError(
            "approval/execution revision mismatch: "
            f"approved={approved_hash}, execution={execution_hash}, "
            f"plan={plan.revision_hash}"
        )
    workers = report.get("workers", {})
    if len(workers) != 2:
        raise AssertionError(f"expected two distinct workers, got {list(workers)}")
    if report["committed_actions"] != report["planned_actions"]:
        raise AssertionError(
            f"committed {report['committed_actions']} of "
            f"{report['planned_actions']} actions"
        )
    planned_builds = int(
        report.get("planned_build_actions", report["planned_actions"])
    )
    if report["built_actions"] != planned_builds:
        raise AssertionError(
            f"built {report['built_actions']} of {planned_builds} build actions"
        )
    if report["duplicate_entities"] != 0:
        raise AssertionError(
            f"found {report['duplicate_entities']} duplicate entities"
        )
    committed_by_worker = report.get("committed_by_worker", {})
    contributors = [
        count for count in committed_by_worker.values() if int(count) > 0
    ]
    if len(contributors) != 2:
        raise AssertionError(
            f"both workers must commit actions, got {committed_by_worker}"
        )

    remaining = depot_inventory(report)
    for item, initial in INITIAL_DEPOT.items():
        expected = initial - int(plan.required_items.get(item, 0))
        if remaining.get(item, 0) != expected:
            raise AssertionError(
                f"{item} accounting mismatch: expected {expected}, "
                f"got {remaining.get(item, 0)}"
            )
    for worker in workers.values():
        if worker.get("inventory"):
            raise AssertionError(
                f"worker {worker['id']} retained construction items"
            )

    before = {
        "committed": report["committed_actions"],
        "built": report["built_actions"],
        "duplicates": report["duplicate_entities"],
        "depot": remaining,
    }
    for package in plan.work_packages:
        result = bridge.work_package_step(execution_id, package.id)
        if result.get("status") != "complete":
            raise AssertionError(f"completed package replay failed: {result}")
    replay = scenario.remote(
        "factorio_companion_test_helper",
        "report",
        execution_id,
    )
    after = {
        "committed": replay["committed_actions"],
        "built": replay["built_actions"],
        "duplicates": replay["duplicate_entities"],
        "depot": depot_inventory(replay),
    }
    if after != before:
        raise AssertionError(
            f"completed package replay mutated state: {before} -> {after}"
        )

    note = str(report["execution"].get("progress_note", ""))
    if "verified" not in note:
        raise AssertionError(
            f"execution did not report measured verification: {note}"
        )
    if require_restarts and not all(restarts.values()):
        raise AssertionError(f"restart exercises were not reached: {restarts}")
    expected_minimums = {
        target.item: target.minimum_rate_per_minute
        for target in (plan.verification.targets if plan.verification else ())
    }
    measured_rates = {
        str(item): float(rate)
        for item, rate in report.get("measured_rates", {}).items()
    }
    for item, minimum in expected_minimums.items():
        if measured_rates.get(item, 0) + 0.01 < minimum:
            raise AssertionError(
                f"{item} measured {measured_rates.get(item, 0):.2f}/min, "
                f"below {minimum:.2f}/min"
            )
    return {
        "execution_id": execution_id,
        "revision_hash": plan.revision_hash,
        "planned_actions": report["planned_actions"],
        "worker_ids": sorted(workers),
        "progress_note": note,
        "automation_science_produced": report["automation_science_produced"],
        "logistic_science_produced": report.get("logistic_science_produced", 0),
        "target_item": plan.goal.target_item,
        "measured_rates": measured_rates,
        "committed_by_worker": committed_by_worker,
        "restarts": restarts,
        "duplicate_entities": report["duplicate_entities"],
        "material_accounting": "exact",
    }
