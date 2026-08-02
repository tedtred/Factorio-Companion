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
    order_id: int = 0
    player_name: str = ""
    position_x: float = 0
    position_y: float = 0

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("player order text is required")


@dataclass(frozen=True, slots=True)
class SupervisionResult:
    reply: str
    mission: Mission | None = None

    def __post_init__(self) -> None:
        if not self.reply.strip():
            raise ValueError("supervisor reply is required")


class SupervisorPort(Protocol):
    def interpret(
        self,
        order: PlayerOrder,
        observation: WorldObservation,
    ) -> SupervisionResult: ...
