from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.bridge import BridgeError, FactorioBridge
from factorio_companion.copilot_models import (
    MissionStageStatus,
    MissionState,
    MissionStatus,
)
from factorio_companion.mission_engine import MissionEngine
from factorio_companion.models import (
    BridgeEvent,
    PlayerSnapshot,
    Position,
)
from factorio_companion.reasoners import RuleBasedReasoner
from factorio_companion.state_store import CompanionStateStore
from factorio_companion.tasks import CompanionTask, TaskStatus
from scripts.run_headless_60spm import (
    HeadlessScenario,
    depot_inventory,
    drive,
)


PROMPT = (
    "we have large deposits of copper and iron up north can you setup "
    "a rail road depot and mine to collect the deposits?"
)
EVENT_ID = 62001
ZONE = {
    "left_top": {"x": -150, "y": -155},
    "right_bottom": {"x": 150, "y": 100},
}


def mutate(
    scenario: HeadlessScenario,
    payload: dict[str, object],
) -> dict[str, Any]:
    result = scenario.remote(
        "factorio_companion_test_helper",
        "mutate",
        payload,
    )
    if not result.get("ok"):
        raise RuntimeError(
            str(result.get("error", "fixture mutation failed"))
        )
    return result


def resource_grid(
    minimum_x: float,
    minimum_y: float,
    columns: int = 16,
    rows: int = 8,
) -> list[dict[str, float]]:
    return [
        {
            "x": minimum_x + column * 4,
            "y": minimum_y + row * 4,
        }
        for row in range(rows)
        for column in range(columns)
    ]


def prepare_world(
    scenario: HeadlessScenario,
    *,
    railway_unlocked: bool,
) -> dict[str, Any]:
    prepared = mutate(
        scenario,
        {
            "action": "prepare_campaign_area",
            "surface": "nauvis",
            "force": "player",
            **ZONE,
            "game_speed": 64,
            "peaceful": True,
        },
    )
    technologies = ["electric-mining-drill"]
    if railway_unlocked:
        technologies.extend(
            ("railway", "automated-rail-transportation")
        )
    researched = mutate(
        scenario,
        {
            "action": "research_technologies",
            "force": "player",
            "technologies": technologies,
        },
    )
    supplies = (
        scenario.bridge().snapshot().supply_chests.get("player") or []
    )
    routing_depot = next(
        (
            supply
            for supply in supplies
            if "underground-belt" in (supply.get("inventory") or {})
        ),
        None,
    )
    fluid_depot = next(
        (
            supply
            for supply in supplies
            if "pipe-to-ground" in (supply.get("inventory") or {})
        ),
        None,
    )
    if routing_depot is None or fluid_depot is None:
        raise RuntimeError(
            "fixture did not expose its registered routing and fluid depots"
        )
    mutate(
        scenario,
        {
            "action": "add_supply_items",
            "surface": "nauvis",
            "force": "player",
            "position": dict(routing_depot["position"]),
            "items": {
                "rail": 400,
                "coal": 200,
                "steel-chest": 100,
            },
        },
    )
    mutate(
        scenario,
        {
            "action": "add_supply_items",
            "surface": "nauvis",
            "force": "player",
            "position": dict(fluid_depot["position"]),
            "items": {
                "electric-mining-drill": 80,
                "locomotive": 4,
                "cargo-wagon": 4,
                "train-stop": 4,
            },
        },
    )
    patches: dict[str, int] = {}
    for item, positions in (
        ("iron-ore", resource_grid(-74.5, -146.5)),
        ("copper-ore", resource_grid(14.5, -146.5)),
    ):
        patches[item] = 0
        for offset in range(0, len(positions), 64):
            created = mutate(
                scenario,
                {
                    "action": "create_resources",
                    "surface": "nauvis",
                    "name": item,
                    "amount": 1_000_000,
                    "positions": positions[offset : offset + 64],
                },
            )
            patches[item] += len(created.get("positions", []))
    return {
        "prepared": prepared,
        "researched": list(researched.get("technologies", [])),
        "resource_entities": patches,
        "railway_initially_unlocked": railway_unlocked,
    }


def canonical_mission(
    bridge: FactorioBridge,
    mission_id: str,
) -> MissionState:
    return next(
        mission
        for mission in bridge.missions()
        if mission.spec.id == mission_id
    )


