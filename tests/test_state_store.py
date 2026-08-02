import sqlite3
import tempfile
import unittest
from pathlib import Path

from factorio_companion.copilot_models import (
    Alert,
    ArchitectureQuote,
    CatalogProfile,
    FactoryArchitecture,
    GoalSpec,
    Observation,
    PlanRevision,
    PlanSketch,
    RiskLevel,
    StrategyCandidate,
)
from factorio_companion.domain.world import CatalogIdentity, CatalogSnapshot
from factorio_companion.models import Position
from factorio_companion.state_store import (
    CompanionStateStore,
    FreshDatabaseRequired,
)
from factorio_companion.world_state import (
    BootstrapState,
    SurveySector,
    WorldProfile,
)


class StateStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = CompanionStateStore(str(Path(self.temp_dir.name) / "state.db"))

    def tearDown(self):
        self.store.close()
        self.temp_dir.cleanup()

    def test_repositories_share_one_connection_and_transaction_manager(self):
        repositories = (
            self.store.conversation_repository,
            self.store.observation_repository,
            self.store.planning_artifact_repository,
            self.store.catalog_repository,
            self.store.world_cache_repository,
            self.store.trace_repository,
            self.store.alert_repository,
            self.store.event_journal_repository,
        )
        self.assertTrue(
            all(
                repository.transaction_manager is self.store.transactions
                for repository in repositories
            )
        )
        self.assertTrue(
            all(
                repository.connection is self.store.connection
                for repository in repositories
            )
        )

    def test_conversation_memory_and_processed_events_survive_reopen(self):
        self.store.append_turn(1, "user", "fix power")
        self.store.set_memory(1, "persona", "quiet engineer")
        self.store.mark_events_processed([9])
        self.assertEqual(self.store.recent_conversation(1)[0]["content"], "fix power")
        self.assertEqual(self.store.memories(1)["persona"], "quiet engineer")
        self.assertTrue(self.store.event_processed(9))

    def test_observations_plans_and_alert_cooldowns_are_persisted(self):
        observation = Observation(
            "power",
            10,
            "player",
            "nauvis",
            {"satisfaction": 0.5},
            1,
        )
        self.store.save_observation(observation)
        self.assertEqual(self.store.latest_observations(1)[0], observation)

        goal = GoalSpec("goal-1", "power", "Power", 1, "player", "nauvis", 2)
        plan = PlanRevision("plan-1", 1, goal, "Power", "summary", ())
        self.store.save_plan(plan)
        self.assertEqual(
            self.store.load_plan("plan-1").revision_hash,
            plan.revision_hash,
        )

        alert = Alert(
            "fingerprint",
            "power",
            RiskLevel.HIGH,
            "Power is low.",
            1,
            "player",
            "nauvis",
            10,
        )
        self.assertTrue(self.store.register_alert(alert, 300))
        self.assertFalse(self.store.register_alert(alert, 300))
        self.assertEqual(self.store.unresolved_alerts(1)[0]["message"], "Power is low.")

    def test_mission_sketches_candidates_and_summaries_are_local(self):
        sketch = PlanSketch(
            "sketch-1",
            "mission-1",
            "stage-1",
            "Build science.",
            ("nauvis",),
            capability_fingerprint="cap-1",
        )
        candidate = StrategyCandidate(
            "candidate-1",
            "solid",
            sketch.id,
            True,
            {"transport-belt": 20},
        )
        self.store.save_plan_sketch(sketch)
        self.store.save_strategy_candidates(sketch.id, (candidate,))
        self.store.set_mission_summary(
            "mission-1",
            1,
            "Science stage is waiting for approval.",
            {"stage_id": "stage-1"},
        )
        self.assertEqual(self.store.load_plan_sketch(sketch.id), sketch)
        self.assertEqual(
            self.store.latest_plan_sketch("mission-1", "stage-1"),
            sketch,
        )
        self.assertEqual(
            self.store.strategy_candidates(sketch.id)[0],
            candidate,
        )
        self.assertEqual(
            self.store.mission_summary("mission-1")["payload"]["stage_id"],
            "stage-1",
        )

    def test_schema_one_persists_campaign_profiles_quotes_and_planning(self):
        profile = CatalogProfile(
            "base-1.0-normal",
            "1.0.0",
            "2.0.77",
            "normal",
            (),
        )
        quote = ArchitectureQuote(
            FactoryArchitecture.HYBRID_RAIL,
            True,
            100,
            4096,
            200,
            2.0,
        )
        self.store.save_catalog_profile(profile)
        self.store.save_architecture_quotes(
            "mission-1",
            "capability-1",
            (quote,),
        )
        self.store.save_catalog_planning(
            "mission-1",
            profile.manifest_hash,
            {"selected": "hybrid-rail"},
        )
        loaded_profile = self.store.load_catalog_profile(
            profile.id,
            profile.manifest_hash,
        )
        self.assertEqual(loaded_profile.id, profile.id)
        self.assertEqual(
            loaded_profile.manifest_hash,
            profile.manifest_hash,
        )
        self.assertEqual(
            self.store.architecture_quotes(
                "mission-1",
                "capability-1",
            ),
            [quote],
        )
        self.assertEqual(
            self.store.catalog_planning("mission-1")["payload"]["selected"],
            "hybrid-rail",
        )
        version = self.store.connection.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(version, 1)

    def test_catalog_fingerprint_change_invalidates_the_force_cache(self):
        first_identity = CatalogIdentity(
            "player",
            "capability-1",
            "2.0.77",
            (("base", "2.0.77"),),
        )
        second_identity = CatalogIdentity(
            "player",
            "capability-2",
            "2.0.77",
            (("base", "2.0.77"),),
        )
        first = CatalogSnapshot(first_identity, "[]", "[]", "[]", "[]", "[]")
        second = CatalogSnapshot(second_identity, "[]", "[]", "[]", "[]", "[]")

        self.store.save_catalog_snapshot(first)
        self.store.save_catalog_snapshot(second)

        self.assertIsNone(self.store.load_catalog_snapshot(first_identity))
        self.assertEqual(self.store.load_catalog_snapshot(second_identity), second)

    def test_existing_one_x_database_is_rejected_without_mutation(self):
        path = Path(self.temp_dir.name) / "legacy.db"
        connection = sqlite3.connect(path)
        connection.execute("CREATE TABLE legacy_state(id INTEGER PRIMARY KEY)")
        connection.execute("PRAGMA user_version = 5")
        connection.commit()
        connection.close()

        with self.assertRaisesRegex(
            FreshDatabaseRequired,
            "requires a fresh SQLite database",
        ):
            CompanionStateStore(str(path))

        connection = sqlite3.connect(path)
        try:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            version = connection.execute("PRAGMA user_version").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(tables, {"legacy_state"})
        self.assertEqual(version, 5)

    def test_world_state_is_cached_without_becoming_authoritative(self):
        profile = WorldProfile.from_dict(
            {
                "surface": "nauvis",
                "force": "player",
                "seed": 424242,
                "game_version": "2.0.77",
                "base_version": "2.0.77",
                "enemy_bases_enabled": False,
                "peaceful_mode": False,
                "active_mods": {"base": "2.0.77"},
            }
        )
        sector = SurveySector(
            "sector-1",
            "nauvis",
            "player",
            Position(0, 0),
            96,
            {"left": -96, "top": -96, "right": 96, "bottom": 96},
            ("patch-1",),
            120,
            coverage_complete=False,
            status="provisional",
        )
        bootstrap = BootstrapState(
            "bootstrap-1",
            1,
            "player",
            "nauvis",
            Position(0, 0),
            profile.profile_fingerprint,
            initial_inventory={"burner-mining-drill": 1},
            synthetic_start=True,
        )

        self.store.save_world_profile(profile)
        self.store.save_survey_sector(
            sector,
            profile.profile_fingerprint,
        )
        self.store.save_bootstrap_state(bootstrap)

        self.assertEqual(
            self.store.load_world_profile(profile.profile_fingerprint),
            profile,
        )
        self.assertEqual(
            self.store.cached_survey_sectors(profile.profile_fingerprint),
            [sector],
        )
        self.assertEqual(
            self.store.load_bootstrap_state("bootstrap-1"),
            bootstrap,
        )


if __name__ == "__main__":
    unittest.main()
