"""Loading and validating benchmark suites and mod packs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .model import BenchmarkTask, ModPack, SuiteError
from .scoring import validate_check
from .worlds import expand_setup

ROOT = Path(__file__).resolve().parents[2]
BENCHMARKS = ROOT / "benchmarks"


@dataclass(frozen=True)
class Suite:
    name: str
    description: str
    tasks: tuple[BenchmarkTask, ...]
    packs: dict[str, ModPack]

    def select(
        self,
        *,
        ids: tuple[str, ...] = (),
        families: tuple[str, ...] = (),
        packs: tuple[str, ...] = (),
    ) -> tuple[BenchmarkTask, ...]:
        unknown = set(ids) - {task.id for task in self.tasks}
        if unknown:
            raise SuiteError(f"unknown task ids: {sorted(unknown)}")
        return tuple(
            task
            for task in self.tasks
            if (not ids or task.id in ids)
            and (not families or task.family in families)
            and (not packs or task.pack in packs)
        )


def load_packs(path: Path | None = None) -> dict[str, ModPack]:
    data = json.loads((path or BENCHMARKS / "packs.json").read_text("utf-8"))
    packs = [ModPack.from_dict(value) for value in data.get("packs", [])]
    if any(not pack.id for pack in packs):
        raise SuiteError("every mod pack needs an id")
    return {pack.id: pack for pack in packs}


def parse_suite(data: dict[str, Any], packs: dict[str, ModPack]) -> Suite:
    tasks = tuple(BenchmarkTask.from_dict(value) for value in data.get("tasks", []))
    seen: set[str] = set()
    for task in tasks:
        if task.id in seen:
            raise SuiteError(f"duplicate task id {task.id}")
        seen.add(task.id)
        if task.pack not in packs:
            raise SuiteError(f"{task.id}: unknown mod pack {task.pack!r}")
        try:
            expand_setup(task.setup)
        except SuiteError as exc:
            raise SuiteError(f"{task.id}: {exc}") from exc
        for check in task.checks:
            try:
                validate_check(check)
            except SuiteError as exc:
                raise SuiteError(f"{task.id}: {exc}") from exc
    return Suite(
        name=str(data.get("suite", "")),
        description=str(data.get("description", "")),
        tasks=tasks,
        packs=packs,
    )


def load_suite(name: str = "v0", directory: Path | None = None) -> Suite:
    base = directory or BENCHMARKS
    path = base / f"{name}.json"
    if not path.exists():
        raise SuiteError(f"benchmark suite not found: {path}")
    packs = load_packs(base / "packs.json")
    return parse_suite(_read_suite(base, name, ()), packs)


def _read_suite(base: Path, name: str, seen: tuple[str, ...]) -> dict[str, Any]:
    """Read a suite file, putting the tasks of the suite it extends first."""

    if name in seen:
        raise SuiteError(f"benchmark suite {name} extends itself")
    path = base / f"{name}.json"
    if not path.exists():
        raise SuiteError(f"benchmark suite not found: {path}")
    data = json.loads(path.read_text("utf-8"))
    parent = str(data.get("extends", ""))
    if not parent:
        return data
    inherited = _read_suite(base, parent, (*seen, name)).get("tasks", [])
    return {**data, "tasks": [*inherited, *data.get("tasks", [])]}
