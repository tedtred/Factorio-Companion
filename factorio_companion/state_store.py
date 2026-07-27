from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

from .copilot_models import (
    Alert,
    Observation,
    PlanRevision,
    PlanSketch,
    StrategyCandidate,
)


SCHEMA_VERSION = 3


class CompanionStateStore:
    def __init__(self, path: str = "/state/factorio-companion.db"):
        self.path = path
        database_path = Path(path)
        if path != ":memory:":
            database_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self._migrate()

    def close(self) -> None:
        self.connection.close()

    def append_turn(self, player_index: int, role: str, content: str) -> None:
        if not content:
            return
        self.connection.execute(
            "INSERT INTO conversation_turns(player_index, role, content, created_at) VALUES (?, ?, ?, ?)",
            (player_index, role, content, time.time()),
        )
        self.connection.commit()

    def recent_conversation(self, player_index: int, limit: int = 12) -> list[dict[str, str]]:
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
        return [{"role": str(row["role"]), "content": str(row["content"])} for row in reversed(rows)]

    def set_memory(self, player_index: int, key: str, value: Any) -> None:
        encoded = json.dumps(value, separators=(",", ":"), sort_keys=True)
        self.connection.execute(
            """
            INSERT INTO player_memory(player_index, key, value_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(player_index, key)
            DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
            """,
            (player_index, key, encoded, time.time()),
        )
        self.connection.commit()

    def memories(self, player_index: int) -> dict[str, Any]:
        rows = self.connection.execute(
            "SELECT key, value_json FROM player_memory WHERE player_index = ? ORDER BY key",
            (player_index,),
        ).fetchall()
        return {str(row["key"]): json.loads(str(row["value_json"])) for row in rows}

    def save_observation(self, observation: Observation) -> None:
        self.connection.execute(
            """
            INSERT INTO observations(player_index, category, tick, force_name, surface, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                observation.player_index,
                observation.category,
                observation.tick,
                observation.force,
                observation.surface,
                json.dumps(observation.data, separators=(",", ":"), sort_keys=True),
                time.time(),
            ),
        )
        self.connection.commit()

    def latest_observations(self, player_index: int, limit: int = 12) -> list[Observation]:
        rows = self.connection.execute(
            """
            SELECT player_index, category, tick, force_name, surface, payload_json
            FROM observations
            WHERE player_index IN (?, 0)
            ORDER BY id DESC
            LIMIT ?
            """,
            (player_index, max(1, limit)),
        ).fetchall()
        return [
            Observation(
                category=str(row["category"]),
                tick=int(row["tick"]),
                force=str(row["force_name"]),
                surface=str(row["surface"]),
                player_index=int(row["player_index"]),
                data=json.loads(str(row["payload_json"])),
            )
            for row in reversed(rows)
        ]

    def save_plan(self, plan: PlanRevision) -> None:
        self.connection.execute(
            """
            INSERT INTO planner_artifacts(plan_id, revision, revision_hash, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(plan_id, revision)
            DO UPDATE SET revision_hash = excluded.revision_hash, payload_json = excluded.payload_json
            """,
            (
                plan.plan_id,
                plan.revision,
                plan.revision_hash,
                json.dumps(plan.to_dict(), separators=(",", ":"), sort_keys=True),
                time.time(),
            ),
        )
        self.connection.commit()

    def load_plan(self, plan_id: str, revision: int | None = None) -> PlanRevision | None:
        if revision is None:
            row = self.connection.execute(
                "SELECT payload_json FROM planner_artifacts WHERE plan_id = ? ORDER BY revision DESC LIMIT 1",
                (plan_id,),
            ).fetchone()
        else:
            row = self.connection.execute(
                "SELECT payload_json FROM planner_artifacts WHERE plan_id = ? AND revision = ?",
                (plan_id, revision),
            ).fetchone()
        if row is None:
            return None
        return PlanRevision.from_dict(json.loads(str(row["payload_json"])))

    def save_plan_sketch(self, sketch: PlanSketch) -> None:
        self.connection.execute(
            """
            INSERT INTO plan_sketches(
                sketch_id, mission_id, stage_id, capability_fingerprint,
                payload_json, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(sketch_id)
            DO UPDATE SET
                mission_id = excluded.mission_id,
                stage_id = excluded.stage_id,
                capability_fingerprint = excluded.capability_fingerprint,
                payload_json = excluded.payload_json
            """,
            (
                sketch.id,
                sketch.mission_id,
                sketch.stage_id,
                sketch.capability_fingerprint,
                json.dumps(sketch.to_dict(), separators=(",", ":"), sort_keys=True),
                time.time(),
            ),
        )
        self.connection.commit()

    def load_plan_sketch(self, sketch_id: str) -> PlanSketch | None:
        row = self.connection.execute(
            "SELECT payload_json FROM plan_sketches WHERE sketch_id = ?",
            (sketch_id,),
        ).fetchone()
        if row is None:
            return None
        return PlanSketch.from_dict(json.loads(str(row["payload_json"])))

    def latest_plan_sketch(
        self,
        mission_id: str,
        stage_id: str,
    ) -> PlanSketch | None:
        row = self.connection.execute(
            """
            SELECT payload_json
            FROM plan_sketches
            WHERE mission_id = ? AND stage_id = ?
            ORDER BY created_at DESC, sketch_id DESC
            LIMIT 1
            """,
            (mission_id, stage_id),
        ).fetchone()
        if row is None:
            return None
        return PlanSketch.from_dict(json.loads(str(row["payload_json"])))

    def save_strategy_candidates(
        self,
        sketch_id: str,
        candidates: Iterable[StrategyCandidate],
    ) -> None:
        now = time.time()
        self.connection.executemany(
            """
            INSERT INTO strategy_candidates(
                candidate_id, sketch_id, planner_id, payload_json, created_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(candidate_id)
            DO UPDATE SET
                sketch_id = excluded.sketch_id,
                planner_id = excluded.planner_id,
                payload_json = excluded.payload_json
            """,
            [
                (
                    candidate.id,
                    sketch_id,
                    candidate.planner_id,
                    json.dumps(
                        candidate.to_dict(),
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                    now,
                )
                for candidate in candidates
            ],
        )
        self.connection.commit()

    def strategy_candidates(self, sketch_id: str) -> list[StrategyCandidate]:
        rows = self.connection.execute(
            """
            SELECT payload_json
            FROM strategy_candidates
            WHERE sketch_id = ?
            ORDER BY candidate_id
            """,
            (sketch_id,),
        ).fetchall()
        return [
            StrategyCandidate.from_dict(json.loads(str(row["payload_json"])))
            for row in rows
        ]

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
                json.dumps(payload or {}, separators=(",", ":"), sort_keys=True),
                time.time(),
            ),
        )
        self.connection.commit()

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
            INSERT INTO model_traces(player_index, request_json, response_json, error, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                player_index,
                json.dumps(request, separators=(",", ":"), sort_keys=True),
                json.dumps(response or {}, separators=(",", ":"), sort_keys=True),
                error,
                time.time(),
            ),
        )
        self.connection.commit()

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
                json.dumps(result or {}, separators=(",", ":"), sort_keys=True),
                error,
                time.time(),
            ),
        )
        self.connection.commit()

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
            clauses.append(
                "json_extract(context_json, '$.mission_id') = ?"
            )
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

    def register_alert(self, alert: Alert, cooldown_seconds: float) -> bool:
        now = time.time()
        row = self.connection.execute(
            "SELECT last_emitted FROM alerts WHERE fingerprint = ?",
            (alert.fingerprint,),
        ).fetchone()
        should_emit = row is None or now - float(row["last_emitted"] or 0) >= cooldown_seconds
        self.connection.execute(
            """
            INSERT INTO alerts(
                fingerprint, player_index, kind, severity, message, force_name, surface,
                tick, payload_json, first_seen, last_seen, last_emitted, resolved
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            ON CONFLICT(fingerprint)
            DO UPDATE SET
                severity = excluded.severity,
                message = excluded.message,
                tick = excluded.tick,
                payload_json = excluded.payload_json,
                last_seen = excluded.last_seen,
                last_emitted = CASE
                    WHEN excluded.last_emitted > alerts.last_emitted THEN excluded.last_emitted
                    ELSE alerts.last_emitted
                END,
                resolved = 0
            """,
            (
                alert.fingerprint,
                alert.player_index,
                alert.kind,
                alert.severity.value,
                alert.message,
                alert.force,
                alert.surface,
                alert.tick,
                json.dumps(alert.data, separators=(",", ":"), sort_keys=True),
                now,
                now,
                now if should_emit else 0,
            ),
        )
        self.connection.commit()
        return should_emit

    def unresolved_alerts(self, player_index: int | None = None) -> list[dict[str, Any]]:
        if player_index is None:
            rows = self.connection.execute(
                "SELECT * FROM alerts WHERE resolved = 0 ORDER BY severity DESC, last_seen DESC"
            ).fetchall()
        else:
            rows = self.connection.execute(
                """
                SELECT * FROM alerts
                WHERE resolved = 0 AND player_index IN (?, 0)
                ORDER BY severity DESC, last_seen DESC
                """,
                (player_index,),
            ).fetchall()
        return [
            {
                "fingerprint": str(row["fingerprint"]),
                "player_index": int(row["player_index"]),
                "kind": str(row["kind"]),
                "severity": str(row["severity"]),
                "message": str(row["message"]),
                "force": str(row["force_name"]),
                "surface": str(row["surface"]),
                "tick": int(row["tick"]),
                "data": json.loads(str(row["payload_json"])),
            }
            for row in rows
        ]

    def mark_events_processed(self, event_ids: Iterable[int]) -> None:
        now = time.time()
        self.connection.executemany(
            "INSERT OR IGNORE INTO processed_events(event_id, processed_at) VALUES (?, ?)",
            [(int(event_id), now) for event_id in event_ids],
        )
        self.connection.commit()

    def event_processed(self, event_id: int) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM processed_events WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        return row is not None

    def _migrate(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversation_turns(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                player_index INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_conversation_player
                ON conversation_turns(player_index, id);

            CREATE TABLE IF NOT EXISTS player_memory(
                player_index INTEGER NOT NULL,
                key TEXT NOT NULL,
                value_json TEXT NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY(player_index, key)
            );

            CREATE TABLE IF NOT EXISTS observations(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                player_index INTEGER NOT NULL,
                category TEXT NOT NULL,
                tick INTEGER NOT NULL,
                force_name TEXT NOT NULL,
                surface TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_observations_player
                ON observations(player_index, id);

            CREATE TABLE IF NOT EXISTS planner_artifacts(
                plan_id TEXT NOT NULL,
                revision INTEGER NOT NULL,
                revision_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY(plan_id, revision)
            );

            CREATE TABLE IF NOT EXISTS alerts(
                fingerprint TEXT PRIMARY KEY,
                player_index INTEGER NOT NULL,
                kind TEXT NOT NULL,
                severity TEXT NOT NULL,
                message TEXT NOT NULL,
                force_name TEXT NOT NULL,
                surface TEXT NOT NULL,
                tick INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                first_seen REAL NOT NULL,
                last_seen REAL NOT NULL,
                last_emitted REAL NOT NULL,
                resolved INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS model_traces(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                player_index INTEGER NOT NULL,
                request_json TEXT NOT NULL,
                response_json TEXT NOT NULL,
                error TEXT NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tool_traces(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_kind TEXT NOT NULL,
                player_index INTEGER NOT NULL,
                tool_name TEXT NOT NULL,
                permission TEXT NOT NULL,
                context_json TEXT NOT NULL,
                arguments_json TEXT NOT NULL,
                result_json TEXT NOT NULL,
                error TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tool_traces_player
                ON tool_traces(player_index, id);
            CREATE INDEX IF NOT EXISTS idx_tool_traces_name
                ON tool_traces(tool_name, id);

            CREATE TABLE IF NOT EXISTS processed_events(
                event_id INTEGER PRIMARY KEY,
                processed_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS plan_sketches(
                sketch_id TEXT PRIMARY KEY,
                mission_id TEXT NOT NULL,
                stage_id TEXT NOT NULL,
                capability_fingerprint TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_plan_sketches_mission
                ON plan_sketches(mission_id, stage_id);

            CREATE TABLE IF NOT EXISTS strategy_candidates(
                candidate_id TEXT PRIMARY KEY,
                sketch_id TEXT NOT NULL,
                planner_id TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_strategy_candidates_sketch
                ON strategy_candidates(sketch_id, candidate_id);

            CREATE TABLE IF NOT EXISTS mission_summaries(
                mission_id TEXT PRIMARY KEY,
                player_index INTEGER NOT NULL,
                summary TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            """
        )
        self.connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.connection.commit()
