from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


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
    def from_dict(cls, data: object | None) -> Position:
        if not data:
            return cls(0, 0)
        if isinstance(data, (list, tuple)):
            return cls(float(data[0]), float(data[1]))
        if not isinstance(data, Mapping):
            raise TypeError("position must be a dictionary or coordinate pair")
        x_value = data.get("x", data.get(1, 0))
        y_value = data.get("y", data.get(2, 0))
        return cls(
            float(0 if x_value is None else x_value),
            float(0 if y_value is None else y_value),
        )

    def offset(self, dx: float, dy: float) -> Position:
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
    def from_dict(cls, data: dict[str, Any]) -> BridgeEvent:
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
    def from_dict(cls, data: dict[str, Any]) -> PlayerSnapshot:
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
    executions: list[dict[str, Any]] = field(default_factory=list)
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
    def from_dict(cls, data: dict[str, Any]) -> WorldSnapshot:
        return cls(
            tick=int(data.get("tick", 0)),
            players=[PlayerSnapshot.from_dict(player) for player in data.get("players", [])],
            forces=dict(data.get("forces", {})),
            surfaces=[str(value) for value in data.get("surfaces", [])],
            planets=[str(value) for value in data.get("planets", [])],
            paused=bool(data.get("paused", False)),
            executions=[dict(value) for value in data.get("executions", [])],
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


def _inventory_from_dict(data: dict[str, Any]) -> dict[str, int]:
    inventory: dict[str, int] = {}
    for name, value in data.items():
        if isinstance(value, dict) and "name" in value:
            item_name = str(value["name"])
            inventory[item_name] = inventory.get(item_name, 0) + int(value.get("count", 0))
        else:
            inventory[str(name)] = int(value)
    return inventory
