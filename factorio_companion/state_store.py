"""Compatibility facade for the schema-1 local persistence repositories."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from .persistence.alerts import AlertRepository
from .persistence.catalog import CatalogRepository
from .persistence.conversation import ConversationRepository
from .persistence.event_journal import EventJournalRepository
from .persistence.observations import ObservationRepository
from .persistence.planning_artifacts import PlanningArtifactRepository
from .persistence.schema import FreshDatabaseRequired as FreshDatabaseRequired
from .persistence.schema import initialize_schema
from .persistence.traces import TraceRepository
from .persistence.transactions import SqliteTransactionManager
from .persistence.world_cache import WorldCacheRepository

PRODUCT_MAJOR_VERSION = 2
SCHEMA_VERSION = 1

_METHOD_REPOSITORIES = {
    "append_turn": "conversation_repository",
    "recent_conversation": "conversation_repository",
    "set_memory": "conversation_repository",
    "memories": "conversation_repository",
    "save_observation": "observation_repository",
    "latest_observations": "observation_repository",
    "save_plan": "planning_artifact_repository",
    "load_plan": "planning_artifact_repository",
    "save_plan_sketch": "planning_artifact_repository",
    "load_plan_sketch": "planning_artifact_repository",
    "latest_plan_sketch": "planning_artifact_repository",
    "save_strategy_candidates": "planning_artifact_repository",
    "strategy_candidates": "planning_artifact_repository",
    "save_catalog_profile": "catalog_repository",
    "load_catalog_profile": "catalog_repository",
    "save_catalog_snapshot": "catalog_repository",
    "load_catalog_snapshot": "catalog_repository",
    "save_architecture_quotes": "catalog_repository",
    "architecture_quotes": "catalog_repository",
    "save_catalog_planning": "catalog_repository",
    "catalog_planning": "catalog_repository",
    "save_world_profile": "world_cache_repository",
    "load_world_profile": "world_cache_repository",
    "save_survey_sector": "world_cache_repository",
    "cached_survey_sectors": "world_cache_repository",
    "save_bootstrap_state": "world_cache_repository",
    "load_bootstrap_state": "world_cache_repository",
    "set_mission_summary": "trace_repository",
    "mission_summary": "trace_repository",
    "record_model_trace": "trace_repository",
    "record_tool_trace": "trace_repository",
    "recent_tool_traces": "trace_repository",
    "register_alert": "alert_repository",
    "unresolved_alerts": "alert_repository",
    "mark_events_processed": "event_journal_repository",
    "event_processed": "event_journal_repository",
}


class CompanionStateStore:
    """Preserve the 2.x store API while repositories own persistence behavior."""

    def __init__(self, path: str = "/state/factorio-companion.db") -> None:
        self.path = path
        database_path = Path(path)
        if path != ":memory:":
            database_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        try:
            initialize_schema(
                self.connection,
                product_major=PRODUCT_MAJOR_VERSION,
                schema_version=SCHEMA_VERSION,
            )
        except Exception:
            self.connection.close()
            raise

        self.transactions = SqliteTransactionManager(self.connection)
        self.conversation_repository = ConversationRepository(self.transactions)
        self.observation_repository = ObservationRepository(self.transactions)
        self.planning_artifact_repository = PlanningArtifactRepository(
            self.transactions
        )
        self.catalog_repository = CatalogRepository(self.transactions)
        self.world_cache_repository = WorldCacheRepository(self.transactions)
        self.trace_repository = TraceRepository(self.transactions)
        self.alert_repository = AlertRepository(self.transactions)
        self.event_journal_repository = EventJournalRepository(self.transactions)

    def __getattr__(self, name: str) -> Any:
        repository_name = _METHOD_REPOSITORIES.get(name)
        if repository_name is None:
            raise AttributeError(name)
        repository = object.__getattribute__(self, repository_name)
        return getattr(repository, name)

    def close(self) -> None:
        self.transactions.close()


__all__ = ["CompanionStateStore", "FreshDatabaseRequired"]
