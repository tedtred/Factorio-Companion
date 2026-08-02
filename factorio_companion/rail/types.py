"""Shared values for deterministic rail planning."""

from __future__ import annotations

from dataclasses import dataclass


class RailPlanningError(ValueError):
    """Raised when an approved rail topology cannot be compiled safely."""


@dataclass(frozen=True)
class RailServiceGeometry:
    service_id: str
    item: str
    target_rate: float
    minimum_rate: float
    line_x: int
    loading_stop_y: int
    unloading_stop_y: int
    loading_station: str
    unloading_station: str

    @property
    def loading_cargo_y(self) -> float:
        return self.loading_stop_y + 10

    @property
    def unloading_cargo_y(self) -> float:
        return self.unloading_stop_y - 10
