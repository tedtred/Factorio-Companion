from __future__ import annotations

from collections import defaultdict

from factorio_companion.ports.telemetry import CounterSample


class InMemoryTelemetryAdapter:
    def __init__(self) -> None:
        self._values: dict[tuple[str, tuple[tuple[str, str], ...]], float] = (
            defaultdict(float)
        )

    def increment(
        self,
        name: str,
        amount: float = 1,
        labels: tuple[tuple[str, str], ...] = (),
    ) -> None:
        self._values[(name, tuple(sorted(labels)))] += amount

    def observe(
        self,
        name: str,
        value: float,
        labels: tuple[tuple[str, str], ...] = (),
    ) -> None:
        self._values[(name, tuple(sorted(labels)))] = value

    def snapshot(self) -> tuple[CounterSample, ...]:
        return tuple(
            CounterSample(name=name, value=value, labels=labels)
            for (name, labels), value in sorted(self._values.items())
        )
