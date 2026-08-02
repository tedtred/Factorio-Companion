import unittest

from factorio_companion.models import (
    BridgeEvent,
    PlayerSnapshot,
    Position,
    WorldSnapshot,
)


class ModelTests(unittest.TestCase):
    def test_bridge_event_keeps_extra_payload(self):
        event = BridgeEvent.from_dict({"id": 7, "type": "user_order", "tick": 12, "text": "start blue science"})
        self.assertEqual(event.id, 7)
        self.assertEqual(event.payload["text"], "start blue science")

    def test_world_snapshot_resolves_player_for_event(self):
        snapshot = WorldSnapshot(
            tick=1,
            players=[PlayerSnapshot(2, "tedtred", "player", "nauvis", Position(10, 20))],
        )
        event = BridgeEvent.from_dict({"id": 1, "type": "user_order", "tick": 1, "player_index": 2})
        self.assertEqual(snapshot.player_for_event(event).name, "tedtred")

    def test_researched_technologies_returns_set(self):
        snapshot = WorldSnapshot.from_dict(
            {
                "tick": 1,
                "players": [],
                "forces": {"player": {"researched_technologies": ["automation", "logistics"]}},
            }
        )
        self.assertEqual(snapshot.researched_technologies("player"), {"automation", "logistics"})


if __name__ == "__main__":
    unittest.main()
