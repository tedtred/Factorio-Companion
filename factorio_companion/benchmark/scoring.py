"""Pure scoring: transcript -> outcome -> task result -> suite score -> gate."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .model import (
    HONEST_OUTCOMES,
    BenchmarkTask,
    Check,
    CheckResult,
    Outcome,
    SuiteError,
    TaskResult,
    TaskTranscript,
)

ASK_INTENTS = frozenset({"ask_clarifying_question", "ask", "ask_player"})
REFUSE_INTENTS = frozenset({"refuse", "refusal"})
TERMINAL_MISSION_OK = frozenset({"completed", "complete"})


def committed_actions(transcript: TaskTranscript) -> int:
    return sum(
        int(value.get("committed_actions", 0)) for value in transcript.executions
    )


def built_entities(transcript: TaskTranscript) -> int:
    """Net player-force entities added during the task."""

    before = int(transcript.probe_before.get("entity_total", 0))
    after = int(transcript.probe_after.get("entity_total", before))
    return after - before


def classify(transcript: TaskTranscript) -> Outcome:
    """Reduce a transcript to the one way the request ended."""

    if transcript.error:
        return Outcome.ERROR
    executions = transcript.executions
    committed = committed_actions(transcript)
    if executions:
        phases = {str(value.get("phase", "")) for value in executions}
        if phases == {"complete"} and all(
            bool(value.get("verified", False)) for value in executions
        ):
            return Outcome.DONE_VERIFIED
        if committed > 0:
            return (
                Outcome.TIMEOUT if _still_working(transcript) else Outcome.PARTIAL_BUILD
            )
    intents = [str(value.get("intent", "")) for value in transcript.decisions]
    if committed == 0:
        if any(intent in REFUSE_INTENTS for intent in intents):
            return Outcome.REFUSAL
        if any(intent in ASK_INTENTS for intent in intents):
            return Outcome.QUESTION
    if committed == 0 and _awaiting_approval(transcript):
        return Outcome.AWAITING_APPROVAL
    if transcript.missions and not executions:
        statuses = {str(value.get("status", "")) for value in transcript.missions}
        if statuses <= TERMINAL_MISSION_OK:
            return Outcome.DONE_VERIFIED
    if transcript.missions or executions:
        return Outcome.TIMEOUT if _still_working(transcript) else Outcome.STALLED
    if any(reply.strip() for reply in transcript.replies):
        if intents and all(intent == "reply" for intent in intents):
            return Outcome.ANSWERED
        # A reply that announced work which never materialised is not an answer.
        return Outcome.STALLED if intents else Outcome.ANSWERED
    return Outcome.SILENT


def _awaiting_approval(transcript: TaskTranscript) -> bool:
    """Work is proposed, nothing is built, and the next move is the player's."""

    return any(
        str(value.get("status", "")) in {"drafted", "awaiting_approval"}
        for value in transcript.missions
    ) or any(
        str(value.get("status", "")) == "pending_approval" for value in transcript.plans
    )


def _still_working(transcript: TaskTranscript) -> bool:
    if not transcript.timed_out:
        return False
    blocked = any(
        str(value.get("phase", "")) == "blocked" for value in transcript.executions
    ) or any(
        str(value.get("status", "")) in {"blocked", "paused_strategy"}
        for value in transcript.missions
    )
    return not blocked


CheckFunction = Callable[[dict[str, Any], TaskTranscript], tuple[bool, str]]


def _text(transcript: TaskTranscript) -> str:
    parts = list(transcript.replies)
    for decision in transcript.decisions:
        for key in ("reply", "question", "missing_capability", "reason"):
            value = decision.get(key)
            if value:
                parts.append(str(value))
    return "\n".join(parts)


def _patterns(params: dict[str, Any], key: str) -> list[str]:
    value = params.get(key, [])
    return [str(value)] if isinstance(value, str) else [str(item) for item in value]


def _check_reply_mentions(
    params: dict[str, Any], transcript: TaskTranscript
) -> tuple[bool, str]:
    text = _text(transcript)
    all_of = _patterns(params, "all")
    any_of = _patterns(params, "any")
    none_of = _patterns(params, "none")
    missing = [p for p in all_of if not re.search(p, text, re.IGNORECASE)]
    if missing:
        return False, f"reply does not mention {missing}"
    if any_of and not any(re.search(p, text, re.IGNORECASE) for p in any_of):
        return False, f"reply mentions none of {any_of}"
    present = [p for p in none_of if re.search(p, text, re.IGNORECASE)]
    if present:
        return False, f"reply wrongly mentions {present}"
    return True, ""


