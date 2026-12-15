"""Shared values for deterministic rail planning."""

from __future__ import annotations

from dataclasses import dataclass


class RailPlanningError(ValueError):
    """Raised when an approved rail topology cannot be compiled safely."""


class PatchTooSmall(RailPlanningError):
    """An ore patch has room for fewer drills than the quoted rate needs."""

    def __init__(self, item: str, needed: int, room: int) -> None:
        super().__init__(
            f"surveyed {item} patch cannot fit {needed} "
            f"non-overlapping electric mining drills (room for {room})"
        )
        self.item = item
        self.needed = needed
        self.room = room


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
