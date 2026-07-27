import unittest

from factorio_companion.factory_skills import choose_skill, create_factory_task
from factorio_companion.models import BridgeEvent, PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.tasks import StepType, TaskStatus


class TaskEngineModelTests(unittest.TestCase):
    def snapshot(self):
        return WorldSnapshot(
            tick=1,
            players=[PlayerSnapshot(1, "tedtred", "player", "nauvis", Position(0, 0))],
        )

    def test_choose_skill_maps_factory_goals(self):
        self.assertEqual(choose_skill("please fix power"), "fix_power")
        self.assertEqual(choose_skill("get green science running"), "start_green_science")
        self.assertEqual(choose_skill("start blue science"), "progress_to_blue_science")

    def test_create_task_has_approval_status_and_worker_steps(self):
        event = BridgeEvent.from_dict(
            {"id": 9, "type": "user_order", "tick": 1, "player_index": 1, "text": "start blue science"}
        )
        task = create_factory_task("progress_to_blue_science", event, self.snapshot())
        self.assertEqual(task.id, "fc-task-9")
        self.assertEqual(task.status, TaskStatus.AWAITING_APPROVAL)
        self.assertIn(StepType.WITHDRAW, {step.type for step in task.steps})
        self.assertIn(StepType.BUILD, {step.type for step in task.steps})
        self.assertIn("assembling-machine-2", task.required_items)


if __name__ == "__main__":
    unittest.main()
