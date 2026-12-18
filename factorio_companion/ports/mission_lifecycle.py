from __future__ import annotations

from typing import Protocol

from factorio_companion.domain.events import DurableEvent


class MissionLifecyclePort(Protocol):
    def on_event(self, event: DurableEvent) -> None: ...

    def reconcile(self, limit: int = 100) -> int: ...

    def tick(self) -> None:
        """Called once per runtime cycle, for work that spans many cycles."""
        ...
