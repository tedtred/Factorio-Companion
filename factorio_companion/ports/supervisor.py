from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from factorio_companion.domain.mission import Mission
from factorio_companion.domain.world import WorldObservation


@dataclass(frozen=True, slots=True)
class PlayerOrder:
    text: str
    player_index: int
    force: str
    surface: str

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("player order text is required")


class SupervisorPort(Protocol):
    def propose(
        self,
        order: PlayerOrder,
        observation: WorldObservation,
    ) -> Mission: ...
