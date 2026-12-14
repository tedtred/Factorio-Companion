"""Task benchmark: player requests scored on how they end.

See docs/benchmark.md. The pass rate on this benchmark is the release gate.
"""

from .model import (
    FAMILIES,
    HONEST_OUTCOMES,
    BenchmarkTask,
    Check,
    CheckResult,
    ModPack,
    Outcome,
    SuiteError,
    TaskResult,
    TaskTranscript,
)
from .runner import Driver, ScriptedDriver, run_tasks
from .scoring import GateReport, Score, classify, evaluate, gate, score, score_by
from .suite import Suite, load_packs, load_suite, parse_suite

__all__ = [
    "FAMILIES",
    "HONEST_OUTCOMES",
    "BenchmarkTask",
    "Check",
    "CheckResult",
    "Driver",
    "GateReport",
    "ModPack",
    "Outcome",
    "Score",
    "ScriptedDriver",
    "Suite",
    "SuiteError",
    "TaskResult",
    "TaskTranscript",
    "classify",
    "evaluate",
    "gate",
    "load_packs",
    "load_suite",
    "parse_suite",
    "run_tasks",
    "score",
    "score_by",
]
