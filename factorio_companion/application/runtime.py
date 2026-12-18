from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from factorio_companion.domain.events import DurableEvent
from factorio_companion.domain.execution import (
    ExecutionState,
    PackageStatus,
)
from factorio_companion.ports.events import EventJournalPort, EventPort
from factorio_companion.ports.execution import ExecutionPort
from factorio_companion.ports.mission_lifecycle import MissionLifecyclePort
from factorio_companion.ports.supervisor import PlayerOrder
from factorio_companion.ports.telemetry import TelemetryPort

from .use_cases import HandleOrder


@dataclass(frozen=True, slots=True)
class RuntimeCycle:
    events_processed: int = 0
    executions_advanced: int = 0
    executions_reconciled: int = 0
    missions_reconciled: int = 0


class CompanionRuntime:
    """Event-driven application loop with bounded recovery reconciliation."""

    def __init__(
        self,
        events: EventPort,
        journal: EventJournalPort,
        orders: HandleOrder,
        executions: ExecutionPort,
        telemetry: TelemetryPort,
        mission_lifecycle: MissionLifecyclePort | None = None,
        *,
        event_limit: int = 50,
        work_limit: int = 100,
        actions_per_step: int = 8,
        reconciliation_seconds: float = 30,
        clock: Callable[[], float] = time.monotonic,
        driven_elsewhere: Callable[[ExecutionState], bool] | None = None,
    ) -> None:
        if event_limit <= 0 or work_limit <= 0 or actions_per_step <= 0:
            raise ValueError("runtime bounds must be positive")
        if reconciliation_seconds <= 0:
            raise ValueError("reconciliation interval must be positive")
        self._events = events
        self._journal = journal
        self._orders = orders
        self._executions = executions
        self._telemetry = telemetry
        self._mission_lifecycle = mission_lifecycle
        self._event_limit = min(100, event_limit)
        self._work_limit = min(100, work_limit)
        self._actions_per_step = min(32, actions_per_step)
        self._reconciliation_seconds = reconciliation_seconds
        self._clock = clock
        # Executions a mission lifecycle steps itself, such as a fresh start's
        # hand mining. Stepping them here as well would use the wrong worker.
        self._driven_elsewhere = driven_elsewhere or (lambda _execution: False)
        self._active: dict[str, ExecutionState] = {}
        self._next_reconciliation = clock() + reconciliation_seconds

    def run_once(self) -> RuntimeCycle:
        page = self._events.poll(after=0, limit=self._event_limit)
        processed = self._process_events(page.events)
        advanced = self._advance_active()
        if self._mission_lifecycle is not None:
            self._mission_lifecycle.tick()
        reconciled = 0
        missions_reconciled = 0
        now = self._clock()
        if now >= self._next_reconciliation:
            reconciled = self._reconcile()
            if self._mission_lifecycle is not None:
                missions_reconciled = self._mission_lifecycle.reconcile(
                    self._work_limit
                )
            self._next_reconciliation = now + self._reconciliation_seconds
        self._telemetry.observe("bridge.events.queued", float(page.queued))
        self._telemetry.observe("execution.active", float(len(self._active)))
        return RuntimeCycle(
            events_processed=processed,
            executions_advanced=advanced,
            executions_reconciled=reconciled,
            missions_reconciled=missions_reconciled,
        )

    def _process_events(self, events: tuple[DurableEvent, ...]) -> int:
        processed = 0
        acknowledged: list[int] = []
        for event in events:
            if self._journal.processed(event.id):
                acknowledged.append(event.id)
                continue
            self._handle_event(event)
            self._journal.mark_processed((event.id,))
            acknowledged.append(event.id)
            self._telemetry.increment(
                "bridge.events.processed",
                labels=(("kind", event.kind),),
            )
            processed += 1
        if acknowledged:
            self._events.acknowledge(tuple(acknowledged))
        return processed

    def _handle_event(self, event: DurableEvent) -> None:
        if self._mission_lifecycle is not None:
            self._mission_lifecycle.on_event(event)
        if event.kind == "user_order":
            self._orders.execute(
                PlayerOrder(
                    text=event.text,
                    player_index=event.player_index,
                    force=event.force,
                    surface=event.surface,
                    order_id=event.id,
                    player_name=event.player_name,
                    position_x=event.position_x,
                    position_y=event.position_y,
                )
            )
            return
        if event.kind in {"plan_approved", "mission_plan_auto_granted"}:
            if event.execution_id:
                execution = self._executions.load(event.execution_id)
                if execution is not None and not execution.terminal:
                    self._active[execution.id] = execution
            return
        if event.kind in {
            "plan_cancelled",
            "task_cancelled",
            "execution_cancelled",
            "plan_completed",
            "execution_completed",
        }:
            self._active.pop(event.execution_id, None)

    def _advance_active(self) -> int:
        advanced = 0
        for execution_id in tuple(sorted(self._active)):
            execution = self._active[execution_id]
            if execution.terminal or self._driven_elsewhere(execution):
                self._active.pop(execution_id, None)
                continue
            # Step every unfinished package, not just the first: packages run
            # on separate workers and one may be waiting on another's action.
            packages = [
                value
                for value in execution.packages
                if value.status
                in {
                    PackageStatus.PENDING,
                    PackageStatus.QUEUED,
                    PackageStatus.ACTIVE,
                    PackageStatus.WORKING,
                    PackageStatus.WAITING,
                    PackageStatus.WAITING_SUPPLY,
                }
            ] or list(execution.packages[:1])
            if not packages:
                self._telemetry.increment("execution.missing_package")
                continue
            canonical = execution
            for package in packages:
                canonical, _ = self._executions.step_package(
                    execution.id,
                    package.id,
                    self._actions_per_step,
                )
                advanced += 1
                if canonical.terminal:
                    break
            if canonical.terminal:
                self._active.pop(execution_id, None)
            else:
                self._active[execution_id] = canonical
        return advanced

    def _reconcile(self) -> int:
        values = self._executions.active(limit=self._work_limit)
        active = {value.id: value for value in values if not value.terminal}
        self._active = active
        self._telemetry.increment("execution.reconciliations")
        return len(active)
