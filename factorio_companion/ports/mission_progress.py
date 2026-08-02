"""Port used by application mission-supervision workflows."""

from __future__ import annotations

from typing import Protocol

from factorio_companion.domain.events import DurableEvent
from factorio_companion.domain.mission import Mission


class MissionProgressPort(Protocol):
    def handle_event(self, event: DurableEvent) -> None: ...

    def advance_mission(
        self,
        mission_id: str,
        *,
        reconsider: bool = False,
    ) -> Mission | None: ...
