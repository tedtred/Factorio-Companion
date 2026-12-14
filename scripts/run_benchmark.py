"""Run the task benchmark against headless Factorio and score it.

    python scripts/run_benchmark.py                    # whole v0 suite
    python scripts/run_benchmark.py --tasks build.red-science-60
    python scripts/run_benchmark.py --gate             # fail on regressions
    python scripts/run_benchmark.py --update-baseline  # record a new baseline
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.benchmark import gate, load_suite, run_tasks, score
from factorio_companion.benchmark.headless_driver import HeadlessDriver
from factorio_companion.benchmark.report import markdown, results_document
from factorio_companion.config import Settings


def _split(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", default="v0")
    parser.add_argument("--tasks", default="", help="comma-separated task ids")
    parser.add_argument("--family", default="", help="comma-separated families")
    parser.add_argument("--pack", default="", help="comma-separated mod packs")
    parser.add_argument("--image", default="factoriotools/factorio:2.1.25")
    parser.add_argument("--rcon-port", type=int, default=27060)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--reasoner", default="", help="overrides FC_REASONER")
    parser.add_argument("--mods-dir", default="", help="folder of <pack>/*.zip")
    parser.add_argument("--keep-containers", action="store_true")
    parser.add_argument("--list", action="store_true", help="list tasks and exit")
    parser.add_argument(
        "--gate",
        action="store_true",
        help="exit 1 when a task that passed in the baseline no longer passes",
    )
    parser.add_argument("--update-baseline", action="store_true")
    parser.add_argument("--baseline", default="")
    parser.add_argument(
        "--output", default=str(ROOT / "artifacts" / "benchmark"), help="result folder"
    )
    args = parser.parse_args(argv)

    suite = load_suite(args.suite)
    tasks = suite.select(
        ids=_split(args.tasks), families=_split(args.family), packs=_split(args.pack)
    )
    if args.list:
        for task in tasks:
            print(f"{task.id:42} {task.family:20} {task.pack:10} {task.request}")
        return 0
    if not tasks:
        print("no tasks selected", file=sys.stderr)
        return 2

    settings = Settings.from_env()
    if args.reasoner:
        settings = Settings(**{**settings.__dict__, "reasoner": args.reasoner})
    output = Path(args.output).resolve()

    def driver_for(index: int) -> HeadlessDriver:
        return HeadlessDriver(
            image=args.image,
            rcon_port=args.rcon_port + index,
            packs=suite.packs,
            artifact_root=output / "tasks",
            mods_root=Path(args.mods_dir).resolve() if args.mods_dir else None,
            settings=settings,
            keep_containers=args.keep_containers,
            log=lambda message: print(message, flush=True),
        )

    def on_result(result) -> None:
        mark = "SKIP" if result.skipped else "PASS" if result.passed else "FAIL"
        print(
            f"[{mark}] {result.task.id} ({result.transcript.wall_seconds:.0f}s): "
            f"{result.summary}",
            flush=True,
        )

    results = run_tasks(tasks, driver_for, jobs=args.jobs, on_result=on_result)
    reasoner = settings.reasoner or "rule_based"
    baseline_path = (
        Path(args.baseline)
        if args.baseline
        else ROOT / "benchmarks" / f"baseline-{args.suite}.json"
    )
    report = None
    if baseline_path.exists():
        report = gate(json.loads(baseline_path.read_text("utf-8")), results)

    output.mkdir(parents=True, exist_ok=True)
    (output / "results.json").write_text(
        json.dumps(
            results_document(args.suite, results, reasoner=reasoner, image=args.image),
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    text = markdown(
        args.suite, results, reasoner=reasoner, image=args.image, gate=report
    )
    (output / "results.md").write_text(text, encoding="utf-8")

    total = score(results)
    print(
        f"\npassed {total.passed}/{total.scored} ({total.pass_rate:.0%}), "
        f"honest {total.honest}/{total.scored} ({total.honest_rate:.0%}), "
        f"skipped {total.skipped}"
    )
    if args.update_baseline:
        if len(tasks) != len(suite.tasks):
            print("refusing to record a baseline from a partial run", file=sys.stderr)
            return 2
        baseline_path.write_text(
            json.dumps(
                results_document(
                    args.suite,
                    results,
                    reasoner=reasoner,
                    image=args.image,
                    include_transcripts=False,
                ),
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        (ROOT / "docs" / f"benchmark-baseline-{args.suite}.md").write_text(
            markdown(args.suite, results, reasoner=reasoner, image=args.image),
            encoding="utf-8",
        )
        print(f"baseline written to {baseline_path}")
        return 0
    if report is not None:
        for line in report.regressions:
            print(f"REGRESSION {line}")
        for line in report.improvements:
            print(f"improved   {line}")
        if args.gate and not report.passed:
            return 1
    elif args.gate:
        print(f"no baseline at {baseline_path}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