def construction_task(
    bridge: FactorioBridge,
    mission_id: str,
) -> CompanionTask | None:
    matches = [
        task
        for task in bridge.tasks()
        if task.mission_id == mission_id
        and task.mission_stage_id == "stage-020-north-ore-rail-outpost"
        and task.status != TaskStatus.CANCELLED
    ]
    if len(matches) > 1:
        raise AssertionError(
            f"rail construction has {len(matches)} authoritative tasks"
        )
    return matches[0] if matches else None


def stage_prompt_mission(
    bridge: FactorioBridge,
    engine: MissionEngine,
) -> MissionState:
    snapshot = bridge.snapshot()
    player = next(
        (value for value in snapshot.players if value.index == 1),
        PlayerSnapshot(
            1,
            "headless-rail-fixture",
            "player",
            "nauvis",
            Position(0, 0),
        ),
    )
    if not snapshot.players:
        snapshot = replace(snapshot, players=[player])
    tick = int(bridge.ping()["tick"])
    event = BridgeEvent(
        EVENT_ID,
        "user_order",
        tick,
        {
            "player_index": player.index,
            "player_name": player.name,
            "force": player.force,
            "surface": player.surface,
            "position": player.position.to_dict(),
            "text": PROMPT,
        },
    )
    decision = RuleBasedReasoner().decide(event, snapshot, [])
    if decision.mission_kind != "rail_outpost":
        raise AssertionError(
            f"north-deposit prompt classified as {decision.mission_kind!r}"
        )
    return engine.stage_from_decision(event, snapshot, decision)


def advance_to_construction(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    engine: MissionEngine,
    mission_id: str,
    *,
    expect_research: bool,
) -> tuple[CompanionTask, list[dict[str, Any]]]:
    research_results: list[dict[str, Any]] = []
    for _ in range(20):
        advanced = engine.advance_mission(mission_id)
        mission = advanced or canonical_mission(
            bridge,
            mission_id,
        )
        if (
            advanced is not None
            and advanced.status == MissionStatus.PAUSED_STRATEGY
            and advanced.blocker
            and "typed construction strategy is required"
            not in advanced.blocker.lower()
        ):
            raise RuntimeError(
                f"rail strategy failed: {advanced.blocker}"
            )
        mission = canonical_mission(bridge, mission_id)
        if mission.status in {
            MissionStatus.BLOCKED,
            MissionStatus.CANCELLED,
        }:
            raise RuntimeError(
                f"mission {mission.status.value}: {mission.blocker}"
            )
        task = construction_task(bridge, mission_id)
        if task is not None:
            if expect_research and not research_results:
                raise AssertionError(
                    "locked railway mission skipped its research stage"
                )
            return task, research_results
        stage = next(
            (
                value
                for value in mission.stages
                if value.id == mission.current_stage_id
            ),
            None,
        )
        if (
            stage is not None
            and stage.kind == "research"
            and stage.status == MissionStageStatus.RESEARCHING
        ):
            before = bridge.capabilities("player").fingerprint
            completed = mutate(
                scenario,
                {
                    "action": "complete_mission_research",
                    "mission_id": mission_id,
                    "stage_id": stage.id,
                },
            )
            after = bridge.capabilities("player").fingerprint
            research_results.append(
                {
                    "stage_id": stage.id,
                    "technologies": list(
                        completed.get("technologies", [])
                    ),
                    "capability_before": before,
                    "capability_after": after,
                }
            )
            if before == after:
                raise AssertionError(
                    "railway research did not refresh the capability fingerprint"
                )
        time.sleep(0.02)
    mission = canonical_mission(bridge, mission_id)
    raise RuntimeError(
        "mission did not produce a rail construction task: "
        f"{mission.status.value} {mission.current_stage_id} {mission.blocker}"
    )


