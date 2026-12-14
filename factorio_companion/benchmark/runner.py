"""Runs a set of benchmark tasks through a driver and scores them."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Protocol

from .model import BenchmarkTask, TaskResult, TaskTranscript
from .scoring import evaluate


class Driver(Protocol):
    def run(self, task: BenchmarkTask) -> TaskTranscript: ...


class ScriptedDriver:
    """Replays recorded transcripts. Used by tests and to re-score old runs."""

    def __init__(self, transcripts: dict[str, TaskTranscript]) -> None:
        self._transcripts = transcripts

    def run(self, task: BenchmarkTask) -> TaskTranscript:
        transcript = self._transcripts.get(task.id)
        if transcript is None:
            return TaskTranscript(task.id, skipped="no recorded transcript")
        return transcript


def run_tasks(
    tasks: Sequence[BenchmarkTask],
    driver_for: Callable[[int], Driver],
    *,
    jobs: int = 1,
    on_result: Callable[[TaskResult], None] | None = None,
) -> list[TaskResult]:
    """Run tasks on ``jobs`` workers; ``driver_for(n)`` builds worker n's driver."""

    jobs = max(1, min(jobs, len(tasks) or 1))
    drivers = [driver_for(index) for index in range(jobs)]

    def run_slice(index: int) -> list[tuple[int, TaskResult]]:
        output = []
        for position in range(index, len(tasks), jobs):
            task = tasks[position]
            try:
                transcript = drivers[index].run(task)
            except Exception as exc:  # a driver crash is a task error
                transcript = TaskTranscript(task.id, error=f"driver crashed: {exc}")
            result = evaluate(task, transcript)
            if on_result is not None:
                on_result(result)
            output.append((position, result))
        return output

    if jobs == 1:
        pairs = run_slice(0)
    else:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            pairs = [pair for part in pool.map(run_slice, range(jobs)) for pair in part]
    return [result for _, result in sorted(pairs, key=lambda pair: pair[0])]
