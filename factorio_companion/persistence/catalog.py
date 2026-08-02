"""Catalog profiles, prototype caches, architecture quotes, and batch plans."""

from __future__ import annotations

import json
import time
from collections.abc import Iterable
from typing import Any

from factorio_companion.domain.factory import ArchitectureQuote, CatalogProfile
from factorio_companion.domain.world import CatalogIdentity, CatalogSnapshot

from .transactions import SqliteRepository


class CatalogRepository(SqliteRepository):
    def save_catalog_profile(self, profile: CatalogProfile) -> None:
        self.connection.execute(
            """
            INSERT INTO catalog_profiles(
                profile_id, manifest_hash, source_game_version,
                runtime_game_version, payload_json, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(profile_id, manifest_hash)
            DO UPDATE SET
                source_game_version = excluded.source_game_version,
                runtime_game_version = excluded.runtime_game_version,
                payload_json = excluded.payload_json
            """,
            (
                profile.id,
                profile.manifest_hash,
                profile.source_game_version,
                profile.runtime_game_version,
                json.dumps(
                    profile.to_dict(),
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        self.commit()

    def load_catalog_profile(
        self,
        profile_id: str,
        manifest_hash: str = "",
    ) -> CatalogProfile | None:
        if manifest_hash:
            row = self.connection.execute(
                """
                SELECT payload_json
                FROM catalog_profiles
                WHERE profile_id = ? AND manifest_hash = ?
                """,
                (profile_id, manifest_hash),
            ).fetchone()
        else:
            row = self.connection.execute(
                """
                SELECT payload_json
                FROM catalog_profiles
                WHERE profile_id = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (profile_id,),
            ).fetchone()
        if row is None:
            return None
        return CatalogProfile.from_dict(json.loads(str(row["payload_json"])))

    def save_catalog_snapshot(self, snapshot: CatalogSnapshot) -> None:
        identity = snapshot.identity
        mod_versions_json = json.dumps(
            identity.mod_versions,
            separators=(",", ":"),
        )
        with self._transactions.transaction() as connection:
            connection.execute(
                """
                DELETE FROM catalog_snapshots
                WHERE force_name = ?
                  AND NOT (
                    capability_fingerprint = ?
                    AND game_version = ?
                    AND mod_versions_json = ?
                  )
                """,
                (
                    identity.force,
                    identity.capability_fingerprint,
                    identity.game_version,
                    mod_versions_json,
                ),
            )
            connection.execute(
                """
                INSERT INTO catalog_snapshots(
                    force_name, capability_fingerprint, game_version,
                    mod_versions_json, recipes_json, machines_json,
                    items_json, entities_json, resources_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(
                    force_name, capability_fingerprint, game_version,
                    mod_versions_json
                ) DO UPDATE SET
                    recipes_json = excluded.recipes_json,
                    machines_json = excluded.machines_json,
                    items_json = excluded.items_json,
                    entities_json = excluded.entities_json,
                    resources_json = excluded.resources_json
                """,
                (
                    identity.force,
                    identity.capability_fingerprint,
                    identity.game_version,
                    mod_versions_json,
                    snapshot.recipes_json,
                    snapshot.machines_json,
                    snapshot.items_json,
                    snapshot.entities_json,
                    snapshot.resources_json,
                    time.time(),
                ),
            )

    def load_catalog_snapshot(
        self,
        identity: CatalogIdentity,
    ) -> CatalogSnapshot | None:
        row = self.connection.execute(
            """
            SELECT recipes_json, machines_json, items_json,
                   entities_json, resources_json
            FROM catalog_snapshots
            WHERE force_name = ?
              AND capability_fingerprint = ?
              AND game_version = ?
              AND mod_versions_json = ?
            """,
            (
                identity.force,
                identity.capability_fingerprint,
                identity.game_version,
                json.dumps(identity.mod_versions, separators=(",", ":")),
            ),
        ).fetchone()
        if row is None:
            return None
        return CatalogSnapshot(
            identity=identity,
            recipes_json=str(row["recipes_json"]),
            machines_json=str(row["machines_json"]),
            items_json=str(row["items_json"]),
            entities_json=str(row["entities_json"]),
            resources_json=str(row["resources_json"]),
        )

    def save_architecture_quotes(
        self,
        mission_id: str,
        capability_fingerprint: str,
        quotes: Iterable[ArchitectureQuote],
    ) -> None:
        now = time.time()
        self.connection.executemany(
            """
            INSERT INTO architecture_quotes(
                mission_id, architecture, capability_fingerprint,
                payload_json, created_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(mission_id, architecture, capability_fingerprint)
            DO UPDATE SET
                payload_json = excluded.payload_json,
                created_at = excluded.created_at
            """,
            [
                (
                    mission_id,
                    quote.architecture.value,
                    capability_fingerprint,
                    json.dumps(
                        quote.to_dict(),
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                    now,
                )
                for quote in quotes
            ],
        )
        self.commit()

    def architecture_quotes(
        self,
        mission_id: str,
        capability_fingerprint: str = "",
    ) -> list[ArchitectureQuote]:
        if capability_fingerprint:
            rows = self.connection.execute(
                """
                SELECT payload_json
                FROM architecture_quotes
                WHERE mission_id = ? AND capability_fingerprint = ?
                ORDER BY architecture
                """,
                (mission_id, capability_fingerprint),
            ).fetchall()
        else:
            rows = self.connection.execute(
                """
                SELECT payload_json
                FROM architecture_quotes
                WHERE mission_id = ?
                  AND capability_fingerprint = (
                    SELECT capability_fingerprint
                    FROM architecture_quotes
                    WHERE mission_id = ?
                    ORDER BY created_at DESC
                    LIMIT 1
                  )
                ORDER BY architecture
                """,
                (mission_id, mission_id),
            ).fetchall()
        return [
            ArchitectureQuote.from_dict(json.loads(str(row["payload_json"])))
            for row in rows
        ]

    def save_catalog_planning(
        self,
        mission_id: str,
        profile_hash: str,
        payload: dict[str, Any],
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO catalog_planning(
                mission_id, profile_hash, payload_json, updated_at
            )
            VALUES (?, ?, ?, ?)
            ON CONFLICT(mission_id)
            DO UPDATE SET
                profile_hash = excluded.profile_hash,
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            (
                mission_id,
                profile_hash,
                json.dumps(payload, separators=(",", ":"), sort_keys=True),
                time.time(),
            ),
        )
        self.commit()

    def catalog_planning(self, mission_id: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            """
            SELECT profile_hash, payload_json, updated_at
            FROM catalog_planning
            WHERE mission_id = ?
            """,
            (mission_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "mission_id": mission_id,
            "profile_hash": str(row["profile_hash"]),
            "payload": json.loads(str(row["payload_json"])),
            "updated_at": float(row["updated_at"]),
        }
