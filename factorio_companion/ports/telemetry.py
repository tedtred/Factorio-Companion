from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class CounterSample:
    name: str
    value: float
    labels: tuple[tuple[str, str], ...] = ()


class TelemetryPort(Protocol):
    def increment(
        self,
        name: str,
        amount: float = 1,
        labels: tuple[tuple[str, str], ...] = (),
    ) -> None: ...

    def observe(
        self,
        name: str,
        value: float,
        labels: tuple[tuple[str, str], ...] = (),
    ) -> None: ...

    def snapshot(self) -> tuple[CounterSample, ...]: ...
