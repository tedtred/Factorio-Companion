import unittest
from tempfile import TemporaryDirectory

from factorio_companion.models import BridgeEvent, PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.reasoners import RuleBasedReasoner
from factorio_companion.service import CompanionService
from factorio_companion.state_store import CompanionStateStore
from factorio_companion.tasks import CompanionTask, StepStatus, TaskStatus


class FakeBridge:
    def __init__(self, events):
        self.events = events
        self.task_store = {}
        self.worker_steps = []
        self.messages = []
        self.applied = []

    def poll(self):
        events = self.events
        self.events = []
        return events

    def snapshot(self):
        return WorldSnapshot(
            tick=1,
            players=[PlayerSnapshot(1, "tedtred", "player", "nauvis", Position(0, 0))],
            forces={"player": {"researched_technologies": []}},
        )

    def propose(self, plan):
        return {"ok": True, "plan": {"status": "pending_approval"}}

    def apply(self, plan_id):
        self.applied.append(plan_id)
        return {"ok": True, "status": "applied"}

    def upsert_task(self, task: CompanionTask):
        self.task_store[task.id] = CompanionTask.from_dict(task.to_dict())
        return {"ok": True, "task": {"id": task.id, "status": task.status.value}}

    def tasks(self, status=None):
        tasks = list(self.task_store.values())
        if status:
            tasks = [task for task in tasks if task.status.value == status]
        return [CompanionTask.from_dict(task.to_dict()) for task in tasks]

    def worker_step(self, task_id, step):
        self.worker_steps.append((task_id, step.type.value))
        return {"ok": True, "status": "complete", "message": step.description}

    def say(self, message, player_index=None):
        self.messages.append((player_index, message))
        return {"ok": True}


class ServiceTests(unittest.TestCase):
    def test_user_order_creates_approval_gated_task(self):
        bridge = FakeBridge(
            [BridgeEvent.from_dict({"id": 1, "type": "user_order", "tick": 1, "player_index": 1, "text": "fix power"})]
        )
        service = CompanionService(bridge, RuleBasedReasoner())
        service.run_once()

        task = bridge.task_store["fc-task-1"]
        self.assertEqual(task.status, TaskStatus.AWAITING_APPROVAL)
        self.assertEqual(task.skill, "fix_power")
        self.assertTrue(any("approve" in message for _, message in bridge.messages))

    def test_approved_task_advances_on_following_ticks(self):
        bridge = FakeBridge(
            [BridgeEvent.from_dict({"id": 1, "type": "user_order", "tick": 1, "player_index": 1, "text": "fix power"})]
        )
        service = CompanionService(bridge, RuleBasedReasoner())
        service.run_once()

        bridge.events = [BridgeEvent.from_dict({"id": 2, "type": "task_approved", "tick": 2, "task_id": "fc-task-1"})]
        service.run_once()
        service.run_once()
        service.run_once()

        task = bridge.task_store["fc-task-1"]
        self.assertIn(task.status, {TaskStatus.ACTIVE, TaskStatus.WORKING, TaskStatus.COMPLETE})
        self.assertGreater(task.current_step, 0)
        self.assertTrue(any(step.status == StepStatus.COMPLETE for step in task.steps))

    def test_approved_plan_is_still_supported_for_ghost_preview(self):
        bridge = FakeBridge([BridgeEvent.from_dict({"id": 2, "type": "plan_approved", "tick": 2, "plan_id": "fc-blue-1"})])
        service = CompanionService(bridge, RuleBasedReasoner())
        service.run_once()
        self.assertEqual(bridge.applied, ["fc-blue-1"])

    def test_v2_events_are_acknowledged_after_processing(self):
        class AckBridge(FakeBridge):
            def __init__(self, events):
                super().__init__(events)
                self.acked = []

            def ack_events(self, event_ids):
                self.acked.extend(event_ids)
                return {"ok": True, "acked": len(event_ids)}

        bridge = AckBridge(
            [BridgeEvent.from_dict({"id": 8, "type": "paused", "tick": 2})]
        )
        CompanionService(bridge, RuleBasedReasoner()).run_once()
        self.assertEqual(bridge.acked, [8])

    def test_protocol_v2_plan_approval_does_not_apply_legacy_ghosts(self):
        bridge = FakeBridge(
            [
                BridgeEvent.from_dict(
                    {
                        "id": 3,
                        "type": "plan_approved",
                        "tick": 2,
                        "plan_id": "plan-v2",
                        "protocol_version": 2,
                    }
                )
            ]
        )
        CompanionService(bridge, RuleBasedReasoner()).run_once()
        self.assertEqual(bridge.applied, [])

    def test_periodic_snapshot_is_saved_as_shared_observation(self):
        with TemporaryDirectory() as directory:
            store = CompanionStateStore(f"{directory}/state.db")
            try:
                CompanionService(
                    FakeBridge([]),
                    RuleBasedReasoner(),
                    state_store=store,
                    observation_seconds=0,
                ).run_once()
                observations = store.latest_observations(1)
                self.assertEqual(len(observations), 1)
                self.assertEqual(observations[0].category, "overview")
                self.assertEqual(observations[0].player_index, 0)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
