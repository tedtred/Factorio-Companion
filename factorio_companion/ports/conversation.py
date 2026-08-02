from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ConversationTurn:
    player_index: int
    role: str
    content: str


class ConversationPort(Protocol):
    def append(self, turn: ConversationTurn) -> None: ...

    def recent(self, player_index: int, limit: int) -> tuple[ConversationTurn, ...]: ...
