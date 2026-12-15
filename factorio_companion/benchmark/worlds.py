"""Named world presets a task's setup can reference with {"preset": name}.

Presets keep long fixture recipes out of the suite JSON. Each expands to the
same fixture mutations a task could list by hand.
"""

from __future__ import annotations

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


PRESETS = {
    "rail-north-ore": _rail_north_ore,
    "electric-engine-inputs": _electric_engine_inputs,
    "plastic-inputs": _plastic_inputs,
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
        else:
            steps.append(dict(step))
    return steps
