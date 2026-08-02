from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DurableEvent:
    id: int
    kind: str
    tick: int
    player_index: int = 0
    player_name: str = ""
    force: str = "player"
    surface: str = "nauvis"
    text: str = ""
    mission_id: str = ""
    plan_id: str = ""
    execution_id: str = ""
    position_x: float = 0
    position_y: float = 0
    attributes: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.id <= 0 or not self.kind:
            raise ValueError("durable event identity and kind are required")
        names = tuple(name for name, _ in self.attributes)
        if len(names) != len(set(names)):
            raise ValueError("durable event attributes must be unique")


@dataclass(frozen=True, slots=True)
class EventPage:
    events: tuple[DurableEvent, ...]
    queued: int
