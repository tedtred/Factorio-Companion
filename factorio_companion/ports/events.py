from __future__ import annotations

from typing import Protocol

from factorio_companion.domain.events import EventPage


class EventPort(Protocol):
    def poll(self, *, after: int, limit: int) -> EventPage: ...

    def acknowledge(self, event_ids: tuple[int, ...]) -> None: ...


class EventJournalPort(Protocol):
    def processed(self, event_id: int) -> bool: ...

    def mark_processed(self, event_ids: tuple[int, ...]) -> None: ...
