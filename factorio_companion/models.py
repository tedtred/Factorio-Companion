from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class PlanStatus(str, Enum):
    DRAFTED = "drafted"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    APPLIED = "applied"
    DENIED = "denied"
    BLOCKED = "blocked"


class Direction:
    NORTH = 0
    EAST = 4
    SOUTH = 8
    WEST = 12


@dataclass(frozen=True)
class Position:
    x: float
    y: float

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Position":
        if not data:
            return cls(0, 0)
        if isinstance(data, (list, tuple)):
            return cls(float(data[0]), float(data[1]))
        return cls(float(data.get("x", data.get(1, 0))), float(data.get("y", data.get(2, 0))))

    def offset(self, dx: float, dy: float) -> "Position":
        return Position(self.x + dx, self.y + dy)

    def to_dict(self) -> dict[str, float]:
        return {"x": self.x, "y": self.y}


@dataclass(frozen=True)
class BridgeEvent:
    id: int
    type: str
    tick: int
    payload: dict[str, Any]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BridgeEvent":
        payload = dict(data)
        event_id = int(payload.pop("id"))
        event_type = str(payload.pop("type"))
        tick = int(payload.pop("tick", 0))
        return cls(id=event_id, type=event_type, tick=tick, payload=payload)


@dataclass(frozen=True)
class PlayerSnapshot:
    index: int
    name: str
    force: str
    surface: str
    position: Position
    inventory: dict[str, int] = field(default_factory=dict)
    pollution: float = 0.0
    nearby_entities: dict[str, Any] = field(default_factory=dict)
    nearby_enemies: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlayerSnapshot":
        return cls(
            index=int(data["index"]),
            name=str(data["name"]),
            force=str(data.get("force", "player")),
            surface=str(data.get("surface", "nauvis")),
            position=Position.from_dict(data.get("position")),
            inventory=_inventory_from_dict(data.get("inventory") or {}),
            pollution=float(data.get("pollution", 0.0)),
            nearby_entities=dict(data.get("nearby_entities") or {}),
            nearby_enemies=dict(data.get("nearby_enemies") or {}),
        )


@dataclass(frozen=True)
class WorldSnapshot:
    tick: int
    players: list[PlayerSnapshot]
    forces: dict[str, dict[str, Any]] = field(default_factory=dict)
    surfaces: list[str] = field(default_factory=list)
    planets: list[str] = field(default_factory=list)
    paused: bool = False
    tasks: list[dict[str, Any]] = field(default_factory=list)
    supply_chests: dict[str, Any] = field(default_factory=dict)
    workers: dict[str, Any] = field(default_factory=dict)
    production: dict[str, Any] = field(default_factory=dict)
    fluids: dict[str, Any] = field(default_factory=dict)
    power: dict[str, Any] = field(default_factory=dict)
    logistics: dict[str, Any] = field(default_factory=dict)
    machine_status: dict[str, Any] = field(default_factory=dict)
    platforms: list[dict[str, Any]] = field(default_factory=list)
    input_endpoints: list[dict[str, Any]] = field(default_factory=list)
    fluid_endpoints: list[dict[str, Any]] = field(default_factory=list)
    site_context: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorldSnapshot":
        return cls(
            tick=int(data.get("tick", 0)),
            players=[PlayerSnapshot.from_dict(player) for player in data.get("players", [])],
            forces=dict(data.get("forces", {})),
            surfaces=[str(value) for value in data.get("surfaces", [])],
            planets=[str(value) for value in data.get("planets", [])],
            paused=bool(data.get("paused", False)),
            tasks=[dict(value) for value in data.get("tasks", [])],
            supply_chests=dict(data.get("supply_chests") or {}),
            workers=dict(data.get("workers") or {}),
            production=dict(data.get("production") or {}),
            fluids=dict(data.get("fluids") or {}),
            power=dict(data.get("power") or {}),
            logistics=dict(data.get("logistics") or {}),
            machine_status=dict(data.get("machine_status") or {}),
            platforms=[dict(value) for value in data.get("platforms", [])],
            input_endpoints=[dict(value) for value in data.get("input_endpoints", [])],
            fluid_endpoints=[
                dict(value) for value in data.get("fluid_endpoints", [])
            ],
            site_context=dict(data.get("site_context") or {}),
        )

    def player_for_event(self, event: BridgeEvent) -> PlayerSnapshot | None:
        player_index = event.payload.get("player_index")
        for player in self.players:
            if player.index == player_index:
                return player
        return self.players[0] if self.players else None

    def researched_technologies(self, force: str) -> set[str]:
        data = self.forces.get(force, {})
        return {str(value) for value in data.get("researched_technologies", [])}


@dataclass(frozen=True)
class BuildIntent:
    goal: str
    title: str
    rationale: str


@dataclass(frozen=True)
class EntityGhost:
    name: str
    position: Position
    direction: int = Direction.NORTH
    role: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "position": self.position.to_dict(),
            "direction": self.direction,
            "role": self.role,
        }


@dataclass(frozen=True)
class TileGhost:
    name: str
    position: Position

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "position": self.position.to_dict()}


@dataclass(frozen=True)
class MapTag:
    text: str
    position: Position
    icon: dict[str, str] = field(default_factory=lambda: {"type": "virtual", "name": "signal-info"})

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "position": self.position.to_dict(), "icon": self.icon}


@dataclass(frozen=True)
class MissingItem:
    name: str
    count: int

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "count": self.count}


@dataclass(frozen=True)
class BuildPlan:
    id: str
    title: str
    summary: str
    target_player: int
    force: str
    surface: str
    anchor: Position
    entity_ghosts: list[EntityGhost]
    tile_ghosts: list[TileGhost] = field(default_factory=list)
    tags: list[MapTag] = field(default_factory=list)
    missing_items: list[MissingItem] = field(default_factory=list)
    prerequisites: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    required_player_actions: list[str] = field(default_factory=list)
    status: PlanStatus = PlanStatus.DRAFTED

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "target_player": self.target_player,
            "force": self.force,
            "surface": self.surface,
            "anchor": self.anchor.to_dict(),
            "entity_ghosts": [ghost.to_dict() for ghost in self.entity_ghosts],
            "tile_ghosts": [ghost.to_dict() for ghost in self.tile_ghosts],
            "tags": [tag.to_dict() for tag in self.tags],
            "missing_items": [item.to_dict() for item in self.missing_items],
            "prerequisites": list(self.prerequisites),
            "risks": list(self.risks),
            "required_player_actions": list(self.required_player_actions),
            "status": self.status.value,
        }


def _inventory_from_dict(data: dict[str, Any]) -> dict[str, int]:
    inventory: dict[str, int] = {}
    for name, value in data.items():
        if isinstance(value, dict) and "name" in value:
            item_name = str(value["name"])
            inventory[item_name] = inventory.get(item_name, 0) + int(value.get("count", 0))
        else:
            inventory[str(name)] = int(value)
    return inventory
