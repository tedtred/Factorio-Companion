"""Alert cooldown and unresolved-alert repository."""

from __future__ import annotations

import json
import time
from typing import Any

from factorio_companion.contracts.models.runtime import Alert

from .transactions import SqliteRepository


class AlertRepository(SqliteRepository):
    def register_alert(self, alert: Alert, cooldown_seconds: float) -> bool:
        now = time.time()
        row = self.connection.execute(
            "SELECT last_emitted FROM alerts WHERE fingerprint = ?",
            (alert.fingerprint,),
        ).fetchone()
        should_emit = (
            row is None
            or now - float(row["last_emitted"] or 0) >= cooldown_seconds
        )
        self.connection.execute(
            """
            INSERT INTO alerts(
                fingerprint, player_index, kind, severity, message,
                force_name, surface, tick, payload_json, first_seen,
                last_seen, last_emitted, resolved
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
                    WHEN excluded.last_emitted > alerts.last_emitted
                    THEN excluded.last_emitted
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
        self.commit()
        return should_emit

    def unresolved_alerts(
        self,
        player_index: int | None = None,
    ) -> list[dict[str, Any]]:
        if player_index is None:
            rows = self.connection.execute(
                "SELECT * FROM alerts WHERE resolved = 0 "
                "ORDER BY severity DESC, last_seen DESC"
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
