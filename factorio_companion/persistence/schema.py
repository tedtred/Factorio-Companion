from __future__ import annotations

import sqlite3
import time


class FreshDatabaseRequired(RuntimeError):
    """Raised when a Companion 1.x database is supplied to the 2.0 service."""


FRESH_DATABASE_MESSAGE = (
    "Factorio Companion 2.0 requires a fresh SQLite database; "
    "the existing database was left untouched."
)

SCHEMA_SQL = """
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


def initialize_schema(
    connection: sqlite3.Connection,
    *,
    product_major: int,
    schema_version: int,
) -> None:
    tables = {
        str(row[0])
        for row in connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
            """
        ).fetchall()
    }
    if tables:
        validate_existing_schema(
            connection,
            tables,
            product_major=product_major,
            schema_version=schema_version,
        )
        return

    connection.executescript(SCHEMA_SQL)
    connection.execute(
        """
        INSERT INTO companion_metadata(
            singleton, product_major, schema_version, created_at
        ) VALUES (1, ?, ?, ?)
        """,
        (product_major, schema_version, time.time()),
    )
    connection.execute(f"PRAGMA user_version = {schema_version}")
    connection.commit()


def validate_existing_schema(
    connection: sqlite3.Connection,
    tables: set[str],
    *,
    product_major: int,
    schema_version: int,
) -> None:
    if "companion_metadata" not in tables:
        raise FreshDatabaseRequired(FRESH_DATABASE_MESSAGE)
    metadata = connection.execute(
        """
        SELECT product_major, schema_version
        FROM companion_metadata
        WHERE singleton = 1
        """
    ).fetchone()
    if metadata is None or (
        int(metadata["product_major"]) != product_major
        or int(metadata["schema_version"]) != schema_version
    ):
        raise FreshDatabaseRequired(FRESH_DATABASE_MESSAGE)
