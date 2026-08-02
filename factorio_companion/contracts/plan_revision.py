from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from factorio_companion.domain.actions import MaterialAmount
from factorio_companion.domain.execution import (
    ExecutionPhase,
    ExecutionState,
    PackageProgress,
    PackageStatus,
)
from factorio_companion.domain.planning import PlanRevision


def encode_plan_revision(plan: PlanRevision) -> dict[str, Any]:
    return plan.to_dict()


def encode_execution(
    execution: ExecutionState,
    plan: PlanRevision | None = None,
) -> dict[str, Any]:
    packages_by_id = (
        {package.id: package for package in plan.packages} if plan is not None else {}
    )
    result: dict[str, Any] = {
        "id": execution.id,
        "execution_id": execution.id,
        "plan_id": execution.plan_id,
        "revision_hash": execution.revision_hash,
        "owner_player": execution.owner_player,
        "target_player": execution.owner_player,
        "force": execution.force,
        "surface": execution.surface,
        "phase": execution.phase.value,
        "status": _status_for_phase(execution.phase),
        "reservation_id": execution.reservation_id,
        "blocker": execution.blocker,
        "progress_note": execution.progress_note,
        "title": plan.title if plan is not None else execution.id,
        "goal": plan.title if plan is not None else "",
        "required_items": dict(plan.required_items) if plan is not None else {},
        "anchor": _plan_anchor(plan),
        "reservation": {
            "area": _plan_bounds(plan),
            "items": dict(plan.required_items) if plan is not None else {},
        },
        "mission_id": plan.mission_id if plan is not None else "",
        "mission_stage_id": plan.mission_stage_id if plan is not None else "",
        "mission_envelope_hash": (
            plan.mission_envelope_hash if plan is not None else ""
        ),
        "work_packages": [
            {
                "id": package.id,
                "action_ids": list(package.action_ids),
                "completed_action_ids": list(package.completed_action_ids),
                "status": package.status.value,
                "assigned_worker": package.assigned_worker,
                "current_batch": package.current_batch,
                "current_action": package.current_action,
                "blocker": package.blocker,
                "worker_history": list(package.worker_history),
                "required_items": dict(packages_by_id[package.id].required_items)
                if package.id in packages_by_id
                else {},
                "supply_mode": (
                    packages_by_id[package.id].supply_mode
                    if package.id in packages_by_id
                    else "depot"
                ),
                "supply_batches": [list(package.action_ids)],
            }
            for package in execution.packages
        ],
    }
    if plan is not None and plan.verification is not None:
        result["verification"] = plan.verification.to_dict()
    return result


def decode_execution(value: Mapping[str, Any]) -> ExecutionState:
    packages = tuple(
        PackageProgress(
            id=str(package.get("id", "")),
            action_ids=tuple(str(item) for item in package.get("action_ids", ())),
            completed_action_ids=tuple(
                str(item) for item in package.get("completed_action_ids", ())
            ),
            status=PackageStatus(str(package.get("status", "pending"))),
            assigned_worker=str(package.get("assigned_worker", "")),
            current_batch=int(package.get("current_batch", 0)),
            current_action=int(package.get("current_action", 0)),
            blocker=str(package.get("blocker", "")),
            worker_history=tuple(
                str(value) for value in package.get("worker_history", ())
            ),
        )
        for package in _mapping_sequence(value.get("work_packages"))
    )
    phase_value = str(value.get("phase") or _phase_for_status(value.get("status")))
    verification_state = _mapping(value.get("verification_state"))
    measured_rates = _mapping(verification_state.get("measured_rates"))
    return ExecutionState(
        id=str(value.get("execution_id") or value.get("id") or ""),
        plan_id=str(value.get("plan_id", "")),
        revision_hash=str(value.get("revision_hash", "")),
        owner_player=int(value.get("owner_player") or value.get("target_player") or 0),
        force=str(value.get("force", "player")),
        surface=str(value.get("surface", "nauvis")),
        phase=ExecutionPhase(phase_value),
        packages=packages,
        reservation_id=str(value.get("reservation_id", "")),
        blocker=str(value.get("blocker", "")),
        progress_note=str(value.get("progress_note", "")),
        mission_id=str(value.get("mission_id", "")),
        mission_stage_id=str(value.get("mission_stage_id", "")),
        mission_envelope_hash=str(value.get("mission_envelope_hash", "")),
        measured_rates=tuple(
            (str(name), float(rate))
            for name, rate in sorted(measured_rates.items())
        ),
        required_items=tuple(
            MaterialAmount(str(name), int(amount))
            for name, amount in sorted(_mapping(value.get("required_items")).items())
            if int(amount) > 0
        ),
    )


def _plan_anchor(plan: PlanRevision | None) -> dict[str, float]:
    if plan is None:
        return {"x": 0, "y": 0}
    return {"x": float(plan.anchor.x), "y": float(plan.anchor.y)}


def _plan_bounds(plan: PlanRevision | None) -> dict[str, float]:
    if plan is None:
        return {
            "left_top_x": 0,
            "left_top_y": 0,
            "right_bottom_x": 1,
            "right_bottom_y": 1,
        }
    if plan.layout_contract is not None and plan.layout_contract.bounds:
        return {
            name: float(value)
            for name, value in plan.layout_contract.bounds.items()
        }
    anchor = _plan_anchor(plan)
    return {
        "left_top_x": anchor["x"] - 1,
        "left_top_y": anchor["y"] - 1,
        "right_bottom_x": anchor["x"] + 1,
        "right_bottom_y": anchor["y"] + 1,
    }


def _mapping_sequence(value: object) -> tuple[Mapping[str, Any], ...]:
    if not isinstance(value, list | tuple):
        return ()
    return tuple(item for item in value if isinstance(item, Mapping))


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _status_for_phase(phase: ExecutionPhase) -> str:
    return {
        ExecutionPhase.INSPECT: "active",
        ExecutionPhase.RESERVE: "active",
        ExecutionPhase.EXECUTE_PACKAGES: "working",
        ExecutionPhase.VERIFY: "working",
        ExecutionPhase.COMPLETE: "complete",
        ExecutionPhase.BLOCKED: "blocked",
        ExecutionPhase.CANCELLED: "cancelled",
    }[phase]


def _phase_for_status(value: object) -> str:
    return {
        "active": ExecutionPhase.INSPECT.value,
        "working": ExecutionPhase.EXECUTE_PACKAGES.value,
        "complete": ExecutionPhase.COMPLETE.value,
        "completed": ExecutionPhase.COMPLETE.value,
        "blocked": ExecutionPhase.BLOCKED.value,
        "cancelled": ExecutionPhase.CANCELLED.value,
    }.get(str(value), ExecutionPhase.INSPECT.value)
