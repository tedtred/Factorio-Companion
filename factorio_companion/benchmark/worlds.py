"""Named world presets a task's setup can reference with {"preset": name}.

Presets keep long fixture recipes out of the suite JSON. Each expands to the
same fixture mutations a task could list by hand.
"""

from __future__ import annotations

import random
from typing import Any

from factorio_companion.headless import INITIAL_DEPOT

from .model import SuiteError

DEPOT = {"x": -7.5, "y": -17.5}


def _research(*technologies: str) -> dict[str, Any]:
    return {
        "action": "research_technologies",
        "force": "player",
        "technologies": list(technologies),
    }


def _supply(items: dict[str, int]) -> dict[str, Any]:
    return {
        "action": "add_supply_items",
        "surface": "nauvis",
        "force": "player",
        "position": dict(DEPOT),
        "items": dict(items),
    }


def _rail_north_ore() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = [
        {
            "action": "prepare_campaign_area",
            "surface": "nauvis",
            "force": "player",
            "left_top": {"x": -150, "y": -155},
            "right_bottom": {"x": 150, "y": 100},
            "game_speed": 64,
            "peaceful": True,
        },
        _research("electric-mining-drill", "railway", "automated-rail-transportation"),
        {
            "action": "create_powered_depot",
            "surface": "nauvis",
            "force": "player",
            "position": {"x": -8, "y": -18},
            "owner_player": 1,
            "supplies": {
                **INITIAL_DEPOT,
                "assembling-machine-1": 20,
                "rail": 400,
                "coal": 200,
                "steel-chest": 200,
                "electric-mining-drill": 80,
                "locomotive": 4,
                "cargo-wagon": 8,
                "train-stop": 4,
            },
        },
    ]
    for item, left in (("iron-ore", -74.5), ("copper-ore", 14.5)):
        positions = [
            {"x": left + column * 4, "y": -146.5 + row * 4}
            for row in range(8)
            for column in range(16)
        ]
        for offset in range(0, len(positions), 64):
            steps.append(
                {
                    "action": "create_resources",
                    "surface": "nauvis",
                    "name": item,
                    "amount": 1_000_000,
                    "positions": positions[offset : offset + 64],
                }
            )
    return steps


def _electric_engine_inputs() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = [
        _research(
            "steam-power",
            "engine",
            "fluid-handling",
            "oil-gathering",
            "oil-processing",
            "lubricant",
            "electric-engine",
        )
    ]
    for item, y in (("iron-plate", -24.5), ("copper-plate", 0.5), ("steel-plate", 24.5)):
        steps.append(
            {
                "action": "create_input",
                "surface": "nauvis",
                "force": "player",
                "position": {"x": -80.5, "y": y},
                "item": item,
                "rate_per_minute": 120,
                "count": 5000,
                "endpoint_id": f"bench-{item}",
            }
        )
    steps.append(
        {
            "action": "create_fluid_input",
            "surface": "nauvis",
            "force": "player",
            "position": {"x": -80.5, "y": 48.5},
            "fluid": "lubricant",
            "rate_per_minute": 600,
            "amount": 25000,
            "endpoint_id": "bench-lubricant",
        }
    )
    return steps


def _plastic_inputs() -> list[dict[str, Any]]:
    return [
        _research(
            "steam-power",
            "fluid-handling",
            "oil-gathering",
            "oil-processing",
            "plastics",
        ),
        {
            "action": "create_input",
            "surface": "nauvis",
            "force": "player",
            "position": {"x": -80.5, "y": 0.5},
            "item": "coal",
            "rate_per_minute": 120,
            "count": 5000,
            "endpoint_id": "bench-coal",
        },
        {
            "action": "create_fluid_input",
            "surface": "nauvis",
            "force": "player",
            "position": {"x": -80.5, "y": 24.5},
            "fluid": "petroleum-gas",
            "rate_per_minute": 1800,
            "amount": 25000,
            "endpoint_id": "bench-petroleum-gas",
        },
    ]


def _crude_patch() -> dict[str, Any]:
    """Six rich crude-oil wells south-west of the depot."""

    return {
        "action": "create_resources",
        "surface": "nauvis",
        "name": "crude-oil",
        "amount": 1_000_000,
        "positions": [
            {"x": -104.5 + column * 8, "y": 56.5 + row * 8}
            for row in range(2)
            for column in range(3)
        ],
    }


def _plastic_from_crude() -> list[dict[str, Any]]:
    """Coal on a belt and a crude patch, with no petroleum gas anywhere."""

    return [
        _research(
            "steam-power",
            "fluid-handling",
            "oil-gathering",
            "oil-processing",
            "plastics",
        ),
        {
            "action": "create_input",
            "surface": "nauvis",
            "force": "player",
            "position": {"x": -80.5, "y": 0.5},
            "item": "coal",
            "rate_per_minute": 120,
            "count": 5000,
            "endpoint_id": "bench-coal",
        },
        _crude_patch(),
    ]


def _oil_trigger() -> list[dict[str, Any]]:
    """Oil processing is one pumpjack away: its science is done, its trigger is not."""

    return [_research("fluid-handling", "oil-gathering"), _crude_patch()]


