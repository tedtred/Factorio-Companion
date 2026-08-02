"""Mission summaries plus model and tool trace repository."""

from __future__ import annotations

import json
import time
from typing import Any

from .transactions import SqliteRepository


class TraceRepository(SqliteRepository):
    def set_mission_summary(
        self,
        mission_id: str,
        player_index: int,
        summary: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO mission_summaries(
                mission_id, player_index, summary, payload_json, updated_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(mission_id)
            DO UPDATE SET
                player_index = excluded.player_index,
                summary = excluded.summary,
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            (
                mission_id,
                player_index,
                summary,
                json.dumps(
                    payload or {},
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        self.commit()

    def mission_summary(self, mission_id: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            """
            SELECT player_index, summary, payload_json, updated_at
            FROM mission_summaries
            WHERE mission_id = ?
            """,
            (mission_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "mission_id": mission_id,
            "player_index": int(row["player_index"]),
            "summary": str(row["summary"]),
            "payload": json.loads(str(row["payload_json"])),
            "updated_at": float(row["updated_at"]),
        }

    def record_model_trace(
        self,
        player_index: int,
        request: dict[str, Any],
        response: dict[str, Any] | None,
        error: str = "",
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO model_traces(
                player_index, request_json, response_json, error, created_at
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                player_index,
                json.dumps(request, separators=(",", ":"), sort_keys=True),
                json.dumps(
                    response or {},
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                error,
                time.time(),
            ),
        )
        self.commit()

    def record_tool_trace(
        self,
        tool_name: str,
        permission: str,
        context: dict[str, Any],
        arguments: dict[str, Any],
        result: dict[str, Any] | None,
        error: str = "",
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO tool_traces(
                session_kind, player_index, tool_name, permission,
                context_json, arguments_json, result_json, error, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(context.get("session_kind", "conversation")),
                int(context.get("player_index", 0)),
                tool_name,
                permission,
                json.dumps(context, separators=(",", ":"), sort_keys=True),
                json.dumps(arguments, separators=(",", ":"), sort_keys=True),
                json.dumps(
                    result or {},
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                error,
                time.time(),
            ),
        )
        self.commit()

    def recent_tool_traces(
        self,
        *,
        player_index: int | None = None,
        mission_id: str = "",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if player_index is not None:
            clauses.append("player_index = ?")
            parameters.append(int(player_index))
        if mission_id:
            clauses.append("json_extract(context_json, '$.mission_id') = ?")
            parameters.append(mission_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        parameters.append(max(1, min(500, int(limit))))
        rows = self.connection.execute(
            f"""
            SELECT session_kind, player_index, tool_name, permission,
                   context_json, arguments_json, result_json, error, created_at
            FROM tool_traces
            {where}
            ORDER BY id DESC
            LIMIT ?
            """,
            tuple(parameters),
        ).fetchall()
        return [
            {
                "session_kind": str(row["session_kind"]),
                "player_index": int(row["player_index"]),
                "tool_name": str(row["tool_name"]),
                "permission": str(row["permission"]),
                "context": json.loads(str(row["context_json"])),
                "arguments": json.loads(str(row["arguments_json"])),
                "result": json.loads(str(row["result_json"])),
                "error": str(row["error"]),
                "created_at": float(row["created_at"]),
            }
            for row in rows
        ]
