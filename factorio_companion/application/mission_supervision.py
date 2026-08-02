"""Event-driven mission application services."""

from __future__ import annotations

from factorio_companion.domain.enums import MissionStatus
from factorio_companion.domain.events import DurableEvent
from factorio_companion.ports.mission import MissionPort
from factorio_companion.ports.mission_progress import MissionProgressPort
from factorio_companion.ports.telemetry import TelemetryPort


class HandleMissionEvent:
    def __init__(self, progress: MissionProgressPort) -> None:
        self._progress = progress

    def execute(self, event: DurableEvent) -> None:
        self._progress.handle_event(event)


class ReconcileMission:
    def __init__(
        self,
        missions: MissionPort,
        progress: MissionProgressPort,
        telemetry: TelemetryPort | None = None,
    ) -> None:
        self._missions = missions
        self._progress = progress
        self._telemetry = telemetry

    def execute(self, limit: int = 100) -> int:
        reconciled = 0
        bounded_limit = max(1, min(100, limit))
        for mission in self._missions.active(limit=bounded_limit):
            if mission.status not in {
                MissionStatus.ACTIVE,
                MissionStatus.PAUSED_STRATEGY,
            }:
                continue
            if self._progress.advance_mission(mission.id) is not None:
                reconciled += 1
        if reconciled and self._telemetry is not None:
            self._telemetry.increment("mission.reconciled", reconciled)
        return reconciled
