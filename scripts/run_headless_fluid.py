from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.bridge import BridgeError, FactorioBridge
from factorio_companion.capabilities.fluid_chemistry import (
    FluidChemistryCapabilityPlanner,
)
from factorio_companion.contracts import execution_id_for_plan
from factorio_companion.copilot_models import (
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
)
from factorio_companion.headless import (
    HeadlessScenario,
    assert_acceptance,
    drive,
)
from factorio_companion.mission_strategy import RuleBasedMissionStrategist
from factorio_companion.models import PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.procedural_planner import PrototypeCatalog

RESEARCH = (
    "steam-power",
    "fluid-handling",
    "oil-gathering",
    "oil-processing",
    "plastics",
    "sulfur-processing",
    "electric-energy-distribution-1",
)


def mutate(
    scenario: HeadlessScenario,
    payload: dict[str, object],
) -> dict[str, object]:
    result = scenario.remote(
        "factorio_companion_test_helper",
        "mutate",
        payload,
    )
    if not result.get("ok"):
        raise RuntimeError(str(result.get("error", "fixture mutation failed")))
    return result


def prepare_world(scenario: HeadlessScenario) -> None:
    mutate(
        scenario,
        {
            "action": "research_technologies",
            "force": "player",
            "technologies": list(RESEARCH),
        },
    )
    mutate(
        scenario,
        {
            "action": "set_water",
            "surface": "nauvis",
            "left_top": {"x": -148, "y": -148},
            "right_bottom": {"x": -116, "y": -116},
        },
    )
    mutate(
        scenario,
        {
            "action": "create_resources",
            "surface": "nauvis",
            "name": "crude-oil",
            "amount": 1_000_000,
            "positions": [
                {
                    "x": -104.5 + (index % 5) * 8,
                    "y": -80.5 + (index // 5) * 8,
                }
                for index in range(10)
            ],
        },
    )
    mutate(
        scenario,
        {
            "action": "create_input",
            "surface": "nauvis",
            "force": "player",
            "position": {"x": -104.5, "y": 104.5},
            "item": "coal",
            "rate_per_minute": 120,
            "count": 10_000,
            "endpoint_id": "fluid-coal",
        },
    )


def make_plan(bridge: FactorioBridge):
    capabilities = bridge.capabilities("player")
    catalog = PrototypeCatalog.from_dict(
        bridge.prototype_catalog("player", page_size=200)
    )
    site = bridge.site_context(
        "nauvis",
        "player",
        {"x": -64, "y": -16},
        160,
    )
    snapshot = WorldSnapshot(
        bridge.ping()["tick"],
        [
            PlayerSnapshot(
                1,
                "headless-fluid-fixture",
                "player",
                "nauvis",
                Position(0, 0),
            )
        ],
        input_endpoints=[
            endpoint.to_dict()
            for endpoint in bridge.inputs("player", "nauvis", 1)
        ],
        site_context=site,
    )
    spec = MissionSpec(
        "headless-fluid-chemistry",
        "Produce plastic and sulfur from crude oil, water, and coal.",
        "Fluid chemistry",
        1,
        "player",
    )
    envelope = MissionEnvelope(
        spec.id,
        1,
        "player",
        ("nauvis",),
        (
            {
                "id": "fluid-zone",
                "surface": "nauvis",
                "left_top_x": -156,
                "left_top_y": -156,
                "right_bottom_x": 156,
                "right_bottom_y": 156,
            },
        ),
        material_budget={
            "pumpjack": 20,
            "oil-refinery": 20,
            "chemical-plant": 20,
            "offshore-pump": 5,
            "pipe": 3_000,
            "pipe-to-ground": 500,
            "transport-belt": 2_000,
            "inserter": 300,
            "fast-inserter": 300,
            "steel-chest": 100,
            "medium-electric-pole": 500,
        },
        power_budget_kw=20_000,
        area_budget_tiles=100_000,
    )
    stage = MissionStage(
        "fluid-chemistry",
        spec.id,
        1,
        "construction",
        "Produce plastic and sulfur.",
        verification={
            "domain": "fluids-chemistry",
            "output_rates": {
                "plastic-bar": 180,
                "sulfur": 30,
            },
        },
    )
    mission = MissionState(spec, envelope, (stage,))
    sketch = RuleBasedMissionStrategist().plan_sketch(
        mission,
        stage,
        capabilities,
        (),
    )
    planner = FluidChemistryCapabilityPlanner(
        mission,
        stage,
        snapshot,
        catalog,
    )
    supported, reasons = planner.supports(sketch, capabilities)
    if not supported:
        raise RuntimeError("; ".join(reasons))
    return planner.compile(sketch, capabilities), mission


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the pinned Nauvis fluid-chemistry acceptance scenario."
    )
    parser.add_argument(
        "--image",
        default="factoriotools/factorio:2.1.25",
    )
    parser.add_argument("--rcon-port", type=int, default=27018)
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("--keep-container", action="store_true")
    parser.add_argument("--skip-restarts", action="store_true")
    args = parser.parse_args()

    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        ROOT / "artifacts" / "headless-fluid-chemistry",
        args.keep_container,
    )
    try:
        scenario.prepare()
        scenario.start(scenario.create_save())
        prepare_world(scenario)
        bridge = scenario.bridge()
        plan, mission = make_plan(bridge)
        (scenario.artifact_dir / "plan.json").write_text(
            json.dumps(plan.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        validation = bridge.validate_plan(plan)
        if validation.get("status") != "valid":
            raise AssertionError(
                f"Factorio rejected generated placements: {validation}"
            )
        counts = Counter(
            str(action.payload.get("entity", action.type))
            for action in plan.actions
        )
        print(
            f"validated {len(plan.actions)} actions in two packages: "
            f"{dict(sorted(counts.items()))}",
            flush=True,
        )
        bridge.stage_mission(mission)
        mission_approval = scenario.remote(
            "factorio_companion_test_helper",
            "approve_mission",
            mission.spec.id,
        )
        if not mission_approval.get("ok"):
            raise AssertionError(
                f"synthetic mission approval failed: {mission_approval}"
            )
        bridge.stage_plan(plan)
        task_id = execution_id_for_plan(plan.to_dict())
        bridge, restarts = drive(
            scenario,
            task_id,
            args.timeout,
            exercise_restarts=not args.skip_restarts,
        )
        result = assert_acceptance(
            scenario,
            bridge,
            plan,
            task_id,
            restarts,
            require_restarts=not args.skip_restarts,
        )
        result["scenario"] = "fluid-chemistry"
        scenario.assert_clean_logs()
        (scenario.artifact_dir / "result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (AssertionError, BridgeError, RuntimeError, TimeoutError) as exc:
        print(f"headless fluid scenario failed: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            scenario.close()
        except Exception as exc:
            print(f"could not collect headless logs: {exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
