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
from factorio_companion.capabilities.rocket_propellant import (
    RocketPropellantCapabilityPlanner,
)
from factorio_companion.contracts import execution_id_for_plan
from factorio_companion.copilot_models import (
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
)
from factorio_companion.headless import HeadlessScenario, assert_acceptance, drive
from factorio_companion.mission_strategy import RuleBasedMissionStrategist
from factorio_companion.models import PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.procedural_planner import PrototypeCatalog
from scripts.run_headless_fluid import mutate

RESEARCH = (
    "steam-power",
    "automation-2",
    "fluid-handling",
    "oil-gathering",
    "oil-processing",
    "advanced-oil-processing",
    "rocket-fuel",
    "electric-energy-distribution-1",
)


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
            "left_top": {"x": 48, "y": -144},
            "right_bottom": {"x": 80, "y": -112},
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
                {"x": -112.5 + (index % 4) * 10, "y": -72.5 + (index // 4) * 10}
                for index in range(12)
            ],
        },
    )


def make_plan(bridge: FactorioBridge):
    capabilities = bridge.capabilities("player")
    catalog = PrototypeCatalog.from_dict(
        bridge.prototype_catalog("player", page_size=200)
    )
    snapshot = WorldSnapshot(
        bridge.ping()["tick"],
        [
            PlayerSnapshot(
                1,
                "headless-rocket-fuel-fixture",
                "player",
                "nauvis",
                Position(0, 0),
            )
        ],
        input_endpoints=[],
        site_context=bridge.site_context(
            "nauvis",
            "player",
            {"x": 0, "y": 0},
            220,
        ),
    )
    spec = MissionSpec(
        "headless-rocket-fuel",
        "Produce rocket fuel from live advanced oil.",
        "Rocket propellant",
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
                "id": "rocket-fuel-zone",
                "surface": "nauvis",
                "left_top_x": -156,
                "left_top_y": -156,
                "right_bottom_x": 320,
                "right_bottom_y": 220,
            },
        ),
        material_budget={
            "pumpjack": 20,
            "oil-refinery": 20,
            "chemical-plant": 30,
            "offshore-pump": 5,
            "pipe": 4_000,
            "pipe-to-ground": 800,
            "assembling-machine-2": 100,
            "transport-belt": 3_000,
            "inserter": 500,
            "fast-inserter": 500,
            "steel-chest": 300,
            "medium-electric-pole": 800,
        },
        power_budget_kw=50_000,
        area_budget_tiles=180_000,
    )
    stage = MissionStage(
        "rocket-fuel",
        spec.id,
        1,
        "construction",
        "Produce ten rocket fuel per minute.",
        verification={
            "domain": "rocket-propellant",
            "output_rates": {"rocket-fuel": 10},
        },
    )
    mission = MissionState(spec, envelope, (stage,))
    sketch = RuleBasedMissionStrategist().plan_sketch(
        mission,
        stage,
        capabilities,
        (),
    )
    planner = RocketPropellantCapabilityPlanner(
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
        description="Run the pinned rocket-propellant acceptance scenario."
    )
    parser.add_argument(
        "--image",
        default="factoriotools/factorio:2.0.77",
    )
    parser.add_argument("--rcon-port", type=int, default=27025)
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("--keep-container", action="store_true")
    parser.add_argument("--skip-restarts", action="store_true")
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()

    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        ROOT / "artifacts" / "headless-rocket-fuel",
        args.keep_container,
    )
    stage = "startup"
    try:
        stage = "prepare"
        scenario.prepare()
        scenario.start(scenario.create_save())
        prepare_world(scenario)
        bridge = scenario.bridge()
        stage = "compile"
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
        if args.validate_only:
            scenario.assert_clean_logs()
            return 0
        stage = "stage"
        bridge.stage_mission(mission)
        approval = scenario.remote(
            "factorio_companion_test_helper",
            "approve_mission",
            mission.spec.id,
        )
        if not approval.get("ok"):
            raise AssertionError(f"synthetic mission approval failed: {approval}")
        bridge.stage_plan(plan)
        task_id = execution_id_for_plan(plan.to_dict())
        stage = "execute"
        bridge, restarts = drive(
            scenario,
            task_id,
            args.timeout,
            exercise_restarts=not args.skip_restarts,
        )
        stage = "verify"
        result = assert_acceptance(
            scenario,
            bridge,
            plan,
            task_id,
            restarts,
            require_restarts=not args.skip_restarts,
        )
        result["scenario"] = "rocket-propellant"
        scenario.assert_clean_logs()
        (scenario.artifact_dir / "result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (AssertionError, BridgeError, RuntimeError, TimeoutError) as exc:
        scenario.capture_failure(
            exc,
            stage=stage,
            command=(
                "python scripts/run_headless_rocket_fuel.py "
                f"--timeout {args.timeout:g}"
                + (" --skip-restarts" if args.skip_restarts else "")
                + (" --validate-only" if args.validate_only else "")
            ),
        )
        print(f"headless rocket-fuel scenario failed: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            scenario.close()
        except Exception as exc:
            print(f"could not collect headless logs: {exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
