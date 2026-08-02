import unittest

from factorio_companion.domain.actions import MaterialAmount
from factorio_companion.domain.mission import (
    Mission,
    MissionGrant,
    MissionStage,
    MissionStatus,
    StageStatus,
)


class MissionAggregateTests(unittest.TestCase):
    def mission(self):
        return Mission(
            id="mission-1",
            objective="Launch a rocket",
            owner_player=1,
            force="player",
            envelope_hash="envelope-1",
            material_budget=(MaterialAmount("iron-plate", 100),),
            stages=(
                MissionStage("stage-1", "build"),
                MissionStage("stage-2", "verify"),
            ),
        )

    def test_approval_activates_one_stage_and_completion_advances(self):
        active = self.mission().approve(MissionGrant("envelope-1", 1, 100))

        self.assertEqual(active.status, MissionStatus.ACTIVE)
        self.assertEqual(active.current_stage_id, "stage-1")
        self.assertEqual(active.stages[0].status, StageStatus.ACTIVE)
        advanced = active.complete_stage("stage-1")
        self.assertEqual(advanced.current_stage_id, "stage-2")
        self.assertEqual(advanced.stages[1].status, StageStatus.ACTIVE)
        self.assertEqual(
            advanced.complete_stage("stage-2").status,
            MissionStatus.COMPLETE,
        )

    def test_grant_and_budget_are_enforced(self):
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.mission().approve(MissionGrant("wrong", 1, 100))

        active = self.mission().approve(MissionGrant("envelope-1", 1, 100))
        consumed = active.consume((MaterialAmount("iron-plate", 60),))
        self.assertEqual(consumed.consumed_materials[0].amount, 60)
        with self.assertRaisesRegex(ValueError, "budget exceeded"):
            consumed.consume((MaterialAmount("iron-plate", 41),))

    def test_terminal_mission_cannot_be_blocked_or_cancelled(self):
        active = self.mission().approve(MissionGrant("envelope-1", 1, 100))
        complete = active.complete_stage("stage-1").complete_stage("stage-2")

        with self.assertRaisesRegex(ValueError, "terminal"):
            complete.block("late blocker")
        with self.assertRaisesRegex(ValueError, "completed"):
            complete.cancel()
