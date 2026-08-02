from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.bridge import BridgeError, FactorioBridge
from factorio_companion.capabilities.rocket_construction import (
    RocketConstructionCapabilityPlanner,
)
from factorio_companion.contracts import execution_id_for_plan
from factorio_companion.copilot_models import (
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
)
from factorio_companion.domain.execution import ExecutionPhase
from factorio_companion.headless import (
    INITIAL_DEPOT,
    HeadlessScenario,
    depot_inventory,
)
from factorio_companion.headless.execution import advance_execution, load_execution
from factorio_companion.mission_strategy import RuleBasedMissionStrategist
from factorio_companion.models import PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.procedural_planner import PrototypeCatalog
from scripts.run_headless_fluid import mutate

INPUT_SPECS = (
    ("processing-unit", 20.0, 160, -120),
    ("low-density-structure", 15.0, 150, -80),
    ("rocket-fuel", 10.0, 140, -40),
    ("rocket-silo", 0.1, 1, 104),
)


def prepare_world(scenario: HeadlessScenario) -> None:
    result = mutate(
        scenario,
        {
            "action": "research_technologies",
            "force": "player",
            "technologies": ["rocket-silo"],
        },
    )
    if not result.get("ok"):
        raise AssertionError(f"could not unlock rocket-silo technology: {result}")
    for item, rate, count, y in INPUT_SPECS:
        result = mutate(
            scenario,
            {
                "action": "create_input",
                "surface": "nauvis",
                "force": "player",
                "owner_player": 1,
                "endpoint_id": f"rocket-construction-{item}",
                "position": {"x": -144.5, "y": y + 0.5},
                "item": item,
                "rate_per_minute": rate,
                "count": count,
                "register_supply": item == "rocket-silo",
            },
        )
        if not result.get("ok"):
            raise AssertionError(
                f"could not create {item} construction input: {result}"
            )


def make_plan(bridge: FactorioBridge):
    capabilities = bridge.capabilities("player")
    inputs = [
        endpoint.to_dict()
        for endpoint in bridge.inputs("player", "nauvis", 1)
    ]
    snapshot = WorldSnapshot(
        bridge.ping()["tick"],
        [
            PlayerSnapshot(
                1,
                "headless-rocket-construction-fixture",
                "player",
                "nauvis",
                Position(0, 0),
            )
        ],
        input_endpoints=inputs,
        site_context=bridge.site_context(
            "nauvis",
            "player",
            {"x": 0, "y": 0},
            220,
        ),
    )
    spec = MissionSpec(
        "headless-rocket-construction",
        "Build and charge one rocket silo from registered mission outputs.",
        "Rocket construction",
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
                "id": "rocket-construction-zone",
                "surface": "nauvis",
                "left_top_x": -156,
                "left_top_y": -156,
                "right_bottom_x": 300,
                "right_bottom_y": 156,
            },
        ),
        material_budget={
            "rocket-silo": 1,
            "transport-belt": 2000,
            "fast-inserter": 300,
            "medium-electric-pole": 300,
        },
        power_budget_kw=10_000,
        area_budget_tiles=145_000,
    )
    stage = MissionStage(
        "rocket-construction",
        spec.id,
        1,
        "construction",
        "Build and charge one rocket silo.",
        verification={
            "domain": "rocket-construction",
            "rocket_part_rate_per_minute": 10,
        },
    )
    mission = MissionState(spec, envelope, (stage,))
    sketch = RuleBasedMissionStrategist().plan_sketch(
        mission,
        stage,
        capabilities,
        (),
    )
    planner = RocketConstructionCapabilityPlanner(
        mission,
        stage,
        snapshot,
        PrototypeCatalog.from_dict(
            bridge.prototype_catalog("player", page_size=200)
        ),
    )
    supported, reasons = planner.supports(sketch, capabilities)
    if not supported:
        raise RuntimeError("; ".join(reasons))
    return planner.compile(sketch, capabilities), mission


