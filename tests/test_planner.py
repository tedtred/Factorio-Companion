import unittest

from factorio_companion.models import BridgeEvent, BuildIntent, PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.planner import BlueSciencePlanner


class PlannerTests(unittest.TestCase):
    def test_blue_science_plan_is_ghost_only_and_approval_ready(self):
        event = BridgeEvent.from_dict(
            {"id": 42, "type": "user_order", "tick": 100, "player_index": 1, "text": "start blue science"}
        )
        snapshot = WorldSnapshot(
            tick=100,
            players=[
                PlayerSnapshot(
                    index=1,
                    name="tedtred",
                    force="player",
                    surface="nauvis",
                    position=Position(0, 0),
                    inventory={"transport-belt": 10},
                )
            ],
            forces={"player": {"researched_technologies": ["automation"]}},
            surfaces=["nauvis"],
            planets=["nauvis", "vulcanus"],
        )
        intent = BuildIntent("blue_science", "Blue science", "test")

        plan = BlueSciencePlanner().plan(event, snapshot, intent)

        self.assertEqual(plan.id, "fc-blue-42")
        self.assertEqual(plan.target_player, 1)
        self.assertGreater(len(plan.entity_ghosts), 100)
        self.assertGreater(len(plan.tile_ghosts), 50)
        self.assertTrue(all(ghost.name != "character" for ghost in plan.entity_ghosts))
        self.assertIn("chemical-science-pack", plan.prerequisites)
        self.assertTrue(plan.missing_items)
        self.assertTrue(any("recipes" in action for action in plan.required_player_actions))


if __name__ == "__main__":
    unittest.main()
