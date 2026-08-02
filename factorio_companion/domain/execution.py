from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

from .actions import MaterialAmount


class ExecutionPhase(StrEnum):
    INSPECT = "inspect"
    RESERVE = "reserve"
    EXECUTE_PACKAGES = "execute_packages"
    VERIFY = "verify"
    COMPLETE = "complete"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


class PackageStatus(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    ACTIVE = "active"
    WORKING = "working"
    WAITING = "waiting_dependency"
    WAITING_SUPPLY = "waiting_supply"
    COMPLETE = "complete"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class PackageProgress:
    id: str
    action_ids: tuple[str, ...]
    completed_action_ids: tuple[str, ...] = ()
    status: PackageStatus = PackageStatus.PENDING
    assigned_worker: str = ""
    current_batch: int = 0
    current_action: int = 0
    blocker: str = ""
    worker_history: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("package ID is required")
        if len(self.action_ids) != len(set(self.action_ids)):
            raise ValueError("package action IDs must be unique")
        if len(self.completed_action_ids) != len(set(self.completed_action_ids)):
            raise ValueError("completed package action IDs must be unique")
        unknown = set(self.completed_action_ids) - set(self.action_ids)
        if unknown:
            raise ValueError("completed package actions must belong to the package")
        if self.current_batch < 0 or self.current_action < 0:
            raise ValueError("package progress cannot be negative")
        if len(self.worker_history) != len(set(self.worker_history)):
            raise ValueError("package worker history must be unique")


@dataclass(frozen=True, slots=True)
class ExecutionState:
    id: str
    plan_id: str
    revision_hash: str
    owner_player: int
    force: str
    surface: str
    phase: ExecutionPhase = ExecutionPhase.INSPECT
    packages: tuple[PackageProgress, ...] = ()
    reservation_id: str = ""
    blocker: str = ""
    progress_note: str = ""
    mission_id: str = ""
    mission_stage_id: str = ""
    mission_envelope_hash: str = ""
    measured_rates: tuple[tuple[str, float], ...] = ()
    required_items: tuple[MaterialAmount, ...] = ()

    def __post_init__(self) -> None:
        if not self.id or not self.plan_id or not self.revision_hash:
            raise ValueError("execution identity and revision hash are required")
        package_ids = tuple(package.id for package in self.packages)
        if len(package_ids) != len(set(package_ids)):
            raise ValueError("execution package IDs must be unique")
        action_ids = tuple(
            action_id for package in self.packages for action_id in package.action_ids
        )
        if len(action_ids) != len(set(action_ids)):
            raise ValueError("an action may belong to only one package")
        rate_names = tuple(name for name, _ in self.measured_rates)
        if len(rate_names) != len(set(rate_names)):
            raise ValueError("execution measured-rate names must be unique")
        material_names = tuple(value.name for value in self.required_items)
        if len(material_names) != len(set(material_names)):
            raise ValueError("execution required materials must be unique")

    @property
    def terminal(self) -> bool:
        return self.phase in {
            ExecutionPhase.COMPLETE,
            ExecutionPhase.BLOCKED,
            ExecutionPhase.CANCELLED,
        }

    def inspected(self) -> ExecutionState:
        self._require_phase(ExecutionPhase.INSPECT)
        return replace(self, phase=ExecutionPhase.RESERVE)

    def reserved(self, reservation_id: str) -> ExecutionState:
        self._require_phase(ExecutionPhase.RESERVE)
        if not reservation_id:
            raise ValueError("reservation ID is required")
        return replace(
            self,
            phase=ExecutionPhase.EXECUTE_PACKAGES,
            reservation_id=reservation_id,
        )

    def package_updated(self, package: PackageProgress) -> ExecutionState:
        self._require_phase(ExecutionPhase.EXECUTE_PACKAGES)
        current = next(
            (value for value in self.packages if value.id == package.id),
            None,
        )
        if current is None:
            raise ValueError(f"unknown package: {package.id}")
        if package.action_ids != current.action_ids:
            raise ValueError("package actions are immutable during execution")
        if not set(current.completed_action_ids).issubset(package.completed_action_ids):
            raise ValueError("completed package actions cannot regress")
        packages = tuple(
            package if value.id == package.id else value for value in self.packages
        )
        next_phase = (
            ExecutionPhase.VERIFY
            if packages
            and all(value.status == PackageStatus.COMPLETE for value in packages)
            else self.phase
        )
        return replace(self, packages=packages, phase=next_phase)

    def verified(self) -> ExecutionState:
        self._require_phase(ExecutionPhase.VERIFY)
        return replace(self, phase=ExecutionPhase.COMPLETE, blocker="")

    def blocked(self, reason: str) -> ExecutionState:
        if self.terminal:
            raise ValueError("terminal execution cannot be blocked again")
        if not reason:
            raise ValueError("execution blocker is required")
        return replace(self, phase=ExecutionPhase.BLOCKED, blocker=reason)

    def cancelled(self) -> ExecutionState:
        if self.phase == ExecutionPhase.COMPLETE:
            raise ValueError("completed execution cannot be cancelled")
        packages = tuple(
            package
            if package.status == PackageStatus.COMPLETE
            else replace(package, status=PackageStatus.CANCELLED)
            for package in self.packages
        )
        return replace(
            self,
            phase=ExecutionPhase.CANCELLED,
            packages=packages,
            blocker="",
        )

    def _require_phase(self, expected: ExecutionPhase) -> None:
        if self.phase != expected:
            raise ValueError(
                f"execution phase is {self.phase.value}; expected {expected.value}"
            )
