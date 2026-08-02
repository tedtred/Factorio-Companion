from __future__ import annotations

from typing import Protocol

from factorio_companion.domain.mission import Mission


class MissionPort(Protocol):
    def active(self, cursor: str = "", limit: int = 100) -> tuple[Mission, ...]: ...

    def load(self, mission_id: str) -> Mission | None: ...

    def stage(self, mission: Mission) -> Mission: ...

    def advance(self, mission_id: str) -> Mission: ...

    def cancel(self, mission_id: str, player_index: int) -> Mission: ...
