from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def execution_id_for_plan(plan: Mapping[str, Any]) -> str:
    plan_id = str(plan.get("plan_id") or plan.get("id") or "")
    revision = int(plan.get("revision", 1))
    if not plan_id:
        raise ValueError("compiled plan ID is required")
    return f"fc-execution-{plan_id}-{revision}"


def encode_compiled_execution(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Create the sole v2 execution contract from a compiled plan wire value."""

    plan_id = str(plan.get("plan_id") or plan.get("id") or "")
    revision_hash = str(plan.get("revision_hash") or "")
    if not plan_id or not revision_hash:
        raise ValueError("compiled plan identity and revision hash are required")
    actions = tuple(_mapping(value) for value in _sequence(plan.get("actions")))
    action_ids = tuple(str(value.get("id") or "") for value in actions)
    if not action_ids or any(not value for value in action_ids):
        raise ValueError("compiled plan actions require nonempty IDs")

    packages = list(_sequence(plan.get("work_packages")))
    if not packages:
        packages = [
            {
                "id": "package-1",
                "action_ids": list(action_ids),
                "required_items": dict(_mapping(plan.get("required_items"))),
                "supply_batches": [list(action_ids)],
                "supply_mode": "depot",
            }
        ]
    package_wire = [_package(value) for value in packages]
    packaged = tuple(
        str(action_id)
        for package in package_wire
        for action_id in package["action_ids"]
    )
    if len(packaged) != len(set(packaged)) or set(packaged) != set(action_ids):
        raise ValueError("execution packages must cover every plan action once")

    goal = _mapping(plan.get("goal"))
    owner = int(
        plan.get("owner_player")
        or plan.get("target_player")
        or goal.get("player_index")
        or 0
    )
    force = str(plan.get("force") or goal.get("force") or "player")
    surface = str(plan.get("surface") or goal.get("surface") or "nauvis")
    return {
        "id": execution_id_for_plan(plan),
        "execution_id": execution_id_for_plan(plan),
        "plan_id": plan_id,
        "revision_hash": revision_hash,
        "owner_player": owner,
        "target_player": owner,
        "force": force,
        "surface": surface,
        "phase": "inspect",
        "status": "awaiting_approval",
        "title": str(plan.get("title") or plan_id),
        "goal": str(goal.get("text") or plan.get("title") or ""),
        "required_items": dict(_mapping(plan.get("required_items"))),
        "anchor": dict(_mapping(plan.get("anchor"))) or {"x": 0, "y": 0},
        "reservation": {
            "area": _preview_bounds(plan),
            "items": dict(_mapping(plan.get("required_items"))),
        },
        "mission_id": str(plan.get("mission_id") or ""),
        "mission_stage_id": str(plan.get("mission_stage_id") or ""),
        "mission_envelope_hash": str(plan.get("mission_envelope_hash") or ""),
        "work_packages": package_wire,
        "verification": dict(_mapping(plan.get("verification"))),
        "verification_state": {},
    }


def _package(value: object) -> dict[str, Any]:
    package = _mapping(value)
    package_id = str(package.get("id") or "")
    action_ids = [str(item) for item in _sequence(package.get("action_ids"))]
    if not package_id or not action_ids:
        raise ValueError("execution package identity and actions are required")
    supply_batches = [
        [str(action_id) for action_id in _sequence(batch)]
        for batch in _sequence(package.get("supply_batches"))
    ]
    if not supply_batches:
        supply_batches = [list(action_ids)]
    return {
        "id": package_id,
        "action_ids": action_ids,
        "completed_action_ids": [],
        "required_items": dict(_mapping(package.get("required_items"))),
        "supply_batches": supply_batches,
        "supply_mode": str(package.get("supply_mode") or "depot"),
        "status": "pending",
        "assigned_worker": "",
        "worker_history": [],
        "current_batch": 0,
        "current_action": 0,
        "batch_supplied": False,
    }


def _preview_bounds(plan: Mapping[str, Any]) -> dict[str, float]:
    positions = []
    for preview in _sequence(
        plan.get("entity_previews") or plan.get("entity_ghosts")
    ):
        position = _mapping(_mapping(preview).get("position"))
        if "x" in position and "y" in position:
            positions.append((float(position["x"]), float(position["y"])))
    if not positions:
        anchor = _mapping(plan.get("anchor"))
        positions = [(float(anchor.get("x", 0)), float(anchor.get("y", 0)))]
    return {
        "left_top_x": min(value[0] for value in positions) - 2,
        "left_top_y": min(value[1] for value in positions) - 2,
        "right_bottom_x": max(value[0] for value in positions) + 2,
        "right_bottom_y": max(value[1] for value in positions) + 2,
    }


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sequence(value: object) -> tuple[object, ...]:
    return tuple(value) if isinstance(value, list | tuple) else ()
