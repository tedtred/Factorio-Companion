"""Conversation turns and per-player memory repository."""

from __future__ import annotations

import json
import time
from typing import Any

from .transactions import SqliteRepository


class ConversationRepository(SqliteRepository):
    def append_turn(self, player_index: int, role: str, content: str) -> None:
        if not content:
            return
        self.connection.execute(
            "INSERT INTO conversation_turns(player_index, role, content, created_at) "
            "VALUES (?, ?, ?, ?)",
            (player_index, role, content, time.time()),
        )
        self.commit()

    def recent_conversation(
        self,
        player_index: int,
        limit: int = 12,
    ) -> list[dict[str, str]]:
        rows = self.connection.execute(
            """
            SELECT role, content
            FROM conversation_turns
            WHERE player_index = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (player_index, max(1, limit)),
        ).fetchall()
        return [
            {"role": str(row["role"]), "content": str(row["content"])}
            for row in reversed(rows)
        ]

    def set_memory(self, player_index: int, key: str, value: Any) -> None:
        encoded = json.dumps(value, separators=(",", ":"), sort_keys=True)
        self.connection.execute(
            """
            INSERT INTO player_memory(player_index, key, value_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(player_index, key)
            DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (player_index, key, encoded, time.time()),
        )
        self.commit()

    def memories(self, player_index: int) -> dict[str, Any]:
        rows = self.connection.execute(
            "SELECT key, value_json FROM player_memory "
            "WHERE player_index = ? ORDER BY key",
            (player_index,),
        ).fetchall()
        return {
            str(row["key"]): json.loads(str(row["value_json"]))
            for row in rows
        }
