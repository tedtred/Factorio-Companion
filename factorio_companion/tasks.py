from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .models import Position


class TaskStatus(str, Enum):
    DRAFTED = "drafted"
    AWAITING_APPROVAL = "awaiting_approval"
    ACTIVE = "active"
    WORKING = "working"
    BLOCKED = "blocked"
    COMPLETE = "complete"
    CANCELLED = "cancelled"


class StepStatus(str, Enum):
    PENDING = "pending"
    WORKING = "working"
    COMPLETE = "complete"
    BLOCKED = "blocked"


class StepType(str, Enum):
    INSPECT = "inspect"
    RESERVE_MATERIALS = "reserve_materials"
    WITHDRAW = "withdraw"
    CRAFT = "craft"
    MOVE = "move"
    BUILD = "build"
    SET_RECIPE = "set_recipe"
    REGISTER_INPUT = "register_input"
    REGISTER_FLUID = "register_fluid"
    REGISTER_SUPPLY = "register_supply"
    SET_STATION_NAME = "set_station_name"
    FUEL_TRAIN = "fuel_train"
    CONFIGURE_TRAIN = "configure_train"
    LAUNCH_ROCKET = "launch_rocket"
    EXECUTE_PACKAGES = "execute_packages"
    VERIFY = "verify"
    CHAT = "chat"


@dataclass
class TaskStep:
    id: str
    type: StepType
    description: str
    action: dict[str, Any] = field(default_factory=dict)
    status: StepStatus = StepStatus.PENDING
    blocker: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskStep":
        return cls(
            id=str(data["id"]),
            type=StepType(str(data["type"])),
            description=str(data.get("description", "")),
            action=dict(data.get("action", {})),
            status=StepStatus(str(data.get("status", StepStatus.PENDING.value))),
            blocker=str(data.get("blocker", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type.value,
            "description": self.description,
            "action": self.action,
            "status": self.status.value,
            "blocker": self.blocker,
        }


@dataclass
class CompanionTask:
    id: str
    title: str
    skill: str
    goal: str
    force: str
    surface: str
    target_player: int
    status: TaskStatus
    steps: list[TaskStep]
    current_step: int = 0
    created_event_id: int = 0
    acceptance_criteria: list[str] = field(default_factory=list)
    required_items: dict[str, int] = field(default_factory=dict)
    conversation: list[dict[str, str]] = field(default_factory=list)
    anchor: Position = field(default_factory=lambda: Position(0, 0))
    blocker: str = ""
    progress_note: str = ""
    plan_id: str = ""
    revision_hash: str = ""
    owner_player: int = 0
    assigned_worker: str = ""
    reservation_id: str = ""
    work_packages: list[dict[str, Any]] = field(default_factory=list)
    verification: dict[str, Any] = field(default_factory=dict)
    verification_state: dict[str, Any] = field(default_factory=dict)
    mission_id: str = ""
    mission_stage_id: str = ""
    mission_envelope_hash: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CompanionTask":
        return cls(
            id=str(data["id"]),
            title=str(data.get("title", "")),
            skill=str(data.get("skill", "")),
            goal=str(data.get("goal", "")),
            force=str(data.get("force", "player")),
            surface=str(data.get("surface", "nauvis")),
            target_player=int(data.get("target_player", 0)),
            status=TaskStatus(str(data.get("status", TaskStatus.DRAFTED.value))),
            steps=[TaskStep.from_dict(step) for step in data.get("steps", [])],
            current_step=int(data.get("current_step", 0)),
            created_event_id=int(data.get("created_event_id", 0)),
            acceptance_criteria=[str(value) for value in data.get("acceptance_criteria", [])],
            required_items={str(name): int(count) for name, count in (data.get("required_items") or {}).items()},
            conversation=[dict(turn) for turn in data.get("conversation", [])],
            anchor=Position.from_dict(data.get("anchor")),
            blocker=str(data.get("blocker", "")),
            progress_note=str(data.get("progress_note", "")),
            plan_id=str(data.get("plan_id", "")),
            revision_hash=str(data.get("revision_hash", "")),
            owner_player=int(data.get("owner_player", data.get("target_player", 0))),
            assigned_worker=str(data.get("assigned_worker", "")),
            reservation_id=str(data.get("reservation_id", "")),
            work_packages=[dict(value) for value in data.get("work_packages", [])],
            verification=dict(data.get("verification") or {}),
            verification_state=dict(
                data.get("verification_state") or {}
            ),
            mission_id=str(data.get("mission_id", "")),
            mission_stage_id=str(data.get("mission_stage_id", "")),
            mission_envelope_hash=str(data.get("mission_envelope_hash", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "skill": self.skill,
            "goal": self.goal,
            "force": self.force,
            "surface": self.surface,
            "target_player": self.target_player,
            "status": self.status.value,
            "steps": [step.to_dict() for step in self.steps],
            "current_step": self.current_step,
            "created_event_id": self.created_event_id,
            "acceptance_criteria": list(self.acceptance_criteria),
            "required_items": dict(self.required_items),
            "conversation": [dict(turn) for turn in self.conversation],
            "anchor": self.anchor.to_dict(),
            "blocker": self.blocker,
            "progress_note": self.progress_note,
            "plan_id": self.plan_id,
            "revision_hash": self.revision_hash,
            "owner_player": self.owner_player or self.target_player,
            "assigned_worker": self.assigned_worker,
            "reservation_id": self.reservation_id,
            "work_packages": [dict(value) for value in self.work_packages],
            "verification": dict(self.verification),
            "verification_state": dict(self.verification_state),
            "mission_id": self.mission_id,
            "mission_stage_id": self.mission_stage_id,
            "mission_envelope_hash": self.mission_envelope_hash,
        }

    def next_step(self) -> TaskStep | None:
        if self.current_step >= len(self.steps):
            return None
        return self.steps[self.current_step]

    def mark_awaiting_approval(self) -> None:
        self.status = TaskStatus.AWAITING_APPROVAL
        self.progress_note = "Waiting for goal approval."

    def mark_active(self) -> None:
        self.status = TaskStatus.ACTIVE
        self.progress_note = "Approved and ready to work."

    def mark_step_working(self, note: str = "") -> None:
        step = self.next_step()
        if step is not None:
            step.status = StepStatus.WORKING
        self.status = TaskStatus.WORKING
        self.progress_note = note or (step.description if step else "")

    def mark_step_complete(self, note: str = "") -> None:
        step = self.next_step()
        if step is not None:
            step.status = StepStatus.COMPLETE
        self.current_step += 1
        if self.current_step >= len(self.steps):
            self.status = TaskStatus.COMPLETE
            self.progress_note = note or "Task complete."
        else:
            self.status = TaskStatus.ACTIVE
            self.progress_note = note or "Step complete."

    def mark_blocked(self, blocker: str) -> None:
        step = self.next_step()
        if step is not None:
            step.status = StepStatus.BLOCKED
            step.blocker = blocker
        self.status = TaskStatus.BLOCKED
        self.blocker = blocker
        self.progress_note = blocker

    def mark_cancelled(self, note: str = "Cancelled by player.") -> None:
        self.status = TaskStatus.CANCELLED
        self.progress_note = note
