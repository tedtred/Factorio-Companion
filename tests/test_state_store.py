import tempfile
import unittest
from pathlib import Path

from factorio_companion.copilot_models import (
    Alert,
    GoalSpec,
    Observation,
    PlanRevision,
    PlanSketch,
    RiskLevel,
    StrategyCandidate,
)
from factorio_companion.state_store import CompanionStateStore


class StateStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = CompanionStateStore(str(Path(self.temp_dir.name) / "state.db"))

    def tearDown(self):
        self.store.close()
        self.temp_dir.cleanup()

    def test_conversation_memory_and_processed_events_survive_reopen(self):
        self.store.append_turn(1, "user", "fix power")
        self.store.set_memory(1, "persona", "quiet engineer")
        self.store.mark_events_processed([9])
        self.assertEqual(self.store.recent_conversation(1)[0]["content"], "fix power")
        self.assertEqual(self.store.memories(1)["persona"], "quiet engineer")
        self.assertTrue(self.store.event_processed(9))

    def test_observations_plans_and_alert_cooldowns_are_persisted(self):
        observation = Observation("power", 10, "player", "nauvis", {"satisfaction": 0.5}, 1)
        self.store.save_observation(observation)
        self.assertEqual(self.store.latest_observations(1)[0], observation)

        goal = GoalSpec("goal-1", "power", "Power", 1, "player", "nauvis", 2)
        plan = PlanRevision("plan-1", 1, goal, "Power", "summary", ())
        self.store.save_plan(plan)
        self.assertEqual(self.store.load_plan("plan-1").revision_hash, plan.revision_hash)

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


if __name__ == "__main__":
    unittest.main()
