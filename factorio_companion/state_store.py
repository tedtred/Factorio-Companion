from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

from factorio_companion.contracts.models.world import (
    Observation,
)
from factorio_companion.contracts.models.factory import (
    ArchitectureQuote,
    CatalogProfile,
)
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.contracts.models.planning import (
    PlanRevision,
)
from factorio_companion.contracts.models.runtime import (
    Alert,
)
from .domain.world import CatalogIdentity, CatalogSnapshot
from .world_state import BootstrapState, SurveySector, WorldProfile


PRODUCT_MAJOR_VERSION = 2
SCHEMA_VERSION = 1


class FreshDatabaseRequired(RuntimeError):
    """Raised when a Companion 1.x database is supplied to the 2.0 service."""


class CompanionStateStore:
    def __init__(self, path: str = "/state/factorio-companion.db"):
        self.path = path
        database_path = Path(path)
        if path != ":memory:":
            database_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        try:
            self._initialize_schema()
        except Exception:
            self.connection.close()
            raise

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
        self.connection.commit()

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
        return CatalogProfile.from_dict(
            json.loads(str(row["payload_json"]))
        )

    def save_catalog_snapshot(self, snapshot: CatalogSnapshot) -> None:
        identity = snapshot.identity
        mod_versions_json = json.dumps(
            identity.mod_versions,
            separators=(",", ":"),
        )
        self.connection.execute(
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
        self.connection.execute(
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
        self.connection.commit()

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
        self.connection.commit()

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
            ArchitectureQuote.from_dict(
                json.loads(str(row["payload_json"]))
            )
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
                json.dumps(
                    payload,
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        self.connection.commit()

    def catalog_planning(
        self,
        mission_id: str,
    ) -> dict[str, Any] | None:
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
        self.connection.commit()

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
        self.connection.commit()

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
        self.connection.commit()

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
        return BootstrapState.from_dict(
            json.loads(str(row["payload_json"]))
        )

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

    def _initialize_schema(self) -> None:
        tables = {
            str(row[0])
            for row in self.connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                """
            ).fetchall()
        }
        if tables:
            if "companion_metadata" not in tables:
                raise FreshDatabaseRequired(
                    "Factorio Companion 2.0 requires a fresh SQLite database; "
                    "the existing database was left untouched."
                )
            metadata = self.connection.execute(
                """
                SELECT product_major, schema_version
                FROM companion_metadata
                WHERE singleton = 1
                """
            ).fetchone()
            if metadata is None or (
                int(metadata["product_major"]) != PRODUCT_MAJOR_VERSION
                or int(metadata["schema_version"]) != SCHEMA_VERSION
            ):
                raise FreshDatabaseRequired(
                    "Factorio Companion 2.0 requires a fresh SQLite database; "
                    "the existing database was left untouched."
                )
            return

        self.connection.executescript(
            """
            CREATE TABLE companion_metadata(
                singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                product_major INTEGER NOT NULL,
                schema_version INTEGER NOT NULL,
                created_at REAL NOT NULL
            );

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

            CREATE TABLE IF NOT EXISTS catalog_profiles(
                profile_id TEXT NOT NULL,
                manifest_hash TEXT NOT NULL,
                source_game_version TEXT NOT NULL,
                runtime_game_version TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY(profile_id, manifest_hash)
            );

            CREATE TABLE catalog_snapshots(
                force_name TEXT NOT NULL,
                capability_fingerprint TEXT NOT NULL,
                game_version TEXT NOT NULL,
                mod_versions_json TEXT NOT NULL,
                recipes_json TEXT NOT NULL,
                machines_json TEXT NOT NULL,
                items_json TEXT NOT NULL,
                entities_json TEXT NOT NULL,
                resources_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY(
                    force_name,
                    capability_fingerprint,
                    game_version,
                    mod_versions_json
                )
            );

            CREATE TABLE IF NOT EXISTS architecture_quotes(
                mission_id TEXT NOT NULL,
                architecture TEXT NOT NULL,
                capability_fingerprint TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY(
                    mission_id,
                    architecture,
                    capability_fingerprint
                )
            );
            CREATE INDEX IF NOT EXISTS idx_architecture_quotes_mission
                ON architecture_quotes(mission_id, created_at);

            CREATE TABLE IF NOT EXISTS catalog_planning(
                mission_id TEXT PRIMARY KEY,
                profile_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS world_profile_cache(
                profile_fingerprint TEXT PRIMARY KEY,
                surface TEXT NOT NULL,
                force_name TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                observed_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_world_profile_surface
                ON world_profile_cache(surface, force_name, observed_at);

            CREATE TABLE IF NOT EXISTS survey_summaries(
                profile_fingerprint TEXT NOT NULL,
                sector_id TEXT NOT NULL,
                surface TEXT NOT NULL,
                force_name TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                observed_at REAL NOT NULL,
                PRIMARY KEY(profile_fingerprint, sector_id)
            );
            CREATE INDEX IF NOT EXISTS idx_survey_summaries_world
                ON survey_summaries(
                    profile_fingerprint,
                    surface,
                    force_name
                );

            CREATE TABLE IF NOT EXISTS bootstrap_notes(
                bootstrap_id TEXT PRIMARY KEY,
                profile_fingerprint TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                observed_at REAL NOT NULL
            );
            """
        )
        self.connection.execute(
            """
            INSERT INTO companion_metadata(
                singleton, product_major, schema_version, created_at
            ) VALUES (1, ?, ?, ?)
            """,
            (PRODUCT_MAJOR_VERSION, SCHEMA_VERSION, time.time()),
        )
        self.connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.connection.commit()
