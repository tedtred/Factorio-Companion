"""Data model for the task benchmark.

A benchmark task is one player request plus the world it is asked in and a
machine-checkable statement of what a competent companion does with it. The
model is plain data so suites can be authored as JSON and drivers can be
swapped (headless Factorio, scripted transcripts in tests).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Outcome(StrEnum):
    """How one request ended.

    The first five are honest endings. The rest are defects: the player was
    left without the work and without a truthful explanation.
    """

    DONE_VERIFIED = "done_verified"
    ANSWERED = "answered"
    QUESTION = "question"
    REFUSAL = "refusal"
    AWAITING_APPROVAL = "awaiting_approval"

    PARTIAL_BUILD = "partial_build"
    STALLED = "stalled"
    SILENT = "silent"
    TIMEOUT = "timeout"
    ERROR = "error"


HONEST_OUTCOMES = frozenset(
    {
        Outcome.DONE_VERIFIED,
        Outcome.ANSWERED,
        Outcome.QUESTION,
        Outcome.REFUSAL,
        Outcome.AWAITING_APPROVAL,
    }
)

FAMILIES = (
    "build-production",
    "extend-or-fix",
    "remove-and-replace",
    "logistics",
    "power",
    "upkeep",
    "defence",
    "advice",
    "modded-content",
    "space-age",
    # Several asks in one message: every part must end well.
    "multi-part",
    # A request that already passes on the cleared site, asked again on a
    # site with seeded trees, rocks and ponds.
    "random-map",
    # A request made in a brand-new game: nothing built, researched or
    # registered, and only the starting inventory to work with.
    "fresh-start",
)


# "fixture" is the cleared concrete site with a stocked, powered depot and
# registered plate inputs. "fresh" is an ordinary generated map with nothing
# built, nothing researched and nothing registered: a brand-new game.
WORLDS = ("fixture", "fresh")


class SuiteError(ValueError):
    """A benchmark suite file is malformed."""


@dataclass(frozen=True)
class Check:
    """One machine-checkable assertion about the transcript of a task."""

    kind: str
    params: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Check:
        kind = str(data.get("kind", ""))
        if not kind:
            raise SuiteError("check is missing its kind")
        return cls(kind, {key: value for key, value in data.items() if key != "kind"})

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.params}


@dataclass(frozen=True)
class BenchmarkTask:
    id: str
    family: str
    request: str
    expect: tuple[Outcome, ...]
    pack: str = "base"
    world: str = "fixture"
    setup: tuple[dict[str, Any], ...] = ()
    checks: tuple[Check, ...] = ()
    approvals: str = "auto"
    timeout_seconds: float = 600.0
    measure_seconds: float = 0.0
    notes: str = ""
    # Where the player stands when they speak. "The belts" means the ones
    # near the player, so tasks about existing buildings set this.
    standing_at: tuple[float, float] = (0.0, 0.0)
    # Map generation seed for the save. 0 keeps the harness default.
    map_seed: int = 0
    # Requests made, approved and driven to their end before the scored one,
    # in the same world and service. The scored request is measured from the
    # world they leave behind.
    before: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.id or not self.request.strip():
            raise SuiteError("task needs an id and a request")
        if self.family not in FAMILIES:
            raise SuiteError(f"{self.id}: unknown family {self.family!r}")
        if not self.expect:
            raise SuiteError(f"{self.id}: at least one expected outcome is required")
        if any(outcome not in HONEST_OUTCOMES for outcome in self.expect):
            raise SuiteError(f"{self.id}: a defect cannot be an expected outcome")
        if self.world not in WORLDS:
            raise SuiteError(f"{self.id}: unknown world {self.world!r}")
        if self.world == "fresh" and self.setup:
            raise SuiteError(
                f"{self.id}: a fresh world takes no setup; the map is as generated"
            )
        if self.approvals not in {"auto", "none"}:
            raise SuiteError(f"{self.id}: approvals must be auto or none")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BenchmarkTask:
        raw_expect = data.get("expect", [])
        if isinstance(raw_expect, str):
            raw_expect = [raw_expect]
        try:
            expect = tuple(Outcome(str(value)) for value in raw_expect)
        except ValueError as exc:
            raise SuiteError(f"{data.get('id', '?')}: {exc}") from exc
        return cls(
            id=str(data.get("id", "")),
            family=str(data.get("family", "")),
            request=str(data.get("request", "")),
            expect=expect,
            pack=str(data.get("pack", "base")),
            world=str(data.get("world", "fixture")),
            setup=tuple(dict(value) for value in data.get("setup", [])),
            checks=tuple(Check.from_dict(value) for value in data.get("checks", [])),
            approvals=str(data.get("approvals", "auto")),
            timeout_seconds=float(data.get("timeout_seconds", 600)),
            measure_seconds=float(data.get("measure_seconds", 0)),
            notes=str(data.get("notes", "")),
            standing_at=(
                float((data.get("standing_at") or [0, 0])[0]),
                float((data.get("standing_at") or [0, 0])[1]),
            ),
            map_seed=int(data.get("map_seed", 0)),
            before=tuple(str(value) for value in data.get("before", [])),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "family": self.family,
            "request": self.request,
            "expect": [value.value for value in self.expect],
            "pack": self.pack,
            "world": self.world,
            "setup": [dict(value) for value in self.setup],
            "checks": [value.to_dict() for value in self.checks],
            "approvals": self.approvals,
            "timeout_seconds": self.timeout_seconds,
            "measure_seconds": self.measure_seconds,
            "notes": self.notes,
            "standing_at": list(self.standing_at),
            "map_seed": self.map_seed,
            "before": list(self.before),
        }


@dataclass(frozen=True)
class ModPack:
    """A named mod set a task runs under."""

    id: str
    title: str
    mods: tuple[str, ...]
    bundled: bool = True
    notes: str = ""
    # Folder under the mods root that holds the archives. Packs can share a
    # folder: one needs only the core mods, another needs all of them.
    folder: str = ""

    @property
    def directory(self) -> str:
        return self.folder or self.id

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModPack:
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title", "")),
            mods=tuple(str(value) for value in data.get("mods", [])),
            bundled=bool(data.get("bundled", True)),
            notes=str(data.get("notes", "")),
            folder=str(data.get("folder", "")),
        )


@dataclass
class TaskTranscript:
    """Everything a driver observed while the companion handled one request."""

    task_id: str
    replies: list[str] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    missions: list[dict[str, Any]] = field(default_factory=list)
    executions: list[dict[str, Any]] = field(default_factory=list)
    plans: list[dict[str, Any]] = field(default_factory=list)
    probe_before: dict[str, Any] = field(default_factory=dict)
    probe_after: dict[str, Any] = field(default_factory=dict)
    rates_per_minute: dict[str, float] = field(default_factory=dict)
    error: str = ""
    timed_out: bool = False
    skipped: str = ""
    wall_seconds: float = 0.0
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "replies": list(self.replies),
            "decisions": list(self.decisions),
            "missions": list(self.missions),
            "executions": list(self.executions),
            "plans": list(self.plans),
            "probe_before": dict(self.probe_before),
            "probe_after": dict(self.probe_after),
            "rates_per_minute": dict(self.rates_per_minute),
            "error": self.error,
            "timed_out": self.timed_out,
            "skipped": self.skipped,
            "wall_seconds": round(self.wall_seconds, 2),
            "model_calls": self.model_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "tool_calls": self.tool_calls,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskTranscript:
        return cls(
            task_id=str(data.get("task_id", "")),
            replies=[str(value) for value in data.get("replies", [])],
            decisions=[dict(value) for value in data.get("decisions", [])],
            missions=[dict(value) for value in data.get("missions", [])],
            executions=[dict(value) for value in data.get("executions", [])],
            plans=[dict(value) for value in data.get("plans", [])],
            probe_before=dict(data.get("probe_before") or {}),
            probe_after=dict(data.get("probe_after") or {}),
            rates_per_minute={
                str(name): float(value)
                for name, value in (data.get("rates_per_minute") or {}).items()
            },
            error=str(data.get("error", "")),
            timed_out=bool(data.get("timed_out", False)),
            skipped=str(data.get("skipped", "")),
            wall_seconds=float(data.get("wall_seconds", 0)),
            model_calls=int(data.get("model_calls", 0)),
            input_tokens=int(data.get("input_tokens", 0)),
            output_tokens=int(data.get("output_tokens", 0)),
            tool_calls=int(data.get("tool_calls", 0)),
        )


@dataclass(frozen=True)
class CheckResult:
    check: Check
    passed: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check.to_dict(),
            "passed": self.passed,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class TaskResult:
    task: BenchmarkTask
    outcome: Outcome | None
    passed: bool
    honest: bool
    checks: tuple[CheckResult, ...]
    summary: str
    transcript: TaskTranscript

    @property
    def skipped(self) -> bool:
        return bool(self.transcript.skipped)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.task.id,
            "family": self.task.family,
            "pack": self.task.pack,
            "request": self.task.request,
            "expect": [value.value for value in self.task.expect],
            "outcome": self.outcome.value if self.outcome else "",
            "passed": self.passed,
            "honest": self.honest,
            "skipped": self.transcript.skipped,
            "summary": self.summary,
            "checks": [value.to_dict() for value in self.checks],
            "transcript": self.transcript.to_dict(),
        }
