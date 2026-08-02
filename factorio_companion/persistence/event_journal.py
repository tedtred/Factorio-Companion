"""Durable processed-event journal repository."""

from __future__ import annotations

import time
from collections.abc import Iterable

from .transactions import SqliteRepository


class EventJournalRepository(SqliteRepository):
    def mark_events_processed(self, event_ids: Iterable[int]) -> None:
        now = time.time()
        self.connection.executemany(
            "INSERT OR IGNORE INTO processed_events(event_id, processed_at) "
            "VALUES (?, ?)",
            [(int(event_id), now) for event_id in event_ids],
        )
        self.commit()

    def event_processed(self, event_id: int) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM processed_events WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        return row is not None
