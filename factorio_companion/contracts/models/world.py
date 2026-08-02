from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from factorio_companion.models import Direction, Position

from .enums import (
    RiskLevel,
)


@dataclass(frozen=True)
class GoalSpec:
    id: str
    text: str
    title: str
    player_index: int
    force: str
    surface: str
    created_event_id: int = 0
    target_item: str = ""
    target_rate: float = 0.0
    rate_unit: str = "per_minute"
    constraints: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GoalSpec:
        return cls(
            id=str(data.get("id", "")),
            text=str(data.get("text", "")),
            title=str(data.get("title", "")),
            player_index=int(data.get("player_index", 0)),
            force=str(data.get("force", "player")),
            surface=str(data.get("surface", "nauvis")),
            created_event_id=int(data.get("created_event_id", 0)),
            target_item=str(data.get("target_item", "")),
            target_rate=float(data.get("target_rate", 0.0)),
            rate_unit=str(data.get("rate_unit", "per_minute")),
            constraints=dict(data.get("constraints") or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "title": self.title,
            "player_index": self.player_index,
            "force": self.force,
            "surface": self.surface,
            "created_event_id": self.created_event_id,
            "target_item": self.target_item,
            "target_rate": float(self.target_rate),
            "rate_unit": self.rate_unit,
            "constraints": dict(self.constraints),
        }


@dataclass(frozen=True)
class Observation:
    category: str
    tick: int
    force: str
    surface: str
    data: dict[str, Any]
    player_index: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Observation:
        return cls(
            category=str(data.get("category", "overview")),
            tick=int(data.get("tick", 0)),
            force=str(data.get("force", "player")),
            surface=str(data.get("surface", "nauvis")),
            data=dict(data.get("data") or {}),
            player_index=int(data.get("player_index", 0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "tick": self.tick,
            "force": self.force,
            "surface": self.surface,
            "player_index": self.player_index,
            "data": dict(self.data),
        }


@dataclass(frozen=True)
class InputEndpoint:
    id: str
    item: str
    rate_per_minute: float
    unit_number: int
    position: Position
    direction: int
    force: str
    surface: str
    owner_player: int
    allocated_rate_per_minute: float = 0.0
    available_rate_per_minute: float = -1.0
    egress_direction: int | None = None
    egress_inserter_position: Position | None = None
    egress_belt_position: Position | None = None
    egress_available: bool | None = None
    source_mode: str = ""
    source_entity: str = ""
    source_position: Position | None = None
    source_direction: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> InputEndpoint:
        return cls(
            id=str(data.get("id", "")),
            item=str(data.get("item", "")),
            rate_per_minute=float(data.get("rate_per_minute", 0)),
            unit_number=int(data.get("unit_number", 0)),
            position=Position.from_dict(data.get("position")),
            direction=int(data.get("direction", Direction.EAST)),
            force=str(data.get("force", "player")),
            surface=str(data.get("surface", "nauvis")),
            owner_player=int(data.get("owner_player", 0)),
            allocated_rate_per_minute=float(data.get("allocated_rate_per_minute", 0)),
            available_rate_per_minute=float(data.get("available_rate_per_minute", -1)),
            egress_direction=(
                int(data["egress_direction"])
                if data.get("egress_direction") is not None
                else None
            ),
            egress_inserter_position=(
                Position.from_dict(data.get("egress_inserter_position"))
                if data.get("egress_inserter_position") is not None
                else None
            ),
            egress_belt_position=(
                Position.from_dict(data.get("egress_belt_position"))
                if data.get("egress_belt_position") is not None
                else None
            ),
            egress_available=(
                bool(data["egress_available"])
                if data.get("egress_available") is not None
                else None
            ),
            source_mode=str(data.get("source_mode", "")),
            source_entity=str(data.get("source_entity", "")),
            source_position=(
                Position.from_dict(data.get("source_position"))
                if data.get("source_position") is not None
                else None
            ),
            source_direction=(
                int(data["source_direction"])
                if data.get("source_direction") is not None
                else None
            ),
        )

    @property
    def available_rate(self) -> float:
        if self.egress_available is False:
            return 0.0
        capacity = min(120.0, max(0.0, self.rate_per_minute))
        if self.available_rate_per_minute < 0:
            return capacity
        return min(capacity, max(0.0, self.available_rate_per_minute))

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "item": self.item,
            "rate_per_minute": float(self.rate_per_minute),
            "unit_number": self.unit_number,
            "position": self.position.to_dict(),
            "direction": self.direction,
            "force": self.force,
            "surface": self.surface,
            "owner_player": self.owner_player,
        }
        if self.egress_direction is not None:
            data["egress_direction"] = self.egress_direction
        if self.egress_inserter_position is not None:
            data["egress_inserter_position"] = self.egress_inserter_position.to_dict()
        if self.egress_belt_position is not None:
            data["egress_belt_position"] = self.egress_belt_position.to_dict()
        if self.source_mode:
            data["source_mode"] = self.source_mode
        if self.source_entity:
            data["source_entity"] = self.source_entity
        if self.source_position is not None:
            data["source_position"] = self.source_position.to_dict()
        if self.source_direction is not None:
            data["source_direction"] = self.source_direction
        return data


@dataclass(frozen=True)
class FluidEndpoint:
    id: str
    fluid: str
    rate_per_minute: float
    unit_number: int
    position: Position
    direction: int
    force: str
    surface: str
    owner_player: int
    fluidbox_index: int = 1
    connection_position: Position | None = None
    connection_direction: int | None = None
    minimum_temperature: float | None = None
    maximum_temperature: float | None = None
    allocated_rate_per_minute: float = 0.0
    available_rate_per_minute: float = -1.0
    entity_name: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FluidEndpoint:
        return cls(
            id=str(data.get("id", "")),
            fluid=str(data.get("fluid", "")),
            rate_per_minute=float(data.get("rate_per_minute", 0)),
            unit_number=int(data.get("unit_number", 0)),
            position=Position.from_dict(data.get("position")),
            direction=int(data.get("direction", Direction.EAST)),
            force=str(data.get("force", "player")),
            surface=str(data.get("surface", "nauvis")),
            owner_player=int(data.get("owner_player", 0)),
            fluidbox_index=max(1, int(data.get("fluidbox_index", 1))),
            connection_position=(
                Position.from_dict(data.get("connection_position"))
                if data.get("connection_position") is not None
                else None
            ),
            connection_direction=(
                int(data["connection_direction"])
                if data.get("connection_direction") is not None
                else None
            ),
            minimum_temperature=(
                float(data["minimum_temperature"])
                if data.get("minimum_temperature") is not None
                else None
            ),
            maximum_temperature=(
                float(data["maximum_temperature"])
                if data.get("maximum_temperature") is not None
                else None
            ),
            allocated_rate_per_minute=float(data.get("allocated_rate_per_minute", 0)),
            available_rate_per_minute=float(data.get("available_rate_per_minute", -1)),
            entity_name=str(data.get("entity_name") or data.get("name") or ""),
        )

    @property
    def available_rate(self) -> float:
        capacity = max(0.0, self.rate_per_minute)
        if self.available_rate_per_minute < 0:
            return capacity
        return min(capacity, max(0.0, self.available_rate_per_minute))

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "fluid": self.fluid,
            "rate_per_minute": float(self.rate_per_minute),
            "unit_number": self.unit_number,
            "position": self.position.to_dict(),
            "direction": self.direction,
            "force": self.force,
            "surface": self.surface,
            "owner_player": self.owner_player,
            "fluidbox_index": self.fluidbox_index,
        }
        if self.entity_name:
            data["entity_name"] = self.entity_name
        if self.connection_position is not None:
            data["connection_position"] = self.connection_position.to_dict()
        if self.connection_direction is not None:
            data["connection_direction"] = self.connection_direction
        if self.minimum_temperature is not None:
            data["minimum_temperature"] = float(self.minimum_temperature)
        if self.maximum_temperature is not None:
            data["maximum_temperature"] = float(self.maximum_temperature)
        return data


@dataclass(frozen=True)
class MaterialSource:
    id: str
    material_kind: str
    material_name: str
    rate_per_minute: float
    unit_number: int
    position: Position
    force: str
    surface: str
    owner_player: int
    connection_position: Position | None = None
    connection_direction: int | None = None
    minimum_temperature: float | None = None
    maximum_temperature: float | None = None
    entity_name: str = ""

    @classmethod
    def from_item_endpoint(cls, endpoint: InputEndpoint) -> MaterialSource:
        return cls(
            endpoint.id,
            "item",
            endpoint.item,
            endpoint.available_rate,
            endpoint.unit_number,
            endpoint.position,
            endpoint.force,
            endpoint.surface,
            endpoint.owner_player,
            endpoint.egress_belt_position,
            endpoint.egress_direction,
        )

    @classmethod
    def from_fluid_endpoint(cls, endpoint: FluidEndpoint) -> MaterialSource:
        return cls(
            endpoint.id,
            "fluid",
            endpoint.fluid,
            endpoint.available_rate,
            endpoint.unit_number,
            endpoint.position,
            endpoint.force,
            endpoint.surface,
            endpoint.owner_player,
            endpoint.connection_position,
            endpoint.connection_direction,
            endpoint.minimum_temperature,
            endpoint.maximum_temperature,
            endpoint.entity_name,
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "material_kind": self.material_kind,
            "material_name": self.material_name,
            "rate_per_minute": float(self.rate_per_minute),
            "unit_number": self.unit_number,
            "position": self.position.to_dict(),
            "force": self.force,
            "surface": self.surface,
            "owner_player": self.owner_player,
        }
        if self.connection_position is not None:
            data["connection_position"] = self.connection_position.to_dict()
        if self.connection_direction is not None:
            data["connection_direction"] = self.connection_direction
        if self.minimum_temperature is not None:
            data["minimum_temperature"] = float(self.minimum_temperature)
        if self.maximum_temperature is not None:
            data["maximum_temperature"] = float(self.maximum_temperature)
        if self.entity_name:
            data["entity_name"] = self.entity_name
        return data


@dataclass(frozen=True)
class RiskAssessment:
    level: RiskLevel = RiskLevel.LOW
    reasons: tuple[str, ...] = ()
    requires_reapproval: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> RiskAssessment:
        data = data or {}
        return cls(
            level=RiskLevel(str(data.get("level", RiskLevel.LOW.value))),
            reasons=tuple(str(value) for value in data.get("reasons", [])),
            requires_reapproval=bool(data.get("requires_reapproval", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level.value,
            "reasons": list(self.reasons),
            "requires_reapproval": self.requires_reapproval,
        }