def _oil_trigger_labs() -> list[dict[str, Any]]:
    """The oil trigger world, plus stocked labs around the depot's power pole."""

    packs = {"automation-science-pack": 20, "logistic-science-pack": 20}
    return [
        *_oil_trigger(),
        {
            "action": "create_entities",
            "surface": "nauvis",
            "force": "player",
            "entities": [
                {
                    "name": "lab",
                    "position": {"x": -5.5 + column * 3, "y": -5.5 + row * 3},
                    "items": packs,
                }
                for column, row in (
                    (0, -1),
                    (0, 1),
                    (1, -1),
                    (1, 0),
                    (1, 1),
                    (-1, -1),
                    (-1, 1),
                )
            ],
        },
    ]


# The cleared fixture site, and the parts of it that must stay reachable: the
# depot chests with their power source, and the registered input chests.
TERRAIN_AREA = (-140.0, -140.0, 300.0, 140.0)
TERRAIN_KEEP_CLEAR = (
    (-16.0, -26.0, 20.0, 2.0),
    (-56.0, -32.0, -40.0, 56.0),
)
TREES = ("tree-01", "tree-02", "tree-03", "tree-04", "tree-05")
ROCKS = ("big-rock", "huge-rock")
NATURE_BATCH = 64


def _inside(x: float, y: float, box: tuple[float, float, float, float]) -> bool:
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _terrain(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Scatter groves, rocks and ponds over the site from a seed.

    The cleared concrete site is the easiest map a player will ever hand the
    companion. This puts back what a generated map has in the way. The layout
    depends only on the seed, so a variant is repeatable.
    """

    rng = random.Random(int(spec.get("seed", 1)))
    area = tuple(float(value) for value in spec.get("area", TERRAIN_AREA))
    if len(area) != 4 or area[0] >= area[2] or area[1] >= area[3]:
        raise SuiteError("terrain area must be [left, top, right, bottom]")
    keep_clear = [
        *TERRAIN_KEEP_CLEAR,
        *(tuple(float(value) for value in box) for box in spec.get("keep_clear", [])),
    ]
    if any(len(box) != 4 for box in keep_clear):
        raise SuiteError("terrain keep_clear boxes are [left, top, right, bottom]")

    def free(x: float, y: float, margin: float = 0.0) -> bool:
        return _inside(x, y, area) and not any(
            _inside(x, y, (b[0] - margin, b[1] - margin, b[2] + margin, b[3] + margin))
            for b in keep_clear
        )

    def spot(margin: float = 0.0) -> tuple[float, float]:
        for _ in range(200):
            x = rng.uniform(area[0], area[2])
            y = rng.uniform(area[1], area[3])
            if free(x, y, margin):
                return x, y
        raise SuiteError("terrain keep_clear boxes leave no room on the site")

    steps: list[dict[str, Any]] = []
    for _ in range(int(spec.get("ponds", 2))):
        half_width = rng.randint(3, 5)
        half_height = rng.randint(3, 5)
        x, y = spot(margin=8.0)
        steps.append(
            {
                "action": "set_water",
                "surface": "nauvis",
                "left_top": {"x": round(x) - half_width, "y": round(y) - half_height},
                "right_bottom": {
                    "x": round(x) + half_width,
                    "y": round(y) + half_height,
                },
            }
        )

    scattered: dict[str, list[dict[str, float]]] = {}
    for _ in range(int(spec.get("groves", 14))):
        name = rng.choice(TREES)
        x, y = spot()
        for _ in range(int(spec.get("trees_per_grove", 24))):
            tree_x = round(rng.gauss(x, 4.0)) + 0.5
            tree_y = round(rng.gauss(y, 4.0)) + 0.5
            if free(tree_x, tree_y):
                scattered.setdefault(name, []).append({"x": tree_x, "y": tree_y})
    for _ in range(int(spec.get("rocks", 16))):
        x, y = spot()
        scattered.setdefault(rng.choice(ROCKS), []).append(
            {"x": round(x) + 0.5, "y": round(y) + 0.5}
        )
    for name in sorted(scattered):
        positions = scattered[name]
        for offset in range(0, len(positions), NATURE_BATCH):
            steps.append(
                {
                    "action": "create_nature",
                    "surface": "nauvis",
                    "name": name,
                    "positions": positions[offset : offset + NATURE_BATCH],
                }
            )
    return steps


PRESETS = {
    "rail-north-ore": _rail_north_ore,
    "electric-engine-inputs": _electric_engine_inputs,
    "plastic-inputs": _plastic_inputs,
    "plastic-from-crude": _plastic_from_crude,
    "oil-trigger": _oil_trigger,
    "oil-trigger-labs": _oil_trigger_labs,
}


def expand_setup(setup: tuple[dict[str, Any], ...]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for step in setup:
        if "preset" in step:
            name = str(step["preset"])
            if name not in PRESETS:
                raise SuiteError(f"unknown world preset {name!r}")
            steps.extend(PRESETS[name]())
        elif "research" in step:
            steps.append(_research(*step["research"]))
        elif "supply" in step:
            steps.append(_supply(step["supply"]))
        elif "terrain" in step:
            steps.extend(_terrain(dict(step["terrain"])))
        else:
            steps.append(dict(step))
    return steps
