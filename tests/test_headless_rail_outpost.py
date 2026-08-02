from __future__ import annotations

import unittest

from scripts.run_headless_rail_outpost import (
    RAIL_FIXTURE_STOCK,
    prepare_world,
)


class HeadlessRailOutpostTests(unittest.TestCase):
    def test_world_clear_is_followed_by_explicit_depot_registration(self) -> None:
        class Scenario:
            def __init__(self) -> None:
                self.actions: list[dict[str, object]] = []

            def remote(self, _interface, _method, payload):
                self.actions.append(payload)
                action = payload["action"]
                if action == "research_technologies":
                    return {
                        "ok": True,
                        "technologies": list(payload["technologies"]),
                    }
                if action == "create_powered_depot":
                    return {"ok": True, "depots": [{"unit_number": 1}]}
                if action == "create_resources":
                    return {"ok": True, "positions": list(payload["positions"])}
                return {"ok": True}

        scenario = Scenario()
        result = prepare_world(scenario, railway_unlocked=True)

        self.assertEqual(
            [value["action"] for value in scenario.actions[:3]],
            [
                "prepare_campaign_area",
                "research_technologies",
                "create_powered_depot",
            ],
        )
        self.assertEqual(result["depot_count"], 1)
        depot = scenario.actions[2]
        self.assertEqual(depot["supplies"], RAIL_FIXTURE_STOCK)
        self.assertTrue(
            {
                "rail",
                "underground-belt",
                "pipe-to-ground",
                "electric-mining-drill",
                "locomotive",
                "cargo-wagon",
                "train-stop",
            }.issubset(RAIL_FIXTURE_STOCK)
        )
        self.assertGreaterEqual(RAIL_FIXTURE_STOCK["steel-chest"], 144)


if __name__ == "__main__":
    unittest.main()
