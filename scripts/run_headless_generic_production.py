from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.bridge import BridgeError, FactorioBridge
from factorio_companion.capability_coverage import (
    classify_capability_coverage,
)
from factorio_companion.copilot_models import GoalSpec
from factorio_companion.generic_production import GenericProductionCompiler
from factorio_companion.models import PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.procedural_planner import (
    ProceduralPlanner,
    PrototypeCatalog,
)
from scripts.run_headless_60spm import (
    HeadlessScenario,
    assert_acceptance,
    drive,
)


RESEARCH = (
    "steam-power",
    "automation",
    "automation-2",
    "electronics",
    "engine",
    "fluid-handling",
    "oil-gathering",
    "oil-processing",
    "lubricant",
    "electric-engine",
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
        raise RuntimeError(
            str(result.get("error", "fixture mutation failed"))
        )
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
    for endpoint_id, item, rate, position in (
        (
            "generic-iron-source",
            "iron-plate",
            120,
            {"x": -80.5, "y": -24.5},
        ),
        (
            "generic-copper-source",
            "copper-plate",
            120,
            {"x": -80.5, "y": 0.5},
        ),
        (
            "generic-steel-source",
            "steel-plate",
            120,
            {"x": -80.5, "y": 24.5},
        ),
    ):
        mutate(
            scenario,
            {
                "action": "create_input",
                "surface": "nauvis",
                "force": "player",
                "position": position,
                "item": item,
                "rate_per_minute": rate,
                "count": 5000,
                "endpoint_id": endpoint_id,
            },
        )
    mutate(
        scenario,
        {
            "action": "create_fluid_input",
            "surface": "nauvis",
            "force": "player",
            "position": {"x": -80.5, "y": 48.5},
            "fluid": "lubricant",
            "rate_per_minute": 600,
            "amount": 25000,
            "endpoint_id": "generic-lubricant-source",
        },
    )


def make_plan(
    bridge: FactorioBridge,
    catalog_data: dict[str, object] | None = None,
):
    catalog = PrototypeCatalog.from_dict(
        catalog_data
        or bridge.prototype_catalog("player", page_size=200)
    )
    site = bridge.site_context(
        "nauvis",
        "player",
        {"x": 0, "y": 0},
        160,
    )
    snapshot = WorldSnapshot(
        tick=bridge.ping()["tick"],
        players=[
            PlayerSnapshot(
                1,
                "headless-generic-fixture",
                "player",
                "nauvis",
                Position(0, 0),
            )
        ],
        input_endpoints=[
            endpoint.to_dict()
            for endpoint in bridge.inputs("player", "nauvis", 1)
        ],
        fluid_endpoints=[
            endpoint.to_dict()
            for endpoint in bridge.fluid_inputs(
                "player",
                "nauvis",
                1,
            )
        ],
        site_context=site,
    )
    goal = GoalSpec(
        id="headless-generic-electric-engines",
        text=(
            "Produce six electric engine units per minute from registered "
            "iron, copper, steel, and lubricant sources."
        ),
        title="Generic electric engines",
        player_index=1,
        force="player",
        surface="nauvis",
        created_event_id=61001,
        target_item="electric-engine-unit",
        target_rate=6,
        constraints={
            "require_input_endpoints": True,
            "site_blockers": list(
                (
                    *site.get("blockers", []),
                    *site.get("power_poles", []),
                )
            ),
        },
    )
    return GenericProductionCompiler(
        catalog,
        ProceduralPlanner(catalog),
    ).compile(goal, snapshot)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run the pinned mixed item/fluid generic-production acceptance."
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
    args = parser.parse_args()

    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        ROOT / "artifacts" / "headless-generic-production",
        args.keep_container,
    )
    try:
        scenario.prepare()
        scenario.start(scenario.create_save())
        prepare_world(scenario)
        bridge = scenario.bridge()
        catalog_data = bridge.prototype_catalog(
            "player",
            page_size=200,
        )
        capabilities = bridge.capabilities("player")
        coverage = classify_capability_coverage(
            catalog_data,
            bridge.technologies("player", page_size=200),
            capability_fingerprint=capabilities.fingerprint,
        )
        coverage_data = {
            "capability_fingerprint": coverage.capability_fingerprint,
            "summary": coverage.summary,
            "coverage": [
                record.to_dict() for record in coverage.records
            ],
        }
        (scenario.artifact_dir / "capability-coverage.json").write_text(
            json.dumps(coverage_data, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        unclassified = [
            record
            for record in coverage.records
            if record.mechanic_family == "unclassified-mechanic"
        ]
        if unclassified:
            names = ", ".join(
                f"{record.prototype_type}:{record.prototype}"
                for record in unclassified[:20]
            )
            raise AssertionError(
                "official prototype coverage contains unclassified entries: "
                + names
            )
        plan = make_plan(bridge, catalog_data)
        (scenario.artifact_dir / "plan.json").write_text(
            json.dumps(plan.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        validation = bridge.validate_plan(plan)
        if validation.get("status") != "valid":
            raise AssertionError(
                f"Factorio rejected generic production: {validation}"
            )
        bridge.stage_plan(plan)
        approval = scenario.remote(
            "factorio_companion_test_helper",
            "approve",
            plan.plan_id,
        )
        if not approval.get("ok"):
            raise AssertionError(
                f"synthetic fixture approval failed: {approval}"
            )
        task_id = plan.to_task().id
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
        result["scenario"] = "generic-electric-engine"
        result["capability_coverage"] = coverage.summary
        result["fluid_endpoint_ids"] = [
            endpoint.id for endpoint in plan.fluid_endpoints
        ]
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
        TimeoutError,
        ValueError,
    ) as exc:
        print(
            f"headless generic production failed: {exc}",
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