def drive(
    scenario: HeadlessScenario,
    task_id: str,
    timeout: float,
    *,
    exercise_restarts: bool,
) -> tuple[FactorioBridge, dict[str, bool]]:
    bridge = scenario.bridge()
    deadline = time.monotonic() + timeout
    restarted_service = False
    reloaded_save = False
    last_progress_at = 0.0
    while time.monotonic() < deadline:
        task = load_execution(bridge, task_id)
        if task.phase == ExecutionPhase.COMPLETE:
            return bridge, {
                "service_restart": restarted_service,
                "save_reload": reloaded_save,
            }
        if task.phase == ExecutionPhase.BLOCKED:
            raise RuntimeError(
                f"task blocked: {task.blocker or task.progress_note}"
            )
        completed_actions = sum(
            len(package.completed_action_ids)
            for package in task.packages
        )
        if (
            exercise_restarts
            and not restarted_service
            and completed_actions >= 20
        ):
            bridge = scenario.bridge()
            restarted_service = True
            continue

        report = None
        if task.phase == ExecutionPhase.VERIFY:
            report = scenario.remote(
                "factorio_companion_test_helper",
                "report",
                task_id,
            )
            silos = report.get("rocket_silos", [])
            completed_parts = int(
                silos[0].get("rocket_parts", 0)
                if silos
                else 0
            )
            if (
                exercise_restarts
                and not reloaded_save
                and 5 <= completed_parts
                < int(
                    report["execution"]
                    .get("verification", {})
                    .get("contracts", {})
                    .get("required_parts", 100)
                )
            ):
                scenario.save_and_reload(
                    "fc-rocket-construction-mid-charge"
                )
                bridge = scenario.bridge()
                reloaded_save = True
                continue

        now = time.monotonic()
        if now - last_progress_at >= 5:
            package_progress = ", ".join(
                f"{package.id}:{package.status.value}"
                f"/{package.current_batch}:{package.current_action}"
                for package in task.packages
            )
            parts = ""
            if report and report.get("rocket_silos"):
                parts = (
                    " parts="
                    + str(report["rocket_silos"][0].get("rocket_parts", 0))
                )
            print(
                f"{task.phase.value} "
                f"{package_progress}{parts} | {task.progress_note}",
                flush=True,
            )
            last_progress_at = now

        try:
            advance_execution(bridge, task)
        except BridgeError as exc:
            refreshed = load_execution(bridge, task_id)
            if refreshed.phase == ExecutionPhase.BLOCKED:
                detail = (
                    refreshed.blocker
                    or refreshed.progress_note
                    or str(exc)
                )
                raise RuntimeError(f"task blocked: {detail}") from exc
            raise
        time.sleep(0.015)
    raise TimeoutError(
        "rocket-construction workflow did not complete within "
        f"{timeout:g} seconds"
    )


