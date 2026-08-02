from __future__ import annotations

from factorio_companion.domain.world import CatalogIdentity, CatalogSnapshot
from factorio_companion.persistence.store import CompanionStateStore
from factorio_companion.ports.catalog import CatalogSourcePort
from factorio_companion.ports.conversation import ConversationTurn


class SQLiteConversationAdapter:
    def __init__(self, store: CompanionStateStore) -> None:
        self._store = store

    def append(self, turn: ConversationTurn) -> None:
        self._store.append_turn(turn.player_index, turn.role, turn.content)

    def recent(
        self,
        player_index: int,
        limit: int,
    ) -> tuple[ConversationTurn, ...]:
        return tuple(
            ConversationTurn(
                player_index=player_index,
                role=value["role"],
                content=value["content"],
            )
            for value in self._store.recent_conversation(
                player_index,
                max(1, min(100, limit)),
            )
        )


class SQLiteEventJournalAdapter:
    def __init__(self, store: CompanionStateStore) -> None:
        self._store = store

    def processed(self, event_id: int) -> bool:
        return self._store.event_processed(event_id)

    def mark_processed(self, event_ids: tuple[int, ...]) -> None:
        self._store.mark_events_processed(event_ids)


class SQLiteCatalogAdapter:
    def __init__(
        self,
        store: CompanionStateStore,
        source: CatalogSourcePort,
    ) -> None:
        self._store = store
        self._source = source

    def load(self, identity: CatalogIdentity) -> CatalogSnapshot | None:
        return self._store.load_catalog_snapshot(identity)

    def save(self, snapshot: CatalogSnapshot) -> None:
        self._store.save_catalog_snapshot(snapshot)

    def fetch(self, identity: CatalogIdentity) -> CatalogSnapshot:
        return self._source.fetch(identity)
