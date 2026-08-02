from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = {
    "red": (
        "tests/test_procedural_planner.py::ProceduralPlannerTests::"
        "test_registered_inputs_compile_to_two_deterministic_work_packages"
    ),
    "logistic": (
        "tests/test_procedural_planner.py::ProceduralPlannerTests::"
        "test_logistic_science_compiler_builds_exact_graph_and_allocations"
    ),
    "mixed": (
        "tests/test_generic_production.py::GenericProductionTests::"
        "test_mixed_item_fluid_graph_and_plan_are_deterministic"
    ),
    "mining": (
        "tests/test_mission_engine.py::MissionEngineTests::"
        "test_mining_compiler_creates_registered_outputs_in_two_packages"
    ),
    "smelting": (
        "tests/test_mission_engine.py::MissionEngineTests::"
        "test_smelting_compiler_consumes_ore_contracts_and_registers_plates"
    ),
    "bootstrap_power": (
        "tests/test_fresh_bootstrap.py::FreshBootstrapTests::"
        "test_compact_power_layout_compiles_deterministically"
    ),
    "rail": (
        "tests/test_rail_planner.py::"
        "test_rail_outpost_compiles_two_dedicated_services_deterministically"
    ),
}


def measured_test(repository: Path, node_id: str) -> float:
    command = (
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "--disable-warnings",
        node_id,
    )
    environment = dict(os.environ)
    environment["PYTHONHASHSEED"] = "0"
    started = time.perf_counter()
    result = subprocess.run(
        command,
        cwd=repository,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    elapsed = time.perf_counter() - started
    if result.returncode:
        output = "\n".join(
            value.strip() for value in (result.stdout, result.stderr) if value.strip()
        )
        raise RuntimeError(f"benchmark test failed: {node_id}\n{output}")
    return elapsed


def run_benchmarks(
    scenarios: tuple[str, ...],
    *,
    warmups: int,
    measured_runs: int,
    baseline: dict[str, object] | None,
    repository: Path,
) -> dict[str, object]:
    results: dict[str, object] = {}
    baseline_scenarios = dict((baseline or {}).get("scenarios") or {})
    for scenario in scenarios:
        node_id = SCENARIOS[scenario]
        print(f"[{scenario}] warm-up {warmups}, measured {measured_runs}", flush=True)
        for index in range(warmups):
            elapsed = measured_test(repository, node_id)
            print(f"  warm-up {index + 1}: {elapsed:.3f}s", flush=True)
        samples = []
        for index in range(measured_runs):
            elapsed = measured_test(repository, node_id)
            samples.append(elapsed)
            print(f"  run {index + 1}: {elapsed:.3f}s", flush=True)
        median = statistics.median(samples)
        baseline_row = dict(baseline_scenarios.get(scenario) or {})
        baseline_median = baseline_row.get("median_seconds")
        regression = None
        status = "recorded"
        if isinstance(baseline_median, int | float) and baseline_median > 0:
            regression = (median / float(baseline_median) - 1) * 100
            status = "pass" if regression <= 10 else "regression"
        results[scenario] = {
            "node_id": node_id,
            "samples_seconds": [round(value, 6) for value in samples],
            "median_seconds": round(median, 6),
            "minimum_seconds": round(min(samples), 6),
            "maximum_seconds": round(max(samples), 6),
            "baseline_median_seconds": baseline_median,
            "regression_percent": (
                round(regression, 3) if regression is not None else None
            ),
            "status": status,
        }
    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark deterministic planner scenarios with one warm-up and five "
            "measured runs by default."
        )
    )
    parser.add_argument(
        "--scenario",
        action="append",
        choices=tuple(SCENARIOS),
        dest="scenarios",
    )
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument(
        "--repository",
        type=Path,
        default=ROOT,
        help="Repository checkout containing the benchmarked implementation.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "docs" / "architecture-exemption-benchmarks.json",
    )
    args = parser.parse_args()
    if args.warmups < 0 or args.runs < 1:
        parser.error("--warmups must be nonnegative and --runs must be positive")
    baseline = (
        json.loads(args.baseline.read_text(encoding="utf-8"))
        if args.baseline
        else None
    )
    repository = args.repository.resolve()
    if not (repository / "factorio_companion").is_dir():
        parser.error("--repository must contain factorio_companion")
    scenarios = tuple(args.scenarios or SCENARIOS)
    commit = subprocess.run(
        ("git", "rev-parse", "HEAD"),
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    report = {
        "schema": 1,
        "commit": commit,
        "repository": str(repository),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "measurement": "pytest node wall time in a fresh process",
        "warmups": args.warmups,
        "measured_runs": args.runs,
        "scenarios": run_benchmarks(
            scenarios,
            warmups=args.warmups,
            measured_runs=args.runs,
            baseline=baseline,
            repository=repository,
        ),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    regressions = [
        name
        for name, row in report["scenarios"].items()
        if row["status"] == "regression"
    ]
    print(f"Wrote {args.output}")
    if regressions:
        print("Planner regressions above 10%: " + ", ".join(regressions))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
