"""Rendering benchmark results as JSON and Markdown."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .model import TaskResult
from .scoring import GateReport, Score, score, score_by


def results_document(
    suite: str,
    results: Sequence[TaskResult],
    *,
    reasoner: str,
    image: str,
    include_transcripts: bool = True,
) -> dict[str, Any]:
    tasks = []
    for result in results:
        value = result.to_dict()
        if not include_transcripts:
            transcript = value.pop("transcript")
            value["wall_seconds"] = transcript["wall_seconds"]
            value["model_calls"] = transcript["model_calls"]
            value["input_tokens"] = transcript["input_tokens"]
            value["output_tokens"] = transcript["output_tokens"]
            value.pop("checks", None)
        tasks.append(value)
    return {
        "suite": suite,
        "reasoner": reasoner,
        "image": image,
        "score": score(results).to_dict(),
        "by_family": {
            name: value.to_dict()
            for name, value in score_by(results, lambda r: r.task.family).items()
        },
        "by_pack": {
            name: value.to_dict()
            for name, value in score_by(results, lambda r: r.task.pack).items()
        },
        "tasks": tasks,
    }


def _row(name: str, value: Score) -> str:
    return (
        f"| {name} | {value.passed}/{value.scored} | "
        f"{value.honest}/{value.scored} | {value.skipped} |"
    )


def markdown(
    suite: str,
    results: Sequence[TaskResult],
    *,
    reasoner: str,
    image: str,
    gate: GateReport | None = None,
) -> str:
    total = score(results)
    lines = [
        f"# Task benchmark {suite}",
        "",
        f"Reasoner `{reasoner}` on `{image}`.",
        "",
        f"**Passed {total.passed} of {total.scored} scored tasks "
        f"({total.pass_rate:.0%}).** "
        f"{total.honest} of {total.scored} ended honestly "
        f"({total.honest_rate:.0%}): done and verified, answered, a clarifying "
        "question, or a precise refusal. "
        + (f"{total.skipped} skipped." if total.skipped else ""),
        "",
        "A task passes when the request ends the way a competent companion "
        "would end it and every machine check holds. An ending is honest when "
        "the player is not left with silence, a half-built factory, stalled "
        "work, or a wrong claim of success.",
        "",
        "## By family",
        "",
        "| Family | Passed | Honest | Skipped |",
        "| --- | --- | --- | --- |",
    ]
    for name, value in score_by(results, lambda r: r.task.family).items():
        lines.append(_row(name, value))
    lines += [
        "",
        "## By mod pack",
        "",
        "| Pack | Passed | Honest | Skipped |",
        "| --- | --- | --- | --- |",
    ]
    for name, value in score_by(results, lambda r: r.task.pack).items():
        lines.append(_row(name, value))
    lines += [
        "",
        "## Tasks",
        "",
        "| Task | Request | Result | Detail | Seconds |",
        "| --- | --- | --- | --- | --- |",
    ]
    for result in results:
        mark = "skipped" if result.skipped else "pass" if result.passed else "FAIL"
        detail = result.summary.replace("|", "/").replace("\n", " ")
        lines.append(
            f"| `{result.task.id}` | {result.task.request} | {mark} | "
            f"{detail} | {result.transcript.wall_seconds:.0f} |"
        )
    if gate is not None:
        lines += ["", "## Release gate", ""]
        lines.append("Gate passed." if gate.passed else "**Gate failed.**")
        for title, values in (
            ("Regressions", gate.regressions),
            ("Improvements", gate.improvements),
            ("Notes", gate.notes),
        ):
            if values:
                lines += ["", f"{title}:", ""]
                lines += [f"- {value}" for value in values]
    return "\n".join(lines) + "\n"