def assert_rail_acceptance(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    engine: MissionEngine,
    mission: MissionState,
    task: CompanionTask,
    initial_supplies: dict[str, int],
    restarts: dict[str, bool],
    research_results: list[dict[str, Any]],
    *,
    require_restarts: bool,
) -> dict[str, Any]:
    report = scenario.remote(
        "factorio_companion_test_helper",
        "report",
        task.id,
    )
    if not report.get("ok"):
        raise AssertionError(report.get("error", "fixture report failed"))
    plan_summary = dict(report.get("plan") or {})
    task_summary = dict(report.get("task") or {})
    revision_hash = str(task_summary.get("revision_hash", ""))
    if not revision_hash or any(
        str(value) != revision_hash
        for value in (
            plan_summary.get("revision_hash", ""),
            plan_summary.get("approved_revision_hash", ""),
        )
    ):
        raise AssertionError(
            "plan, approval, and task revision hashes do not match"
        )
    if task.mission_envelope_hash != mission.envelope.envelope_hash:
        raise AssertionError("task escaped the approved mission envelope")
    if report["committed_actions"] != report["planned_actions"]:
        raise AssertionError(
            f"committed {report['committed_actions']} of "
            f"{report['planned_actions']} actions"
        )
    if report["built_actions"] != report["planned_build_actions"]:
        raise AssertionError(
            f"built {report['built_actions']} of "
            f"{report['planned_build_actions']} build actions"
        )
    if report["duplicate_entities"] != 0:
        raise AssertionError(
            f"found {report['duplicate_entities']} duplicate entities"
        )
    committed_by_worker = {
        str(worker): int(count)
        for worker, count in report.get(
            "committed_by_worker",
            {},
        ).items()
        if int(count) > 0
    }
    if len(committed_by_worker) != 2:
        raise AssertionError(
            f"both workers must construct the outpost: {committed_by_worker}"
        )
    workers = report.get("workers", {})
    if len(workers) != 2:
        raise AssertionError(f"expected two workers, got {list(workers)}")
    for worker in workers.values():
        if worker.get("inventory"):
            raise AssertionError(
                f"worker {worker.get('id')} retained construction items"
            )

    remaining = depot_inventory(report)
    for item, count in task.required_items.items():
        expected = initial_supplies.get(item, 0) - int(count)
        if remaining.get(item, 0) != expected:
            raise AssertionError(
                f"{item} accounting mismatch: expected {expected}, "
                f"got {remaining.get(item, 0)}"
            )

    services = dict(report.get("rail_services") or {})
    verification = dict(report.get("rail_verification") or {})
    if len(services) != 2 or set(services) != set(verification):
        raise AssertionError(
            "expected two authoritative, verified rail services"
        )
    for service_id, service in services.items():
        if service.get("item") not in {"iron-ore", "copper-ore"}:
            raise AssertionError(
                f"{service_id} carries unexpected cargo {service.get('item')}"
            )
        if int(service.get("delivery_count", 0)) < 2:
            raise AssertionError(
                f"{service_id} completed fewer than two deliveries"
            )
        measured = float(
            verification[service_id].get(
                "measured_rate_per_minute",
                0,
            )
        )
        minimum = float(service.get("minimum_rate_per_minute", 0))
        if measured + 0.01 < minimum:
            raise AssertionError(
                f"{service_id} delivered {measured:.2f}/min, "
                f"below {minimum:.2f}/min"
            )

    before_replay = {
        "committed": report["committed_actions"],
        "built": report["built_actions"],
        "duplicates": report["duplicate_entities"],
        "supplies": remaining,
    }
    for package in task.work_packages:
        replay = bridge.work_package_step(task.id, str(package["id"]))
        if replay.get("status") != "complete":
            raise AssertionError(
                f"completed package replay failed: {replay}"
            )
    replay_report = scenario.remote(
        "factorio_companion_test_helper",
        "report",
        task.id,
    )
    after_replay = {
        "committed": replay_report["committed_actions"],
        "built": replay_report["built_actions"],
        "duplicates": replay_report["duplicate_entities"],
        "supplies": depot_inventory(replay_report),
    }
    if after_replay != before_replay:
        raise AssertionError(
            "completed package replay mutated authoritative state: "
            f"{before_replay} -> {after_replay}"
        )

    for _ in range(5):
        engine.advance_mission(mission.spec.id)
        canonical = canonical_mission(bridge, mission.spec.id)
        if canonical.status == MissionStatus.COMPLETE:
            break
    else:
        canonical = canonical_mission(bridge, mission.spec.id)
        raise AssertionError(
            "rail construction completed but mission did not: "
            f"{canonical.status.value} {canonical.current_stage_id}"
        )
    if require_restarts and not all(restarts.values()):
        raise AssertionError(
            f"restart exercises were not reached: {restarts}"
        )
    note = str(task_summary.get("progress_note", ""))
    if "verified" not in note:
        raise AssertionError(
            f"task did not report rail verification: {note}"
        )
    return {
        "scenario": "north-deposit-rail-outpost",
        "prompt": PROMPT,
        "mission_id": mission.spec.id,
        "mission_status": canonical.status.value,
        "task_id": task.id,
        "revision_hash": revision_hash,
        "envelope_hash": mission.envelope.envelope_hash,
        "planned_actions": report["planned_actions"],
        "planned_build_actions": report["planned_build_actions"],
        "worker_ids": sorted(workers),
        "committed_by_worker": committed_by_worker,
        "rail_services": services,
        "rail_verification": verification,
        "research": research_results,
        "restarts": restarts,
        "duplicate_entities": report["duplicate_entities"],
        "material_accounting": "exact",
        "progress_note": note,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run the pinned north-deposit rail mission acceptance."
        )
    )
    parser.add_argument(
        "--image",
        default="factoriotools/factorio:2.0.77",
    )
    parser.add_argument("--rcon-port", type=int, default=27028)
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("--keep-container", action="store_true")
    parser.add_argument("--skip-restarts", action="store_true")
    parser.add_argument(
        "--technology",
        choices=("locked", "unlocked"),
        default="unlocked",
        help="Whether railway is available when the prompt arrives.",
    )
    args = parser.parse_args()

    artifact_dir = (
        ROOT
        / "artifacts"
        / f"headless-rail-outpost-{args.technology}"
    )
    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        artifact_dir,
        args.keep_container,
    )
    store: CompanionStateStore | None = None
    try:
        scenario.prepare()
        scenario.start(scenario.create_save())
        fixture = prepare_world(
            scenario,
            railway_unlocked=args.technology == "unlocked",
        )
        bridge = scenario.bridge()
        store = CompanionStateStore(
            str(scenario.artifact_dir / "rail-supervisor.sqlite")
        )
        engine = MissionEngine(bridge=bridge, state_store=store)
        mission = stage_prompt_mission(bridge, engine)
        (scenario.artifact_dir / "mission-draft.json").write_text(
            json.dumps(mission.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        zone = dict(mission.envelope.expansion_zones[0])
        context_center = {
            "x": (
                float(zone["left_top_x"])
                + float(zone["right_bottom_x"])
            )
            / 2,
            "y": (
                float(zone["left_top_y"])
                + float(zone["right_bottom_y"])
            )
            / 2,
        }
        planning_context = bridge.site_context(
            "nauvis",
            "player",
            context_center,
            256,
        )
        (scenario.artifact_dir / "site-context.json").write_text(
            json.dumps(planning_context, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        approval = scenario.remote(
            "factorio_companion_test_helper",
            "approve_mission",
            mission.spec.id,
        )
        if not approval.get("ok"):
            raise AssertionError(
                f"synthetic mission approval failed: {approval}"
            )
        task, research_results = advance_to_construction(
            scenario,
            bridge,
            engine,
            mission.spec.id,
            expect_research=args.technology == "locked",
        )
        (scenario.artifact_dir / "task.json").write_text(
            json.dumps(task.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        before = scenario.remote(
            "factorio_companion_test_helper",
            "report",
            task.id,
        )
        initial_supplies = depot_inventory(before)
        bridge, restarts = drive(
            scenario,
            task.id,
            args.timeout,
            exercise_restarts=not args.skip_restarts,
        )
        store.close()
        store = CompanionStateStore(
            str(scenario.artifact_dir / "rail-supervisor.sqlite")
        )
        engine = MissionEngine(bridge=bridge, state_store=store)
        result = assert_rail_acceptance(
            scenario,
            bridge,
            engine,
            mission,
            task,
            initial_supplies,
            restarts,
            research_results,
            require_restarts=not args.skip_restarts,
        )
        result["fixture"] = fixture
        scenario.assert_clean_logs()
        (scenario.artifact_dir / "result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (
        AssertionError,
        BridgeError,
        RuntimeError,
        StopIteration,
        TimeoutError,
        ValueError,
    ) as exc:
        print(f"headless rail outpost failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if store is not None:
            store.close()
        try:
            scenario.close()
        except Exception as exc:
            print(
                f"could not collect headless logs: {exc}",
                file=sys.stderr,
            )


if __name__ == "__main__":
    raise SystemExit(main())
