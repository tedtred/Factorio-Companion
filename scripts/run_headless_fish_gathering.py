# ruff: noqa: E402

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.capabilities.fish import FishGatheringCapabilityPlanner
from factorio_companion.copilot_models import (
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
    MissionStatus,
)
from factorio_companion.domain.execution import ExecutionPhase
from factorio_companion.headless import HeadlessScenario
from factorio_companion.headless.execution import advance_execution
from factorio_companion.mission_strategy import RuleBasedMissionStrategist
from factorio_companion.models import PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.procedural_planner import PrototypeCatalog
from scripts.run_headless_fluid import mutate


def prepare_world(scenario: HeadlessScenario) -> None:
    mutate(
        scenario,
        {
            "action": "prepare_campaign_area",
            "surface": "nauvis",
            "force": "player",
            "left_top": {"x": -32, "y": -32},
            "right_bottom": {"x": 63, "y": 63},
            "game_speed": 64,
            "peaceful": True,
        },
    )
    mutate(
        scenario,
        {
            "action": "set_water",
            "surface": "nauvis",
            "left_top": {"x": 8, "y": -8},
            "right_bottom": {"x": 20, "y": 8},
        },
    )
    mutate(
        scenario,
        {
            "action": "create_fish",
            "surface": "nauvis",
            "positions": [{"x": 14.5, "y": 0.5}],
        },
    )
    mutate(
        scenario,
        {
            "action": "create_powered_depot",
            "surface": "nauvis",
            "force": "player",
            "position": {"x": -16, "y": 0},
            "owner_player": 1,
            "supplies": {
                "iron-chest": 2,
                "steel-chest": 2,
                "wooden-chest": 2,
            },
        },
    )


def stage_fish_plan(bridge, scenario: HeadlessScenario):
    capabilities = bridge.capabilities("player")
    catalog = PrototypeCatalog.from_dict(
        bridge.prototype_catalog("player", page_size=200)
    )
    site = bridge.site_context(
        "nauvis",
        "player",
        {"x": 0, "y": 0},
        64,
    )
    spec = MissionSpec(
        "fc-headless-fish-mission",
        "Gather one fish into a registered input buffer.",
        "Headless fish gathering",
        1,
        "player",
        created_event_id=71001,
    )
    envelope = MissionEnvelope(
        spec.id,
        1,
        "player",
        ("nauvis",),
        (
            {
                "id": "fish-zone",
                "surface": "nauvis",
                "left_top_x": -32,
                "left_top_y": -32,
                "right_bottom_x": 64,
                "right_bottom_y": 64,
            },
        ),
        allowed_actions=("construction", "configuration", "gathering"),
        material_budget={
            "iron-chest": 2,
            "steel-chest": 2,
            "wooden-chest": 2,
        },
        area_budget_tiles=96 * 96,
    )
    stage = MissionStage(
        "stage-010-raw-fish",
        spec.id,
        10,
        "construction",
        "Gather one fish into a registered input buffer.",
        verification={
            "domain": "fish-gathering",
            "target_item": "raw-fish",
            "amount": 1,
        },
    )
    mission = MissionState(
        spec,
        envelope,
        (stage,),
        status=MissionStatus.DRAFTED,
        capability_fingerprint=capabilities.fingerprint,
    )
    staged = bridge.stage_mission(mission)
    if str(staged.get("status", "")) != "awaiting_approval":
        raise RuntimeError(f"fish mission staging failed: {staged}")
    approved = scenario.remote(
        "factorio_companion_test_helper",
        "approve_mission",
        mission.spec.id,
    )
    if not approved.get("ok"):
        raise RuntimeError(f"fish mission approval failed: {approved}")
    snapshot = WorldSnapshot(
        tick=int(bridge.ping()["tick"]),
        players=[
            PlayerSnapshot(
                1,
                "headless-fish-fixture",
                "player",
                "nauvis",
                Position(-16, 0),
            )
        ],
        surfaces=["nauvis"],
        site_context=site,
    )
    sketch = RuleBasedMissionStrategist().plan_sketch(
        mission,
        stage,
        capabilities,
        (),
    )
    planner = FishGatheringCapabilityPlanner(
        mission,
        stage,
        snapshot,
        catalog,
    )
    supported, reasons = planner.supports(sketch, capabilities)
    if not supported:
        raise RuntimeError("fish planner unsupported: " + "; ".join(reasons))
    plan = planner.compile(sketch, capabilities)
    validation = bridge.validate_plan(plan)
    if str(validation.get("status", "")) != "valid":
        raise RuntimeError(f"fish plan validation failed: {validation}")
    plan_staged = bridge.stage_plan(plan)
    if str(plan_staged.get("status", "")) != "approved":
        raise RuntimeError(
            f"fish plan did not inherit the mission grant: {plan_staged}"
        )
    return plan


def drive(bridge, plan_id: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        execution = next(
            (
                value
                for value in bridge.executions()
                if value.plan_id == plan_id
            ),
            None,
        )
        if execution is None:
            raise RuntimeError("fish execution disappeared")
        if execution.phase == ExecutionPhase.COMPLETE:
            return
        if execution.phase in {
            ExecutionPhase.BLOCKED,
            ExecutionPhase.CANCELLED,
        }:
            raise RuntimeError(
                f"fish execution {execution.phase.value}: "
                f"{execution.blocker or execution.progress_note}"
            )
        advance_execution(bridge, execution)
        time.sleep(0.1)
    raise TimeoutError("fish gathering did not complete")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the physical raw-fish gathering acceptance."
    )
    parser.add_argument(
        "--image",
        default="factoriotools/factorio:2.0.77",
    )
    parser.add_argument("--rcon-port", type=int, default=27041)
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--keep-container", action="store_true")
    args = parser.parse_args()
    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        ROOT / "artifacts" / "headless-fish-gathering",
        args.keep_container,
        mod_list_name="mod-list-base.json",
        container_label="fish-gathering",
    )
    bridge = None
    stage = "startup"
    try:
        stage = "prepare"
        scenario.prepare()
        scenario.start(scenario.create_save())
        prepare_world(scenario)
        bridge = scenario.bridge()
        stage = "compile"
        plan = stage_fish_plan(bridge, scenario)
        stage = "execute"
        drive(bridge, plan.plan_id, args.timeout)
        stage = "verify"
        endpoints = bridge.inputs("player", "nauvis", 1)
        endpoint = next(
            (value for value in endpoints if value.item == "raw-fish"),
            None,
        )
        if endpoint is None:
            raise AssertionError("raw-fish input endpoint was not registered")
        site = bridge.site_context(
            "nauvis",
            "player",
            {"x": 0, "y": 0},
            64,
        )
        if any(
            str(value.get("item", "")) == "raw-fish"
            for value in site.get("gatherables", [])
        ):
            raise AssertionError("approved fish still exists after gathering")
        result = {
            "ok": True,
            "plan_id": plan.plan_id,
            "revision_hash": plan.revision_hash,
            "endpoint": endpoint.to_dict(),
        }
        (scenario.artifact_dir / "result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        scenario.assert_clean_logs()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        scenario.capture_failure(
            exc,
            stage=stage,
            command=(
                "python scripts/run_headless_fish_gathering.py "
                f"--timeout {args.timeout:g}"
            ),
        )
        print(f"headless fish gathering failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if bridge is not None:
            bridge.close()
        scenario.close()


if __name__ == "__main__":
    raise SystemExit(main())
