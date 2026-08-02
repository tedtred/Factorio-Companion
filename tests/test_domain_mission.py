import unittest

from factorio_companion.domain.actions import MaterialAmount
from factorio_companion.domain.enums import MissionStageStatus, MissionStatus
from factorio_companion.domain.mission import (
    Mission,
    MissionEnvelope,
    MissionGrant,
    MissionSpec,
    MissionStage,
)


def make_mission(
    *,
    mission_id: str = "mission-1",
    objective: str = "Launch a rocket",
    status: MissionStatus = MissionStatus.AWAITING_APPROVAL,
) -> Mission:
    spec = MissionSpec(mission_id, objective, objective, 1, "player")
    envelope = MissionEnvelope(
        mission_id,
        1,
        "player",
        ("nauvis",),
        (),
        material_budget={"iron-plate": 100},
    )
    return Mission(
        spec,
        envelope,
        (
            MissionStage("stage-1", mission_id, 1, "build", "Build"),
            MissionStage("stage-2", mission_id, 2, "verify", "Verify"),
        ),
        status=status,
    )


class MissionAggregateTests(unittest.TestCase):
    def test_approval_activates_one_stage_and_completion_advances(self):
        mission = make_mission()
        active = mission.approve(
            MissionGrant(mission.id, mission.envelope_hash, 1, 100)
        )

        self.assertEqual(active.status, MissionStatus.ACTIVE)
        self.assertEqual(active.current_stage_id, "stage-1")
        self.assertEqual(active.stages[0].status, MissionStageStatus.PLANNING)
        advanced = active.complete_stage("stage-1")
        self.assertEqual(advanced.current_stage_id, "stage-2")
        self.assertEqual(advanced.stages[1].status, MissionStageStatus.PLANNING)
        self.assertEqual(
            advanced.complete_stage("stage-2").status,
            MissionStatus.COMPLETE,
        )

    def test_grant_and_budget_are_enforced(self):
        mission = make_mission()
        with self.assertRaisesRegex(ValueError, "does not match"):
            mission.approve(MissionGrant(mission.id, "wrong", 1, 100))

        active = mission.approve(
            MissionGrant(mission.id, mission.envelope_hash, 1, 100)
        )
        consumed = active.consume((MaterialAmount("iron-plate", 60),))
        self.assertEqual(consumed.consumed_materials["iron-plate"], 60)
        with self.assertRaisesRegex(ValueError, "budget exceeded"):
            consumed.consume((MaterialAmount("iron-plate", 41),))

    def test_terminal_mission_cannot_be_blocked_or_cancelled(self):
        mission = make_mission()
        active = mission.approve(
            MissionGrant(mission.id, mission.envelope_hash, 1, 100)
        )
        complete = active.complete_stage("stage-1").complete_stage("stage-2")

        with self.assertRaisesRegex(ValueError, "terminal"):
            complete.block("late blocker")
        with self.assertRaisesRegex(ValueError, "completed"):
            complete.cancel()
