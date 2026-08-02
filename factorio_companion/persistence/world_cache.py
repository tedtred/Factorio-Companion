"""Fresh-world profile, survey, and bootstrap recovery cache."""

from __future__ import annotations

import json
import time

from factorio_companion.world_state import (
    BootstrapState,
    SurveySector,
    WorldProfile,
)

from .transactions import SqliteRepository


class WorldCacheRepository(SqliteRepository):
    def save_world_profile(self, profile: WorldProfile) -> None:
        self.connection.execute(
            """
            INSERT INTO world_profile_cache(
                profile_fingerprint, surface, force_name, payload_json,
                observed_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(profile_fingerprint)
            DO UPDATE SET
                surface = excluded.surface,
                force_name = excluded.force_name,
                payload_json = excluded.payload_json,
                observed_at = excluded.observed_at
            """,
            (
                profile.profile_fingerprint,
                profile.surface,
                profile.force,
                json.dumps(
                    profile.to_dict(),
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        self.commit()

    def load_world_profile(
        self,
        profile_fingerprint: str,
    ) -> WorldProfile | None:
        row = self.connection.execute(
            """
            SELECT payload_json
            FROM world_profile_cache
            WHERE profile_fingerprint = ?
            """,
            (profile_fingerprint,),
        ).fetchone()
        if row is None:
            return None
        return WorldProfile.from_dict(json.loads(str(row["payload_json"])))

    def save_survey_sector(
        self,
        sector: SurveySector,
        profile_fingerprint: str,
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO survey_summaries(
                profile_fingerprint, sector_id, surface, force_name,
                payload_json, observed_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(profile_fingerprint, sector_id)
            DO UPDATE SET
                surface = excluded.surface,
                force_name = excluded.force_name,
                payload_json = excluded.payload_json,
                observed_at = excluded.observed_at
            """,
            (
                profile_fingerprint,
                sector.id,
                sector.surface,
                sector.force,
                json.dumps(
                    sector.to_dict(),
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        self.commit()

    def cached_survey_sectors(
        self,
        profile_fingerprint: str,
    ) -> list[SurveySector]:
        rows = self.connection.execute(
            """
            SELECT payload_json
            FROM survey_summaries
            WHERE profile_fingerprint = ?
            ORDER BY sector_id
            """,
            (profile_fingerprint,),
        ).fetchall()
        return [
            SurveySector.from_dict(json.loads(str(row["payload_json"])))
            for row in rows
        ]

    def save_bootstrap_state(self, state: BootstrapState) -> None:
        self.connection.execute(
            """
            INSERT INTO bootstrap_notes(
                bootstrap_id, profile_fingerprint, payload_json, observed_at
            )
            VALUES (?, ?, ?, ?)
            ON CONFLICT(bootstrap_id)
            DO UPDATE SET
                profile_fingerprint = excluded.profile_fingerprint,
                payload_json = excluded.payload_json,
                observed_at = excluded.observed_at
            """,
            (
                state.id,
                state.world_profile_fingerprint,
                json.dumps(
                    state.to_dict(),
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        self.commit()

    def load_bootstrap_state(
        self,
        bootstrap_id: str,
    ) -> BootstrapState | None:
        row = self.connection.execute(
            """
            SELECT payload_json
            FROM bootstrap_notes
            WHERE bootstrap_id = ?
            """,
            (bootstrap_id,),
        ).fetchone()
        if row is None:
            return None
        return BootstrapState.from_dict(json.loads(str(row["payload_json"])))