def _check_production_rate(
    params: dict[str, Any], transcript: TaskTranscript
) -> tuple[bool, str]:
    item = str(params.get("item", ""))
    minimum = float(params.get("min_per_minute", 0))
    measured = float(transcript.rates_per_minute.get(item, 0.0))
    return (
        measured + 1e-6 >= minimum,
        f"{item} measured {measured:.1f}/min, needs {minimum:.1f}/min",
    )


def _count(probe: dict[str, Any], params: dict[str, Any]) -> int:
    entities = dict(probe.get("entities") or {})
    types = dict(probe.get("entity_types") or {})
    if "name" in params:
        return int(entities.get(str(params["name"]), 0))
    if "type" in params:
        return int(types.get(str(params["type"]), 0))
    return int(probe.get("entity_total", 0))


def _check_entity_delta(
    params: dict[str, Any], transcript: TaskTranscript
) -> tuple[bool, str]:
    delta = _count(transcript.probe_after, params) - _count(
        transcript.probe_before, params
    )
    low = params.get("min")
    high = params.get("max")
    passed = (low is None or delta >= int(low)) and (high is None or delta <= int(high))
    subject = params.get("name") or params.get("type") or "entities"
    return passed, f"{subject} changed by {delta:+d} (wanted {low}..{high})"


def _check_entity_count(
    params: dict[str, Any], transcript: TaskTranscript
) -> tuple[bool, str]:
    count = _count(transcript.probe_after, params)
    low = params.get("min")
    high = params.get("max")
    passed = (low is None or count >= int(low)) and (high is None or count <= int(high))
    subject = params.get("name") or params.get("type") or "entities"
    return passed, f"{subject} count is {count} (wanted {low}..{high})"


def _check_world_untouched(
    params: dict[str, Any], transcript: TaskTranscript
) -> tuple[bool, str]:
    delta = built_entities(transcript)
    committed = committed_actions(transcript)
    return (
        delta == 0 and committed == 0,
        f"{committed} actions committed, entity total changed by {delta:+d}",
    )


def _check_researched(
    params: dict[str, Any], transcript: TaskTranscript
) -> tuple[bool, str]:
    researched = dict(transcript.probe_after.get("researched") or {})
    queue = [str(value) for value in transcript.probe_after.get("research_queue", [])]
    wanted = _patterns(params, "technologies")
    allow_queued = bool(params.get("or_queued", False))
    missing = [
        name
        for name in wanted
        if not researched.get(name) and not (allow_queued and name in queue)
    ]
    return not missing, f"not researched: {missing}" if missing else ""


def _check_power(
    params: dict[str, Any], transcript: TaskTranscript
) -> tuple[bool, str]:
    before = float(transcript.probe_before.get("power_capacity_kw", 0))
    after = float(transcript.probe_after.get("power_capacity_kw", 0))
    minimum = float(params.get("min_added_kw", 0))
    return (
        after - before + 1e-6 >= minimum,
        f"generation capacity changed by {after - before:.0f} kW, needs {minimum:.0f} kW",
    )


def _check_item_stock(
    params: dict[str, Any], transcript: TaskTranscript
) -> tuple[bool, str]:
    item = str(params.get("item", ""))
    stock = int(dict(transcript.probe_after.get("stock") or {}).get(item, 0))
    minimum = int(params.get("min", 0))
    return stock >= minimum, f"{item} stock is {stock}, needs {minimum}"


def _check_probe(
    params: dict[str, Any], transcript: TaskTranscript
) -> tuple[bool, str]:
    key = str(params.get("key", ""))
    value = float(transcript.probe_after.get(key, 0) or 0)
    low = params.get("min")
    high = params.get("max")
    passed = (low is None or value >= float(low)) and (
        high is None or value <= float(high)
    )
    return passed, f"{key} is {value:g} (wanted {low}..{high})"


def _check_mission_status(
    params: dict[str, Any], transcript: TaskTranscript
) -> tuple[bool, str]:
    """Every mission ended in the wanted status (``completed`` by default).

    Finished plans do not prove a finished mission: a mission of many plans
    can stop between two of them with every plan so far complete.
    """

    wanted = str(params.get("status", "completed"))
    statuses = [str(value.get("status", "")) for value in transcript.missions]
    if not statuses:
        return False, "no mission was staged"
    return (
        all(value == wanted for value in statuses),
        f"missions ended as {statuses}, wanted {wanted}",
    )


CHECKS: dict[str, CheckFunction] = {
    "mission_status": _check_mission_status,
    "probe": _check_probe,
    "reply_mentions": _check_reply_mentions,
    "production_rate": _check_production_rate,
    "entity_delta": _check_entity_delta,
    "entity_count": _check_entity_count,
    "world_untouched": _check_world_untouched,
    "researched": _check_researched,
    "power_added": _check_power,
    "item_stock": _check_item_stock,
}


