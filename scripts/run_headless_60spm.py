from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.bridge import BridgeError
from factorio_companion.headless import (
    FRESH_TEST_MARKER_MOD,
    FIXTURES,
    PRODUCTION_MOD,
    TEST_HELPER_MOD,
    HeadlessScenario,
    assert_acceptance,
    depot_inventory,
    drive,
    execution_id_from_stage,
    make_science_plan,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the proven 60 SPM Nauvis vertical slice."
    )
    parser.add_argument("--image", default="factoriotools/factorio:2.0.77")
    parser.add_argument("--rcon-port", type=int, default=27017)
    parser.add_argument("--timeout", type=float, default=420)
    parser.add_argument("--keep-container", action="store_true")
    parser.add_argument("--skip-restarts", action="store_true")
    parser.add_argument(
        "--science",
        choices=("red", "logistic"),
        default="red",
        help="Acceptance factory to build.",
    )
    args = parser.parse_args()

    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        ROOT / "artifacts" / f"headless-{args.science}-60spm",
        args.keep_container,
        container_label=f"{args.science}-60spm",
    )
    try:
        scenario.prepare()
        scenario.start(scenario.create_save())
        bridge = scenario.bridge()
        plan = make_science_plan(
            bridge,
            target_item=(
                "logistic-science-pack"
                if args.science == "logistic"
                else "automation-science-pack"
            ),
        )
        scenario.write_json("plan.json", plan.to_dict())
        validation = bridge.validate_plan(plan)
        if validation.get("status") != "valid":
            raise AssertionError(
                f"Factorio rejected generated placements: {validation}"
            )
        staged = bridge.stage_plan(plan)
        approval = scenario.remote(
            "factorio_companion_test_helper",
            "approve",
            plan.plan_id,
        )
        if not approval.get("ok"):
            raise AssertionError(
                f"synthetic fixture approval failed: {approval}"
            )
        execution_id = execution_id_from_stage(staged)
        bridge, restarts = drive(
            scenario,
            execution_id,
            args.timeout,
            exercise_restarts=not args.skip_restarts,
        )
        result = assert_acceptance(
            scenario,
            bridge,
            plan,
            execution_id,
            restarts,
            require_restarts=not args.skip_restarts,
        )
        scenario.assert_clean_logs()
        scenario.write_json("result.json", result)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (AssertionError, BridgeError, RuntimeError, TimeoutError) as exc:
        print(f"headless 60 SPM scenario failed: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            scenario.close()
        except Exception as exc:
            print(f"could not collect headless logs: {exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
