from __future__ import annotations

from pathlib import Path

from .harness import ROOT

FRESH_TEST_MARKER_MOD = (
    ROOT / "mods" / "factorio-companion-fresh-test-marker_2.0.0"
)

INITIAL_DEPOT: dict[str, int] = {
    "assembling-machine-2": 20,
    "transport-belt": 2000,
    "underground-belt": 1000,
    "inserter": 300,
    "fast-inserter": 300,
    "long-handed-inserter": 100,
    "steel-chest": 60,
    "medium-electric-pole": 5000,
    "pumpjack": 20,
    "oil-refinery": 10,
    "chemical-plant": 10,
    "offshore-pump": 5,
    "pipe": 2000,
    "pipe-to-ground": 500,
}


def fixture_path(name: str) -> Path:
    return ROOT / "tests" / "fixtures" / name
