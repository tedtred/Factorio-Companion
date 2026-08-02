from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from factorio_companion.models import Position

from .enums import (
    RiskLevel,
)


@dataclass(frozen=True)
class ApprovalGrant:
    plan_id: str
    revision_hash: str
    player_index: int
    tick: int
    risk_level: RiskLevel


@dataclass(frozen=True)
class Reservation:
    id: str
    plan_id: str
    player_index: int
    surface: str
    area: dict[str, float]
    items: dict[str, int] = field(default_factory=dict)
    status: str = "active"


@dataclass(frozen=True)
class WorkerRecord:
    id: str
    owner_player: int
    force: str
    surface: str
    status: str = "idle"
    current_task: str = ""
    position: Position = field(default_factory=lambda: Position(0, 0))


@dataclass(frozen=True)
class Alert:
    fingerprint: str
    kind: str
    severity: RiskLevel
    message: str
    player_index: int
    force: str
    surface: str
    tick: int
    data: dict[str, Any] = field(default_factory=dict)