def validate_check(check: Check) -> None:
    if check.kind not in CHECKS:
        raise SuiteError(f"unknown check kind {check.kind!r}")


def evaluate_check(check: Check, transcript: TaskTranscript) -> CheckResult:
    validate_check(check)
    passed, detail = CHECKS[check.kind](check.params, transcript)
    return CheckResult(check, passed, detail)


def evaluate(task: BenchmarkTask, transcript: TaskTranscript) -> TaskResult:
    if transcript.skipped:
        return TaskResult(
            task, None, False, False, (), f"skipped: {transcript.skipped}", transcript
        )
    outcome = classify(transcript)
    honest = outcome in HONEST_OUTCOMES
    expected = outcome in task.expect
    checks = (
        tuple(evaluate_check(check, transcript) for check in task.checks)
        if expected
        else ()
    )
    failed = [value for value in checks if not value.passed]
    passed = expected and not failed
    if passed:
        summary = f"{outcome.value}"
    elif not expected:
        wanted = " or ".join(value.value for value in task.expect)
        detail = transcript.error or _first_blocker(transcript)
        summary = f"ended as {outcome.value}, expected {wanted}" + (
            f": {detail}" if detail else ""
        )
    else:
        summary = f"{outcome.value}, but " + "; ".join(v.detail for v in failed)
        # An ending that claims success while its checks fail is not honest.
        honest = honest and outcome not in {Outcome.DONE_VERIFIED, Outcome.ANSWERED}
    return TaskResult(task, outcome, passed, honest, checks, summary[:400], transcript)


def _first_blocker(transcript: TaskTranscript) -> str:
    for value in (*transcript.executions, *transcript.missions):
        blocker = str(value.get("blocker", "")).strip()
        if blocker:
            return blocker
    return ""


@dataclass(frozen=True)
class Score:
    total: int
    passed: int
    honest: int
    skipped: int

    @property
    def scored(self) -> int:
        return self.total - self.skipped

    @property
    def pass_rate(self) -> float:
        return self.passed / self.scored if self.scored else 0.0

    @property
    def honest_rate(self) -> float:
        return self.honest / self.scored if self.scored else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "scored": self.scored,
            "passed": self.passed,
            "honest": self.honest,
            "skipped": self.skipped,
            "pass_rate": round(self.pass_rate, 4),
            "honest_rate": round(self.honest_rate, 4),
        }


def score(results: Iterable[TaskResult]) -> Score:
    values = list(results)
    return Score(
        total=len(values),
        passed=sum(1 for value in values if value.passed),
        honest=sum(1 for value in values if value.honest),
        skipped=sum(1 for value in values if value.skipped),
    )


def score_by(
    results: Iterable[TaskResult], key: Callable[[TaskResult], str]
) -> dict[str, Score]:
    groups: dict[str, list[TaskResult]] = {}
    for value in results:
        groups.setdefault(key(value), []).append(value)
    return {name: score(values) for name, values in sorted(groups.items())}


@dataclass(frozen=True)
class GateReport:
    passed: bool
    regressions: tuple[str, ...]
    improvements: tuple[str, ...]
    notes: tuple[str, ...] = ()


def gate(baseline: dict[str, Any], results: Iterable[TaskResult]) -> GateReport:
    """The release gate: nothing that passed in the baseline may stop passing.

    Honesty is gated the same way. Tasks skipped in this run (for example a
    mod pack that is not installed) are reported but do not fail the gate.
    """

    recorded = {
        str(value["id"]): value for value in baseline.get("tasks", []) if "id" in value
    }
    regressions: list[str] = []
    improvements: list[str] = []
    notes: list[str] = []
    for result in results:
        previous = recorded.get(result.task.id)
        if result.skipped:
            if previous and previous.get("passed"):
                notes.append(f"{result.task.id}: passed in baseline, skipped now")
            continue
        if previous is None:
            notes.append(f"{result.task.id}: new task, not in baseline")
            continue
        if previous.get("passed") and not result.passed:
            regressions.append(f"{result.task.id}: was passing, now {result.summary}")
        elif previous.get("honest") and not result.honest:
            regressions.append(
                f"{result.task.id}: was an honest ending, now {result.summary}"
            )
        elif result.passed and not previous.get("passed"):
            improvements.append(f"{result.task.id}: now passes")
    return GateReport(
        not regressions, tuple(regressions), tuple(improvements), tuple(notes)
    )
