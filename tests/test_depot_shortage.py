"""A granted plan the depot cannot supply is said, not waited on in silence."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from factorio_companion.adapters.mission_coordinator import (
    depot_shortages,
    readable_blocker,
)


def plan(required: dict[str, int], *modes: str) -> SimpleNamespace:
    return SimpleNamespace(
        required_items=required,
        work_packages=tuple(SimpleNamespace(supply_mode=mode) for mode in modes),
    )


CHESTS = {
    "player": [
        {"surface": "nauvis", "inventory": {"transport-belt": 1500, "rail": 400}},
        {"surface": "nauvis", "inventory": {"transport-belt": 500}},
        {"surface": "vulcanus", "inventory": {"transport-belt": 9000}},
    ],
    "enemy": [{"surface": "nauvis", "inventory": {"transport-belt": 9000}}],
}


class DepotShortageTests(unittest.TestCase):
    def test_a_plan_the_depot_covers_is_not_short(self):
        self.assertEqual(
            depot_shortages(
                plan({"transport-belt": 2000, "rail": 198}, "depot"),
                CHESTS,
                "player",
                {"nauvis"},
            ),
            {},
        )

    def test_the_shortfall_counts_only_this_force_and_surface(self):
        short = depot_shortages(
            plan({"transport-belt": 2338, "rail": 198, "locomotive": 4}, "depot"),
            CHESTS,
            "player",
            {"nauvis"},
        )
        self.assertEqual(short, {"transport-belt": (2338, 2000), "locomotive": (4, 0)})
        # The largest gap is named first.
        self.assertEqual(next(iter(short)), "transport-belt")

    def test_a_bootstrap_plan_takes_nothing_from_the_depot(self):
        self.assertEqual(
            depot_shortages(
                plan({"transport-belt": 600}, "bootstrap", "bootstrap"),
                {},
                "player",
                {"nauvis"},
            ),
            {},
        )

    def test_a_mixed_plan_still_draws_on_the_depot(self):
        self.assertEqual(
            depot_shortages(
                plan({"transport-belt": 600}, "bootstrap", "depot"),
                {},
                "player",
                {"nauvis"},
            ),
            {"transport-belt": (600, 0)},
        )


class ReadableBlockerTests(unittest.TestCase):
    def test_internal_action_ids_become_what_they_build(self):
        self.assertEqual(
            readable_blocker(
                "worker could not path to rail-build-01847-transport-belt after "
                "exhausting physical approaches: no physical path found"
            ),
            "I could not walk to a planned transport belt because nothing "
            "I can walk on leads there",
        )

    def test_other_blockers_are_kept_as_they_are(self):
        self.assertEqual(
            readable_blocker("stone-furnace at 3.0,4.0 was not removed."),
            "stone-furnace at 3.0,4.0 was not removed",
        )
        self.assertEqual(
            readable_blocker("no path to fc-build-00012-inserter"),
            "no path to a planned inserter",
        )


if __name__ == "__main__":
    unittest.main()
