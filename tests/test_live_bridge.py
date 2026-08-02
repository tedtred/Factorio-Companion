import os
import unittest
from uuid import uuid4

from factorio_companion.bridge import BridgeError, FactorioBridge
from factorio_companion.config import Settings
from factorio_companion.copilot_models import GoalSpec, PlanAction, PlanRevision
from factorio_companion.models import Position


@unittest.skipUnless(os.getenv("FC_LIVE_TEST") == "1", "set FC_LIVE_TEST=1 to test a running headless server")
class LiveBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        settings = Settings.from_env()
        if not settings.rcon_password:
            raise unittest.SkipTest("FACTORIO_RCON_PASSWORD is required")
        cls.bridge = FactorioBridge.from_connection(
            settings.rcon_host,
            settings.rcon_port,
            settings.rcon_password,
            settings.bridge_secret,
            settings.snapshot_radius,
        )

    def test_protocol_v2_ping_snapshot_and_observations(self):
        ping = self.bridge.ping()
        self.assertEqual(ping["protocol_version"], 2)
        self.assertEqual(ping["schema_version"], 1)
        self.assertEqual(ping["plan_revision_schema"], 6)

        snapshot = self.bridge.snapshot()
        self.assertGreaterEqual(snapshot.tick, 0)

        observation = self.bridge.observe("overview")
        self.assertEqual(observation.category, "overview")
        self.assertGreaterEqual(observation.tick, 0)

    def test_live_catalog_is_paginated_and_parseable(self):
        catalog = self.bridge.prototype_catalog(page_size=50)
        self.assertTrue(catalog["recipes"])
        self.assertTrue(catalog["machines"])

    def test_staged_plan_replays_until_ack_and_cannot_execute_without_approval(self):
        suffix = uuid4().hex
        plan = PlanRevision(
            plan_id=f"live-plan-{suffix}",
            revision=1,
            goal=GoalSpec(
                id=f"live-goal-{suffix}",
                text="live approval gate check",
                title="Live gate check",
                player_index=1,
                force="player",
                surface="nauvis",
            ),
            title="Live gate check",
            summary="No-op plan used by the headless integration harness.",
            actions=(
                PlanAction(
                    id=f"live-move-{suffix}",
                    type="move_to",
                    description="Exercise the approval gate.",
                    payload={"position": {"x": 0, "y": 0}},
                    idempotency_key=f"live-move-{suffix}",
                ),
            ),
            anchor=Position(0, 0),
        )

        first = self.bridge.stage_plan(plan)
        second = self.bridge.stage_plan(plan)
        self.assertEqual(first["status"], "pending_approval")
        self.assertEqual(second["plan"]["revision_hash"], plan.revision_hash)

        first_poll = self.bridge.poll()
        second_poll = self.bridge.poll()
        event = next(item for item in first_poll if item.payload.get("plan_id") == plan.plan_id)
        self.assertIn(event.id, {item.id for item in second_poll})
        self.bridge.ack_events([event.id])
        self.assertNotIn(event.id, {item.id for item in self.bridge.poll()})

        execution_id = str(first["execution"]["id"])
        with self.assertRaisesRegex(BridgeError, "not active"):
            self.bridge.work_package_step(execution_id, "package-1")
        stored = next(
            item for item in self.bridge.executions() if item.id == execution_id
        )
        self.assertEqual(stored.phase.value, "inspect")


if __name__ == "__main__":
    unittest.main()
