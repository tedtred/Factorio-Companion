from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.capabilities.rocket_launch import RocketLaunchCapabilityPlanner
from factorio_companion.contracts import execution_id_for_plan
from factorio_companion.copilot_models import MissionStage, MissionStatus
from factorio_companion.headless import HeadlessScenario
from factorio_companion.mission_strategy import RuleBasedMissionStrategist
from factorio_companion.models import PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.procedural_planner import PrototypeCatalog
from scripts.run_headless_rocket_construction import (
    assert_acceptance as assert_construction,
)
from scripts.run_headless_rocket_construction import (
    drive as drive_construction,
)
from scripts.run_headless_rocket_construction import (
    make_plan as make_construction_plan,
)
from scripts.run_headless_rocket_construction import prepare_world
from scripts.run_headless_rocket_launch import (
    assert_acceptance as assert_launch,
)
from scripts.run_headless_rocket_launch import drive as drive_launch


def canonical_mission(bridge, mission_id):
    return next(
        mission
        for mission in bridge.missions()
        if mission.spec.id == mission_id
    )


def drain_mission_transitions(
    bridge,
    mission_id: str,
    *,
    stop_stage_id: str = "",
):
    mission = canonical_mission(bridge, mission_id)
    for _ in range(4):
        if (
            stop_stage_id
            and mission.current_stage_id == stop_stage_id
            and mission.status == MissionStatus.PAUSED_STRATEGY
        ):
            return mission
        if mission.status == MissionStatus.COMPLETE:
            return mission
        bridge.mission_step(mission_id)
        mission = canonical_mission(bridge, mission_id)
    return mission


