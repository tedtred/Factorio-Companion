from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.bridge import FactorioBridge
from factorio_companion.capabilities.water_assembly import (
    WaterFedAssemblyCapabilityPlanner,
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
    "concrete",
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
            "left_top": {"x": 32, "y": 72},
            "right_bottom": {"x": 64, "y": 104},
        },
    )
    for index, (item, x, y, rate) in enumerate(
        (
            ("iron-ore", -48.5, 80.5, 60),
            ("stone-brick", -48.5, 112.5, 120),
        ),
        start=1,
    ):
        mutate(
            scenario,
            {
                "action": "create_input",
                "surface": "nauvis",
                "force": "player",
                "position": {"x": x, "y": y},
                "item": item,
                "rate_per_minute": rate,
                "count": 10_000,
                "endpoint_id": f"concrete-{index:02d}-{item}",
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
                "headless-concrete-fixture",
                "player",
                "nauvis",
                Position(0, 0),
            )
        ],
        input_endpoints=[
            endpoint.to_dict()
            for endpoint in bridge.inputs("player", "nauvis", 1)
        ],
        site_context=bridge.site_context(
            "nauvis",
            "player",
            {"x": 0, "y": 0},
            220,
        ),
    )
    spec = MissionSpec(
        "headless-concrete",
        "Produce concrete from registered ore, brick, and live water.",
        "Water-fed concrete",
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
                "id": "concrete-zone",
                "surface": "nauvis",
                "left_top_x": -156,
                "left_top_y": -156,
                "right_bottom_x": 300,
                "right_bottom_y": 220,
            },
        ),
        material_budget={
            "assembling-machine-2": 50,
            "offshore-pump": 5,
            "pipe": 2_000,
            "pipe-to-ground": 500,
            "transport-belt": 2_000,
            "inserter": 300,
            "fast-inserter": 300,
            "long-handed-inserter": 300,
            "steel-chest": 100,
            "medium-electric-pole": 500,
        },
        power_budget_kw=20_000,
        area_budget_tiles=160_000,
    )
    stage = MissionStage(
        "concrete",
        spec.id,
        1,
        "construction",
        "Produce 60 concrete per minute.",
        verification={
            "domain": "water-fed-assembly",
            "output_rates": {"concrete": 60},
        },
    )
    mission = MissionState(spec, envelope, (stage,))
    sketch = RuleBasedMissionStrategist().plan_sketch(
        mission,
        stage,
        capabilities,
        (),
    )
    planner = WaterFedAssemblyCapabilityPlanner(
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
        description="Run the pinned water-fed concrete acceptance scenario."
    )
    parser.add_argument(
        "--image",
        default="factoriotools/factorio:2.1.25",
    )
    parser.add_argument("--rcon-port", type=int, default=27022)
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--keep-container", action="store_true")
    parser.add_argument("--skip-restarts", action="store_true")
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()

    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        ROOT / "artifacts" / "headless-concrete",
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
        print(
            f"validated {len(plan.actions)} concrete actions "
            f"in {len(plan.work_packages)} packages",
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
        result["scenario"] = "water-fed-concrete"
        scenario.assert_clean_logs()
        (scenario.artifact_dir / "result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        scenario.capture_failure(
            exc,
            stage=stage,
            command=(
                "python scripts/run_headless_concrete.py "
                f"--timeout {args.timeout:g}"
                + (" --skip-restarts" if args.skip_restarts else "")
                + (" --validate-only" if args.validate_only else "")
            ),
        )
        print(f"headless concrete scenario failed: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            scenario.close()
        except Exception as exc:
            print(f"could not collect headless logs: {exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
