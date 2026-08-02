"""Typed world observation repository."""

from __future__ import annotations

import json
import time

from factorio_companion.domain.gameplay import Observation

from .transactions import SqliteRepository


class ObservationRepository(SqliteRepository):
    def save_observation(self, observation: Observation) -> None:
        self.connection.execute(
            """
            INSERT INTO observations(
                player_index, category, tick, force_name, surface,
                payload_json, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                observation.player_index,
                observation.category,
                observation.tick,
                observation.force,
                observation.surface,
                json.dumps(
                    observation.data.to_dict(),
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        self.commit()

    def latest_observations(
        self,
        player_index: int,
        limit: int = 12,
    ) -> list[Observation]:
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