def make_launch_plan(bridge, mission, stage):
    capabilities = bridge.capabilities(mission.spec.force)
    zone = mission.envelope.expansion_zones[0]
    bounds = dict(zone.get("area") or zone)
    center = {
        "x": (
            float(bounds["left_top_x"])
            + float(bounds["right_bottom_x"])
        )
        / 2,
        "y": (
            float(bounds["left_top_y"])
            + float(bounds["right_bottom_y"])
        )
        / 2,
    }
    snapshot = WorldSnapshot(
        bridge.ping()["tick"],
        [
            PlayerSnapshot(
                mission.spec.owner_player,
                "headless-rocket-endgame-fixture",
                mission.spec.force,
                "nauvis",
                Position(0, 0),
            )
        ],
        site_context=bridge.site_context(
            "nauvis",
            mission.spec.force,
            center,
            220,
        ),
    )
    sketch = RuleBasedMissionStrategist().plan_sketch(
        mission,
        stage,
        capabilities,
        (),
    )
    planner = RocketLaunchCapabilityPlanner(
        mission,
        stage,
        snapshot,
        PrototypeCatalog.from_dict(
            bridge.prototype_catalog(
                mission.spec.force,
                page_size=200,
            )
        ),
    )
    supported, reasons = planner.supports(sketch, capabilities)
    if not supported:
        raise RuntimeError("; ".join(reasons))
    return planner.compile(sketch, capabilities)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Build, charge, and launch one rocket under one mission grant."
        )
    )
    parser.add_argument(
        "--image",
        default="factoriotools/factorio:2.0.77",
    )
    parser.add_argument("--rcon-port", type=int, default=27028)
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--keep-container", action="store_true")
    args = parser.parse_args()

    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        ROOT / "artifacts" / "headless-rocket-endgame",
        args.keep_container,
    )
    stage = "startup"
    try:
        stage = "prepare"
        scenario.prepare()
        scenario.start(scenario.create_save())
        prepare_world(scenario)
        bridge = scenario.bridge()
        stage = "compile-construction"
        construction_plan, mission = make_construction_plan(bridge)
        construction_stage = mission.stages[0]
        launch_stage = MissionStage(
            "rocket-launch",
            mission.spec.id,
            2,
            "construction",
            "Launch the assembled rocket.",
            dependencies=(construction_stage.id,),
            verification={"domain": "rocket-launch"},
        )
        mission = replace(
            mission,
            stages=(construction_stage, launch_stage),
        )
        (scenario.artifact_dir / "construction-plan.json").write_text(
            json.dumps(
                construction_plan.to_dict(),
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        validation = bridge.validate_plan(construction_plan)
        if validation.get("status") != "valid":
            raise AssertionError(
                f"Factorio rejected silo construction: {validation}"
            )
        bridge.stage_mission(mission)
        approval = scenario.remote(
            "factorio_companion_test_helper",
            "approve_mission",
            mission.spec.id,
        )
        if not approval.get("ok"):
            raise AssertionError(
                f"synthetic mission approval failed: {approval}"
            )
        staged = bridge.stage_plan(construction_plan)
        if staged.get("status") != "approved":
            raise AssertionError(
                f"construction subplan was not auto-granted: {staged}"
            )
        construction_task_id = execution_id_for_plan(
            construction_plan.to_dict()
        )
        stage = "execute-construction"
        bridge, construction_restarts = drive_construction(
            scenario,
            construction_task_id,
            args.timeout,
            exercise_restarts=True,
        )
        construction_result = assert_construction(
            scenario,
            bridge,
            construction_plan,
            construction_task_id,
            construction_restarts,
            require_restarts=True,
        )

        mission = drain_mission_transitions(
            bridge,
            mission.spec.id,
            stop_stage_id=launch_stage.id,
        )
        if (
            mission.current_stage_id != launch_stage.id
            or mission.stages[0].status.value != "complete"
        ):
            raise AssertionError(
                "mission did not advance from silo construction to launch: "
                f"{mission.to_dict()}"
            )
        stage = "compile-launch"
        launch_stage = next(
            stage
            for stage in mission.stages
            if stage.id == launch_stage.id
        )
        launch_plan = make_launch_plan(
            bridge,
            mission,
            launch_stage,
        )
        (scenario.artifact_dir / "launch-plan.json").write_text(
            json.dumps(
                launch_plan.to_dict(),
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        validation = bridge.validate_plan(launch_plan)
        if validation.get("status") != "valid":
            raise AssertionError(
                f"Factorio rejected mission launch: {validation}"
            )
        staged = bridge.stage_plan(launch_plan)
        if staged.get("status") != "approved":
            raise AssertionError(
                f"launch subplan was not auto-granted: {staged}"
            )
        launch_task_id = execution_id_for_plan(launch_plan.to_dict())
        stage = "execute-launch"
        bridge, launch_restarts = drive_launch(
            scenario,
            launch_task_id,
            180,
        )
        launch_result = assert_launch(
            scenario,
            bridge,
            launch_plan,
            launch_task_id,
            launch_restarts,
        )
        stage = "complete-mission"
        mission = drain_mission_transitions(
            bridge,
            mission.spec.id,
        )
        if mission.status != MissionStatus.COMPLETE:
            raise AssertionError(
                f"mission did not complete after launch: {mission.to_dict()}"
            )
        if mission.grant is None or (
            mission.grant.envelope_hash
            != mission.envelope.envelope_hash
        ):
            raise AssertionError("mission grant changed during the endgame")

        result = {
            "scenario": "rocket-endgame",
            "mission_id": mission.spec.id,
            "mission_status": mission.status.value,
            "envelope_hash": mission.envelope.envelope_hash,
            "construction": construction_result,
            "launch": launch_result,
            "single_mission_grant": True,
        }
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
                "python scripts/run_headless_rocket_endgame.py "
                f"--timeout {args.timeout:g}"
            ),
        )
        print(
            f"headless rocket endgame scenario failed: {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        try:
            scenario.close()
        except Exception as exc:
            print(
                f"could not collect headless logs: {exc}",
                file=sys.stderr,
            )


if __name__ == "__main__":
    raise SystemExit(main())