def assert_acceptance(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    plan,
    task_id: str,
    restarts: dict[str, bool],
    *,
    require_restarts: bool,
) -> dict:
    report = scenario.remote(
        "factorio_companion_test_helper",
        "report",
        task_id,
    )
    if not report.get("ok"):
        raise AssertionError(
            report.get("error", "fixture report failed")
        )
    if report["execution"]["status"] != "complete":
        raise AssertionError(
            "rocket construction did not complete: "
            f"{report['execution']}"
        )
    if (
        report["plan"]["approved_revision_hash"] != plan.revision_hash
        or report["execution"]["revision_hash"] != plan.revision_hash
    ):
        raise AssertionError("rocket-construction revision hash changed")
    if report["committed_actions"] != report["planned_actions"]:
        raise AssertionError(
            f"committed {report['committed_actions']} of "
            f"{report['planned_actions']} actions"
        )
    if report["built_actions"] != report["planned_build_actions"]:
        raise AssertionError(
            f"built {report['built_actions']} of "
            f"{report['planned_build_actions']} entities"
        )
    if report["duplicate_entities"] != 0:
        raise AssertionError(
            f"found {report['duplicate_entities']} duplicate entities"
        )
    committed_by_worker = report.get("committed_by_worker", {})
    if len(
        [
            count
            for count in committed_by_worker.values()
            if int(count) > 0
        ]
    ) != 2:
        raise AssertionError(
            f"both workers must construct the stage: {committed_by_worker}"
        )
    silos = report.get("rocket_silos", [])
    if len(silos) != 1:
        raise AssertionError(f"expected one approved silo, got {silos}")
    required_parts = int(
        plan.verification.contracts["required_parts"]
    )
    if (
        not silos[0].get("rocket_ready")
        and int(silos[0].get("rocket_parts", 0)) < required_parts
    ):
        raise AssertionError(
            "silo has neither an assembled rocket nor the required parts: "
            f"{silos[0]}"
        )
    if silos[0].get("recipe") != "rocket-part":
        raise AssertionError(
            f"silo recipe changed: {silos[0].get('recipe')}"
        )

    initial_supply = {
        **INITIAL_DEPOT,
        "rocket-silo": 1,
    }
    remaining = depot_inventory(report)
    for item, required in plan.required_items.items():
        expected = int(initial_supply.get(item, 0)) - int(required)
        if remaining.get(item, 0) != expected:
            raise AssertionError(
                f"{item} accounting mismatch: expected {expected}, "
                f"got {remaining.get(item, 0)}"
            )
    for worker in report.get("workers", {}).values():
        if worker.get("inventory"):
            raise AssertionError(
                f"worker {worker['id']} retained construction items"
            )
    if require_restarts and not all(restarts.values()):
        raise AssertionError(
            f"restart exercises were not reached: {restarts}"
        )

    before = {
        "committed": report["committed_actions"],
        "built": report["built_actions"],
        "duplicates": report["duplicate_entities"],
        "supplies": remaining,
        "rocket_ready": bool(silos[0].get("rocket_ready")),
    }
    for package in plan.work_packages:
        replay = bridge.work_package_step(task_id, package.id)
        if replay.get("status") != "complete":
            raise AssertionError(
                f"completed package replay failed: {replay}"
            )
    after_report = scenario.remote(
        "factorio_companion_test_helper",
        "report",
        task_id,
    )
    after = {
        "committed": after_report["committed_actions"],
        "built": after_report["built_actions"],
        "duplicates": after_report["duplicate_entities"],
        "supplies": depot_inventory(after_report),
        "rocket_ready": bool(
            after_report["rocket_silos"][0].get("rocket_ready")
        ),
    }
    if after != before:
        raise AssertionError(
            f"completed package replay mutated state: {before} -> {after}"
        )
    note = str(report["execution"].get("progress_note", ""))
    if "verified" not in note:
        raise AssertionError(
            f"task did not report authoritative verification: {note}"
        )
    return {
        "scenario": "rocket-construction",
        "task_id": task_id,
        "revision_hash": plan.revision_hash,
        "planned_actions": report["planned_actions"],
        "worker_ids": sorted(report.get("workers", {})),
        "committed_by_worker": committed_by_worker,
        "rocket_parts": int(silos[0]["rocket_parts"]),
        "rocket_ready": bool(silos[0].get("rocket_ready")),
        "required_parts": required_parts,
        "progress_note": note,
        "restarts": restarts,
        "duplicate_entities": report["duplicate_entities"],
        "material_accounting": "exact",
        "idempotent_replay": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run the pinned approval-bound rocket-construction scenario."
        )
    )
    parser.add_argument(
        "--image",
        default="factoriotools/factorio:2.0.77",
    )
    parser.add_argument("--rcon-port", type=int, default=27026)
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--keep-container", action="store_true")
    parser.add_argument("--skip-restarts", action="store_true")
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()

    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        ROOT / "artifacts" / "headless-rocket-construction",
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
            raise AssertionError(
                f"synthetic mission approval failed: {approval}"
            )
        staged = bridge.stage_plan(plan)
        if staged.get("status") != "approved":
            raise AssertionError(
                f"mission envelope did not grant subplan: {staged}"
            )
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
                "python scripts/run_headless_rocket_construction.py "
                f"--timeout {args.timeout:g}"
                + (" --skip-restarts" if args.skip_restarts else "")
                + (" --validate-only" if args.validate_only else "")
            ),
        )
        print(
            f"headless rocket construction scenario failed: {exc}",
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
