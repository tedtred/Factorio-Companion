from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from factorio_companion.bridge import BridgeError, FactorioBridge
from factorio_companion.domain.execution import (
    ExecutionPhase,
    ExecutionState,
    PackageStatus,
)

from .harness import HeadlessScenario


def execution_id_from_stage(response: dict[str, Any]) -> str:
    execution = response.get("execution")
    if not isinstance(execution, dict):
        raise ValueError("stage_plan response is missing its execution")
    execution_id = str(execution.get("execution_id") or execution.get("id") or "")
    if not execution_id:
        raise ValueError("staged execution has no ID")
    return execution_id


def load_execution(bridge: FactorioBridge, execution_id: str) -> ExecutionState:
    execution = next(
        (value for value in bridge.executions() if value.id == execution_id),
        None,
    )
    if execution is None:
        raise LookupError(f"execution not found: {execution_id}")
    return execution


def advance_execution(bridge: FactorioBridge, execution: ExecutionState) -> None:
    active_statuses = {
        PackageStatus.PENDING,
        PackageStatus.QUEUED,
        PackageStatus.ACTIVE,
        PackageStatus.WORKING,
        PackageStatus.WAITING,
        PackageStatus.WAITING_SUPPLY,
    }
    packages = [
        package for package in execution.packages if package.status in active_statuses
    ]
    if not packages and execution.packages:
        packages = [execution.packages[0]]
    if not packages:
        raise RuntimeError("execution has no work package")
    if execution.phase == ExecutionPhase.EXECUTE_PACKAGES:
        for package in packages:
            bridge.work_package_step(execution.id, package.id)
        return
    bridge.work_package_step(execution.id, packages[0].id)


def reload_action_checkpoint(
    package_action_count: int,
    configured_after_actions: int,
) -> int:
    if package_action_count < 1:
        raise ValueError("reload package must contain at least one action")
    if configured_after_actions < 1:
        raise ValueError("reload checkpoint must be positive")
    return min(configured_after_actions, max(1, package_action_count // 2))


def drive_execution(
    scenario: HeadlessScenario,
    execution_id: str,
    timeout: float,
    exercise_restarts: bool,
    *,
    restart_after_actions: int = 20,
    reload_package: str = "package-2",
    reload_after_actions: int = 35,
    reload_save_name: str = "fc-mid-package",
    progress: Callable[[ExecutionState], None] | None = None,
) -> tuple[FactorioBridge, dict[str, bool]]:
    bridge = scenario.bridge()
    deadline = time.monotonic() + timeout
    restarted_service = False
    reloaded_save = False
    last_progress_at = 0.0
    while time.monotonic() < deadline:
        execution = load_execution(bridge, execution_id)
        if execution.phase == ExecutionPhase.COMPLETE:
            return bridge, {
                "service_restart": restarted_service,
                "save_reload": reloaded_save,
            }
        if execution.phase == ExecutionPhase.BLOCKED:
            raise RuntimeError(
                f"execution blocked: {execution.blocker or execution.progress_note}"
            )
        if execution.phase == ExecutionPhase.CANCELLED:
            raise RuntimeError("execution was cancelled")

        completed_actions = sum(
            len(package.completed_action_ids) for package in execution.packages
        )
        reload_progress = next(
            (
                (
                    len(package.completed_action_ids),
                    reload_action_checkpoint(
                        len(package.action_ids),
                        reload_after_actions,
                    ),
                )
                for package in execution.packages
                if package.id == reload_package
            ),
            None,
        )
        now = time.monotonic()
        if now - last_progress_at >= 5:
            if progress is not None:
                progress(execution)
            else:
                package_progress = ", ".join(
                    f"{package.id}:{package.status.value}:"
                    f"{package.current_batch}/{package.current_action}"
                    for package in execution.packages
                )
                print(
                    f"{execution.phase.value} {package_progress} | "
                    f"{execution.progress_note}",
                    flush=True,
                )
            last_progress_at = now
        if (
            exercise_restarts
            and not restarted_service
            and completed_actions >= restart_after_actions
        ):
            bridge.close()
            bridge = scenario.bridge()
            restarted_service = True
            continue
        if (
            exercise_restarts
            and not reloaded_save
            and reload_progress is not None
            and reload_progress[0] >= reload_progress[1]
        ):
            bridge.close()
            scenario.save_and_reload(reload_save_name)
            bridge = scenario.bridge()
            reloaded_save = True
            continue
        try:
            advance_execution(bridge, execution)
        except BridgeError as exc:
            refreshed = load_execution(bridge, execution_id)
            if refreshed.phase == ExecutionPhase.BLOCKED:
                detail = refreshed.blocker or refreshed.progress_note or str(exc)
                raise RuntimeError(f"execution blocked: {detail}") from exc
            raise
        time.sleep(0.015)
    raise TimeoutError(
        f"headless workflow did not complete within {timeout:g} seconds"
    )
