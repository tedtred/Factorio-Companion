from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .models import Direction, Position


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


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
    def from_dict(cls, data: dict[str, Any]) -> "GoalSpec":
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
    def from_dict(cls, data: dict[str, Any]) -> "Observation":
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
    def from_dict(cls, data: dict[str, Any]) -> "InputEndpoint":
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
            allocated_rate_per_minute=float(
                data.get("allocated_rate_per_minute", 0)
            ),
            available_rate_per_minute=float(
                data.get("available_rate_per_minute", -1)
            ),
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
            data[
                "egress_inserter_position"
            ] = self.egress_inserter_position.to_dict()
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
    def from_dict(cls, data: dict[str, Any]) -> "FluidEndpoint":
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
            allocated_rate_per_minute=float(
                data.get("allocated_rate_per_minute", 0)
            ),
            available_rate_per_minute=float(
                data.get("available_rate_per_minute", -1)
            ),
            entity_name=str(
                data.get("entity_name")
                or data.get("name")
                or ""
            ),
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
    def from_item_endpoint(cls, endpoint: InputEndpoint) -> "MaterialSource":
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
    def from_fluid_endpoint(cls, endpoint: FluidEndpoint) -> "MaterialSource":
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
    def from_dict(cls, data: dict[str, Any] | None) -> "RiskAssessment":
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


class MissionStatus(str, Enum):
    DRAFTED = "drafted"
    AWAITING_APPROVAL = "awaiting_approval"
    ACTIVE = "active"
    PAUSED_STRATEGY = "paused_strategy"
    BLOCKED = "blocked"
    COMPLETE = "complete"
    CANCELLED = "cancelled"


class MissionStageStatus(str, Enum):
    PENDING = "pending"
    PLANNING = "planning"
    AWAITING_APPROVAL = "awaiting_approval"
    RESEARCHING = "researching"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    BLOCKED = "blocked"
    COMPLETE = "complete"
    CANCELLED = "cancelled"


class FactoryArchitecture(str, Enum):
    AUTO = "auto"
    HYBRID_RAIL = "hybrid-rail"
    RAIL_CITY_BLOCK = "rail-city-block"
    MAIN_BUS = "main-bus"


@dataclass(frozen=True)
class LegacyPrototypeMap:
    legacy_name: str
    current_name: str
    prototype_type: str
    mapping_kind: str = "exact"
    rationale: str = ""
    behavior_check: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LegacyPrototypeMap":
        return cls(
            legacy_name=str(data.get("legacy_name", "")),
            current_name=str(data.get("current_name", "")),
            prototype_type=str(data.get("prototype_type", "item")),
            mapping_kind=str(data.get("mapping_kind", "exact")),
            rationale=str(data.get("rationale", "")),
            behavior_check=str(data.get("behavior_check", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "legacy_name": self.legacy_name,
            "current_name": self.current_name,
            "prototype_type": self.prototype_type,
            "mapping_kind": self.mapping_kind,
        }
        if self.rationale:
            data["rationale"] = self.rationale
        if self.behavior_check:
            data["behavior_check"] = self.behavior_check
        return data


@dataclass(frozen=True)
class CatalogTarget:
    item: str
    target_kind: str
    catalog_id: str = ""
    stock_amount: int = 0
    target_rate_per_minute: float = 0.0
    minimum_rate_per_minute: float = 0.0
    stock_class: str = "general"
    behavior_check: str = ""
    permission_class: str = "construction"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CatalogTarget":
        return cls(
            item=str(data.get("item", "")),
            target_kind=str(data.get("target_kind", "stock")),
            catalog_id=str(data.get("catalog_id", "")),
            stock_amount=int(data.get("stock_amount", 0)),
            target_rate_per_minute=float(
                data.get("target_rate_per_minute", 0)
            ),
            minimum_rate_per_minute=float(
                data.get("minimum_rate_per_minute", 0)
            ),
            stock_class=str(data.get("stock_class", "general")),
            behavior_check=str(data.get("behavior_check", "")),
            permission_class=str(
                data.get("permission_class", "construction")
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "item": self.item,
            "target_kind": self.target_kind,
            "catalog_id": self.catalog_id,
            "stock_amount": self.stock_amount,
            "target_rate_per_minute": float(self.target_rate_per_minute),
            "minimum_rate_per_minute": float(
                self.minimum_rate_per_minute
            ),
            "stock_class": self.stock_class,
            "permission_class": self.permission_class,
        }
        if self.behavior_check:
            data["behavior_check"] = self.behavior_check
        return data


@dataclass(frozen=True)
class CatalogEntry:
    legacy_name: str
    current_name: str
    recipe: str
    product_amount: float = 1.0
    technologies: tuple[str, ...] = ()
    item_group: str = ""
    mechanic_family: str = "fixed-recipe"
    stock_class: str = "general"
    stack_size: int = 1
    military: bool = False
    mapping_kind: str = "exact"
    behavior_check: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CatalogEntry":
        return cls(
            legacy_name=str(
                data.get("legacy_name") or data.get("name") or ""
            ),
            current_name=str(
                data.get("current_name")
                or data.get("legacy_name")
                or data.get("name")
                or ""
            ),
            recipe=str(data.get("recipe", "")),
            product_amount=float(data.get("product_amount", 1)),
            technologies=tuple(
                str(value) for value in data.get("technologies", [])
            ),
            item_group=str(data.get("item_group", "")),
            mechanic_family=str(
                data.get("mechanic_family", "fixed-recipe")
            ),
            stock_class=str(data.get("stock_class", "general")),
            stack_size=max(1, int(data.get("stack_size", 1))),
            military=bool(data.get("military", False)),
            mapping_kind=str(data.get("mapping_kind", "exact")),
            behavior_check=str(data.get("behavior_check", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "legacy_name": self.legacy_name,
            "current_name": self.current_name,
            "recipe": self.recipe,
            "product_amount": float(self.product_amount),
            "technologies": list(self.technologies),
            "item_group": self.item_group,
            "mechanic_family": self.mechanic_family,
            "stock_class": self.stock_class,
            "stack_size": self.stack_size,
            "military": self.military,
            "mapping_kind": self.mapping_kind,
        }
        if self.behavior_check:
            data["behavior_check"] = self.behavior_check
        return data


@dataclass(frozen=True)
class CatalogProfile:
    id: str
    source_game_version: str
    runtime_game_version: str
    difficulty: str
    entries: tuple[CatalogEntry, ...]
    item_mappings: tuple[LegacyPrototypeMap, ...] = ()
    technology_mappings: tuple[LegacyPrototypeMap, ...] = ()
    finite_technologies: tuple[str, ...] = ()
    legacy_technologies: tuple["TechnologySpec", ...] = ()
    excluded_prototypes: tuple[str, ...] = ()
    declared_hash: str = ""

    @property
    def manifest_hash(self) -> str:
        encoded = json.dumps(
            self._canonical_dict(),
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CatalogProfile":
        return cls(
            id=str(data.get("id", "")),
            source_game_version=str(
                data.get("source_game_version", "1.0.0")
            ),
            runtime_game_version=str(
                data.get("runtime_game_version", "2.0.77")
            ),
            difficulty=str(data.get("difficulty", "normal")),
            entries=tuple(
                CatalogEntry.from_dict(value)
                for value in data.get("entries", [])
            ),
            item_mappings=tuple(
                LegacyPrototypeMap.from_dict(value)
                for value in data.get("item_mappings", [])
            ),
            technology_mappings=tuple(
                LegacyPrototypeMap.from_dict(value)
                for value in data.get("technology_mappings", [])
            ),
            finite_technologies=tuple(
                str(value)
                for value in data.get("finite_technologies", [])
            ),
            legacy_technologies=tuple(
                TechnologySpec.from_dict(value)
                for value in data.get("legacy_technologies", [])
            ),
            excluded_prototypes=tuple(
                str(value)
                for value in data.get("excluded_prototypes", [])
            ),
            declared_hash=str(
                data.get("manifest_hash") or data.get("declared_hash") or ""
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            **self._canonical_dict(),
            "manifest_hash": self.manifest_hash,
        }

    def _canonical_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source_game_version": self.source_game_version,
            "runtime_game_version": self.runtime_game_version,
            "difficulty": self.difficulty,
            "entries": [entry.to_dict() for entry in self.entries],
            "item_mappings": [
                mapping.to_dict() for mapping in self.item_mappings
            ],
            "technology_mappings": [
                mapping.to_dict() for mapping in self.technology_mappings
            ],
            "finite_technologies": list(self.finite_technologies),
            "legacy_technologies": [
                technology.to_dict()
                for technology in self.legacy_technologies
            ],
            "excluded_prototypes": list(self.excluded_prototypes),
        }


@dataclass(frozen=True)
class CatalogLedger:
    mission_id: str
    profile_id: str
    profile_hash: str
    targets: tuple[CatalogTarget, ...]
    current_stock: dict[str, int] = field(default_factory=dict)
    produced_totals: dict[str, int] = field(default_factory=dict)
    behavior_checks: dict[str, bool] = field(default_factory=dict)
    researched_technologies: tuple[str, ...] = ()
    completed_items: tuple[str, ...] = ()
    launch_count: int = 0
    final_launch_tick: int = 0
    status: str = "pending"

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "CatalogLedger | None":
        if not data:
            return None
        return cls(
            mission_id=str(data.get("mission_id", "")),
            profile_id=str(data.get("profile_id", "")),
            profile_hash=str(data.get("profile_hash", "")),
            targets=tuple(
                CatalogTarget.from_dict(value)
                for value in data.get("targets", [])
            ),
            current_stock={
                str(name): int(value)
                for name, value in (data.get("current_stock") or {}).items()
            },
            produced_totals={
                str(name): int(value)
                for name, value in (
                    data.get("produced_totals") or {}
                ).items()
            },
            behavior_checks={
                str(name): bool(value)
                for name, value in (
                    data.get("behavior_checks") or {}
                ).items()
            },
            researched_technologies=tuple(
                str(value)
                for value in data.get("researched_technologies", [])
            ),
            completed_items=tuple(
                str(value) for value in data.get("completed_items", [])
            ),
            launch_count=int(data.get("launch_count", 0)),
            final_launch_tick=int(data.get("final_launch_tick", 0)),
            status=str(data.get("status", "pending")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mission_id": self.mission_id,
            "profile_id": self.profile_id,
            "profile_hash": self.profile_hash,
            "targets": [target.to_dict() for target in self.targets],
            "current_stock": dict(self.current_stock),
            "produced_totals": dict(self.produced_totals),
            "behavior_checks": dict(self.behavior_checks),
            "researched_technologies": list(
                self.researched_technologies
            ),
            "completed_items": list(self.completed_items),
            "launch_count": self.launch_count,
            "final_launch_tick": self.final_launch_tick,
            "status": self.status,
        }


@dataclass(frozen=True)
class ArchitectureQuote:
    architecture: FactoryArchitecture
    feasible: bool
    transport_cost: float
    footprint_tiles: float
    material_cost: int
    expansion_headroom: float
    power_kw: float = 0.0
    reasons: tuple[str, ...] = ()
    module_count: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ArchitectureQuote":
        return cls(
            architecture=FactoryArchitecture(
                str(data.get("architecture", FactoryArchitecture.AUTO.value))
            ),
            feasible=bool(data.get("feasible", False)),
            transport_cost=float(data.get("transport_cost", 0)),
            footprint_tiles=float(data.get("footprint_tiles", 0)),
            material_cost=int(data.get("material_cost", 0)),
            expansion_headroom=float(
                data.get("expansion_headroom", 0)
            ),
            power_kw=float(data.get("power_kw", 0)),
            reasons=tuple(
                str(value) for value in data.get("reasons", [])
            ),
            module_count=int(data.get("module_count", 0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "architecture": self.architecture.value,
            "feasible": self.feasible,
            "transport_cost": float(self.transport_cost),
            "footprint_tiles": float(self.footprint_tiles),
            "material_cost": self.material_cost,
            "expansion_headroom": float(self.expansion_headroom),
            "power_kw": float(self.power_kw),
            "reasons": list(self.reasons),
            "module_count": self.module_count,
        }


@dataclass(frozen=True)
class ModulePort:
    id: str
    side: str
    offset: int
    material_kind: str
    direction: str
    capacity_per_minute: float
    material_name: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ModulePort":
        return cls(
            id=str(data.get("id", "")),
            side=str(data.get("side", "north")),
            offset=int(data.get("offset", 0)),
            material_kind=str(data.get("material_kind", "item")),
            direction=str(data.get("direction", "input")),
            capacity_per_minute=float(
                data.get("capacity_per_minute", 0)
            ),
            material_name=str(data.get("material_name", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "side": self.side,
            "offset": self.offset,
            "material_kind": self.material_kind,
            "direction": self.direction,
            "capacity_per_minute": float(self.capacity_per_minute),
            "material_name": self.material_name,
        }


@dataclass(frozen=True)
class GeometryTemplateSpec:
    id: str
    version: int
    capability: str
    variant: str
    blueprint_string: str
    width: int
    height: int
    service_margin: int
    ports: tuple[dict[str, Any], ...]
    rotations: tuple[int, ...] = (0,)
    throughput_per_minute: float = 0.0
    requirements: dict[str, Any] = field(default_factory=dict)
    parameters: dict[str, Any] = field(default_factory=dict)
    entity_roles: dict[str, str] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        encoded = json.dumps(
            self.to_dict(),
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
    ) -> "GeometryTemplateSpec":
        return cls(
            id=str(data.get("id", "")),
            version=int(data.get("version", 1)),
            capability=str(data.get("capability", "")),
            variant=str(data.get("variant", "")),
            blueprint_string=str(data.get("blueprint_string", "")),
            width=max(1, int(data.get("width", 1))),
            height=max(1, int(data.get("height", 1))),
            service_margin=max(0, int(data.get("service_margin", 0))),
            ports=tuple(dict(value) for value in data.get("ports", [])),
            rotations=tuple(
                int(value) % 4 for value in data.get("rotations", [0])
            ),
            throughput_per_minute=float(
                data.get("throughput_per_minute", 0)
            ),
            requirements=dict(data.get("requirements") or {}),
            parameters=dict(data.get("parameters") or {}),
            entity_roles={
                str(name): str(value)
                for name, value in (
                    data.get("entity_roles") or {}
                ).items()
            },
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "capability": self.capability,
            "variant": self.variant,
            "blueprint_string": self.blueprint_string,
            "width": self.width,
            "height": self.height,
            "service_margin": self.service_margin,
            "ports": [dict(value) for value in self.ports],
            "rotations": list(self.rotations),
            "throughput_per_minute": float(
                self.throughput_per_minute
            ),
            "requirements": dict(self.requirements),
            "parameters": dict(self.parameters),
            "entity_roles": dict(self.entity_roles),
        }


@dataclass(frozen=True)
class GeometryTemplateInstance:
    id: str
    template_id: str
    template_version: int
    template_fingerprint: str
    block_id: str
    position: Position
    rotation: int
    port_bindings: dict[str, str] = field(default_factory=dict)
    bounds: dict[str, float] = field(default_factory=dict)

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
    ) -> "GeometryTemplateInstance":
        return cls(
            id=str(data.get("id", "")),
            template_id=str(data.get("template_id", "")),
            template_version=int(data.get("template_version", 1)),
            template_fingerprint=str(
                data.get("template_fingerprint", "")
            ),
            block_id=str(data.get("block_id", "")),
            position=Position.from_dict(data.get("position")),
            rotation=int(data.get("rotation", 0)) % 4,
            port_bindings={
                str(name): str(value)
                for name, value in (
                    data.get("port_bindings") or {}
                ).items()
            },
            bounds={
                str(name): float(value)
                for name, value in (data.get("bounds") or {}).items()
            },
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "template_id": self.template_id,
            "template_version": self.template_version,
            "template_fingerprint": self.template_fingerprint,
            "block_id": self.block_id,
            "position": {
                "x": float(self.position.x),
                "y": float(self.position.y),
            },
            "rotation": self.rotation,
            "port_bindings": dict(self.port_bindings),
            "bounds": {
                name: float(value)
                for name, value in self.bounds.items()
            },
        }


@dataclass(frozen=True)
class LayoutScore:
    area: float
    route_tiles: int
    underground_pairs: int
    pole_count: int
    material_count: int
    canonical_fingerprint: str

    @property
    def ordering_key(
        self,
    ) -> tuple[float, int, int, int, int, str]:
        return (
            float(self.area),
            self.route_tiles,
            self.underground_pairs,
            self.pole_count,
            self.material_count,
            self.canonical_fingerprint,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LayoutScore":
        return cls(
            area=float(data.get("area", 0)),
            route_tiles=int(data.get("route_tiles", 0)),
            underground_pairs=int(data.get("underground_pairs", 0)),
            pole_count=int(data.get("pole_count", 0)),
            material_count=int(data.get("material_count", 0)),
            canonical_fingerprint=str(
                data.get("canonical_fingerprint", "")
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "area": float(self.area),
            "route_tiles": self.route_tiles,
            "underground_pairs": self.underground_pairs,
            "pole_count": self.pole_count,
            "material_count": self.material_count,
            "canonical_fingerprint": self.canonical_fingerprint,
        }


@dataclass(frozen=True)
class LayoutContract:
    compiler_version: str
    template_manifest_hash: str
    blueprint_ir_fingerprint: str
    capability_fingerprint: str
    world_profile_fingerprint: str
    site_context_hash: str
    seed: int
    instances: tuple[GeometryTemplateInstance, ...]
    routes: tuple[dict[str, Any], ...]
    bounds: dict[str, float]
    production_core_bounds: dict[str, float]
    score: LayoutScore
    layout_schema: int = 1

    @property
    def fingerprint(self) -> str:
        encoded = json.dumps(
            self.to_dict(),
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any] | None,
    ) -> "LayoutContract | None":
        if not data:
            return None
        return cls(
            compiler_version=str(data.get("compiler_version", "")),
            template_manifest_hash=str(
                data.get("template_manifest_hash", "")
            ),
            blueprint_ir_fingerprint=str(
                data.get("blueprint_ir_fingerprint", "")
            ),
            capability_fingerprint=str(
                data.get("capability_fingerprint", "")
            ),
            world_profile_fingerprint=str(
                data.get("world_profile_fingerprint", "")
            ),
            site_context_hash=str(data.get("site_context_hash", "")),
            seed=int(data.get("seed", 0)),
            instances=tuple(
                GeometryTemplateInstance.from_dict(value)
                for value in data.get("instances", [])
            ),
            routes=tuple(dict(value) for value in data.get("routes", [])),
            bounds={
                str(name): float(value)
                for name, value in (data.get("bounds") or {}).items()
            },
            production_core_bounds={
                str(name): float(value)
                for name, value in (
                    data.get("production_core_bounds") or {}
                ).items()
            },
            score=LayoutScore.from_dict(
                dict(data.get("score") or {})
            ),
            layout_schema=int(data.get("layout_schema", 1)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "layout_schema": self.layout_schema,
            "compiler_version": self.compiler_version,
            "template_manifest_hash": self.template_manifest_hash,
            "blueprint_ir_fingerprint": self.blueprint_ir_fingerprint,
            "capability_fingerprint": self.capability_fingerprint,
            "world_profile_fingerprint": (
                self.world_profile_fingerprint
            ),
            "site_context_hash": self.site_context_hash,
            "seed": self.seed,
            "instances": [
                value.to_dict() for value in self.instances
            ],
            "routes": [dict(value) for value in self.routes],
            "bounds": {
                name: float(value)
                for name, value in self.bounds.items()
            },
            "production_core_bounds": {
                name: float(value)
                for name, value in self.production_core_bounds.items()
            },
            "score": self.score.to_dict(),
        }


@dataclass(frozen=True)
class ModuleTemplate:
    id: str
    version: int
    capability: str
    width: int
    height: int
    service_margin: int
    ports: tuple[ModulePort, ...]
    architectures: tuple[FactoryArchitecture, ...]
    expansion_cells: int = 0
    geometry_template_ids: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ModuleTemplate":
        return cls(
            id=str(data.get("id", "")),
            version=int(data.get("version", 1)),
            capability=str(data.get("capability", "")),
            width=int(data.get("width", 32)),
            height=int(data.get("height", 32)),
            service_margin=int(data.get("service_margin", 2)),
            ports=tuple(
                ModulePort.from_dict(value)
                for value in data.get("ports", [])
            ),
            architectures=tuple(
                FactoryArchitecture(str(value))
                for value in data.get("architectures", [])
            ),
            expansion_cells=int(data.get("expansion_cells", 0)),
            geometry_template_ids=tuple(
                str(value)
                for value in data.get("geometry_template_ids", [])
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "version": self.version,
            "capability": self.capability,
            "width": self.width,
            "height": self.height,
            "service_margin": self.service_margin,
            "ports": [port.to_dict() for port in self.ports],
            "architectures": [
                architecture.value for architecture in self.architectures
            ],
            "expansion_cells": self.expansion_cells,
        }
        if self.geometry_template_ids:
            data["geometry_template_ids"] = list(
                self.geometry_template_ids
            )
        return data


@dataclass(frozen=True)
class ModuleInstance:
    id: str
    template_id: str
    template_version: int
    mission_id: str
    stage_id: str
    position: Position
    rotation: int = 0
    port_bindings: dict[str, str] = field(default_factory=dict)
    status: str = "planned"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ModuleInstance":
        return cls(
            id=str(data.get("id", "")),
            template_id=str(data.get("template_id", "")),
            template_version=int(data.get("template_version", 1)),
            mission_id=str(data.get("mission_id", "")),
            stage_id=str(data.get("stage_id", "")),
            position=Position.from_dict(data.get("position")),
            rotation=int(data.get("rotation", 0)),
            port_bindings={
                str(name): str(value)
                for name, value in (
                    data.get("port_bindings") or {}
                ).items()
            },
            status=str(data.get("status", "planned")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "template_id": self.template_id,
            "template_version": self.template_version,
            "mission_id": self.mission_id,
            "stage_id": self.stage_id,
            "position": self.position.to_dict(),
            "rotation": self.rotation,
            "port_bindings": dict(self.port_bindings),
            "status": self.status,
        }


@dataclass(frozen=True)
class RailStopContract:
    id: str
    station_name: str
    role: str
    material_kind: str
    material_name: str
    target_rate_per_minute: float
    train_limit: int
    cargo_filter: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RailStopContract":
        return cls(
            id=str(data.get("id", "")),
            station_name=str(data.get("station_name", "")),
            role=str(data.get("role", "loading")),
            material_kind=str(data.get("material_kind", "item")),
            material_name=str(data.get("material_name", "")),
            target_rate_per_minute=float(
                data.get("target_rate_per_minute", 0)
            ),
            train_limit=max(1, int(data.get("train_limit", 1))),
            cargo_filter=str(data.get("cargo_filter", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "station_name": self.station_name,
            "role": self.role,
            "material_kind": self.material_kind,
            "material_name": self.material_name,
            "target_rate_per_minute": float(
                self.target_rate_per_minute
            ),
            "train_limit": self.train_limit,
            "cargo_filter": self.cargo_filter,
        }


@dataclass(frozen=True)
class RailService:
    id: str
    network_id: str
    material_kind: str
    material_name: str
    source_id: str
    target_id: str
    target_rate_per_minute: float
    minimum_rate_per_minute: float
    locomotives: int
    wagons: int
    train_count: int
    stops: tuple[RailStopContract, ...]
    status: str = "planned"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RailService":
        return cls(
            id=str(data.get("id", "")),
            network_id=str(data.get("network_id", "")),
            material_kind=str(data.get("material_kind", "item")),
            material_name=str(data.get("material_name", "")),
            source_id=str(data.get("source_id", "")),
            target_id=str(data.get("target_id", "")),
            target_rate_per_minute=float(
                data.get("target_rate_per_minute", 0)
            ),
            minimum_rate_per_minute=float(
                data.get("minimum_rate_per_minute", 0)
            ),
            locomotives=max(1, int(data.get("locomotives", 1))),
            wagons=max(1, int(data.get("wagons", 1))),
            train_count=max(1, int(data.get("train_count", 1))),
            stops=tuple(
                RailStopContract.from_dict(value)
                for value in data.get("stops", [])
            ),
            status=str(data.get("status", "planned")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "network_id": self.network_id,
            "material_kind": self.material_kind,
            "material_name": self.material_name,
            "source_id": self.source_id,
            "target_id": self.target_id,
            "target_rate_per_minute": float(
                self.target_rate_per_minute
            ),
            "minimum_rate_per_minute": float(
                self.minimum_rate_per_minute
            ),
            "locomotives": self.locomotives,
            "wagons": self.wagons,
            "train_count": self.train_count,
            "stops": [stop.to_dict() for stop in self.stops],
            "status": self.status,
        }


@dataclass(frozen=True)
class RailNetworkSpec:
    id: str
    mission_id: str
    force: str
    surface: str
    architecture: FactoryArchitecture
    handedness: str = "right"
    track_count: int = 2
    signal_spacing: int = 64
    item_train_locomotives: int = 1
    item_train_wagons: int = 4
    fluid_train_locomotives: int = 1
    fluid_train_wagons: int = 2
    services: tuple[RailService, ...] = ()
    reuse_policy: str = "validated-only"
    status: str = "planned"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RailNetworkSpec":
        return cls(
            id=str(data.get("id", "")),
            mission_id=str(data.get("mission_id", "")),
            force=str(data.get("force", "player")),
            surface=str(data.get("surface", "nauvis")),
            architecture=FactoryArchitecture(
                str(
                    data.get(
                        "architecture",
                        FactoryArchitecture.HYBRID_RAIL.value,
                    )
                )
            ),
            handedness=str(data.get("handedness", "right")),
            track_count=int(data.get("track_count", 2)),
            signal_spacing=int(data.get("signal_spacing", 64)),
            item_train_locomotives=int(
                data.get("item_train_locomotives", 1)
            ),
            item_train_wagons=int(data.get("item_train_wagons", 4)),
            fluid_train_locomotives=int(
                data.get("fluid_train_locomotives", 1)
            ),
            fluid_train_wagons=int(data.get("fluid_train_wagons", 2)),
            services=tuple(
                RailService.from_dict(value)
                for value in data.get("services", [])
            ),
            reuse_policy=str(
                data.get("reuse_policy", "validated-only")
            ),
            status=str(data.get("status", "planned")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "mission_id": self.mission_id,
            "force": self.force,
            "surface": self.surface,
            "architecture": self.architecture.value,
            "handedness": self.handedness,
            "track_count": self.track_count,
            "signal_spacing": self.signal_spacing,
            "item_train_locomotives": self.item_train_locomotives,
            "item_train_wagons": self.item_train_wagons,
            "fluid_train_locomotives": self.fluid_train_locomotives,
            "fluid_train_wagons": self.fluid_train_wagons,
            "services": [service.to_dict() for service in self.services],
            "reuse_policy": self.reuse_policy,
            "status": self.status,
        }


@dataclass(frozen=True)
class MissionSpec:
    id: str
    objective: str
    title: str
    owner_player: int
    force: str
    created_event_id: int = 0
    preferred_surfaces: tuple[str, ...] = ("nauvis",)
    constraints: dict[str, Any] = field(default_factory=dict)
    completion_metrics: dict[str, float] = field(default_factory=dict)
    catalog_profile: str = ""
    catalog_profile_hash: str = ""
    architecture: FactoryArchitecture = FactoryArchitecture.AUTO
    completion_policy: str = ""
    linked_military_mission_id: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MissionSpec":
        return cls(
            id=str(data.get("id", "")),
            objective=str(data.get("objective", "")),
            title=str(data.get("title", "")),
            owner_player=int(data.get("owner_player", 0)),
            force=str(data.get("force", "player")),
            created_event_id=int(data.get("created_event_id", 0)),
            preferred_surfaces=tuple(
                str(value) for value in data.get("preferred_surfaces", ["nauvis"])
            ),
            constraints=dict(data.get("constraints") or {}),
            completion_metrics={
                str(name): float(value)
                for name, value in (data.get("completion_metrics") or {}).items()
            },
            catalog_profile=str(data.get("catalog_profile", "")),
            catalog_profile_hash=str(data.get("catalog_profile_hash", "")),
            architecture=FactoryArchitecture(
                str(data.get("architecture", FactoryArchitecture.AUTO.value))
            ),
            completion_policy=str(data.get("completion_policy", "")),
            linked_military_mission_id=str(
                data.get("linked_military_mission_id", "")
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "objective": self.objective,
            "title": self.title,
            "owner_player": self.owner_player,
            "force": self.force,
            "created_event_id": self.created_event_id,
            "preferred_surfaces": list(self.preferred_surfaces),
            "constraints": dict(self.constraints),
            "completion_metrics": {
                name: float(value) for name, value in self.completion_metrics.items()
            },
            "catalog_profile": self.catalog_profile,
            "catalog_profile_hash": self.catalog_profile_hash,
            "architecture": self.architecture.value,
            "completion_policy": self.completion_policy,
            "linked_military_mission_id": self.linked_military_mission_id,
        }


@dataclass(frozen=True)
class MissionEnvelope:
    mission_id: str
    owner_player: int
    force: str
    approved_surfaces: tuple[str, ...]
    expansion_zones: tuple[dict[str, Any], ...]
    allowed_actions: tuple[str, ...] = (
        "construction",
        "configuration",
        "research",
    )
    max_risk: RiskLevel = RiskLevel.MEDIUM
    material_budget: dict[str, int] = field(default_factory=dict)
    power_budget_kw: float = 0.0
    area_budget_tiles: float = 0.0
    tolerance: float = 0.15
    allow_deconstruction: bool = False
    allow_military: bool = False
    allow_cross_surface: bool = False
    envelope_schema: int = 1
    catalog_profile_hash: str = ""
    architecture: FactoryArchitecture = FactoryArchitecture.AUTO
    module_template_versions: dict[str, int] = field(default_factory=dict)
    rail_standard: str = ""
    research_closure_hash: str = ""
    stock_targets_hash: str = ""

    @property
    def envelope_hash(self) -> str:
        encoded = json.dumps(
            self._canonical_dict(),
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MissionEnvelope":
        return cls(
            mission_id=str(data.get("mission_id", "")),
            owner_player=int(data.get("owner_player", 0)),
            force=str(data.get("force", "player")),
            approved_surfaces=tuple(
                str(value) for value in data.get("approved_surfaces", [])
            ),
            expansion_zones=tuple(
                dict(value) for value in data.get("expansion_zones", [])
            ),
            allowed_actions=tuple(
                str(value)
                for value in data.get(
                    "allowed_actions",
                    ["construction", "configuration", "research"],
                )
            ),
            max_risk=RiskLevel(str(data.get("max_risk", RiskLevel.MEDIUM.value))),
            material_budget={
                str(name): int(value)
                for name, value in (data.get("material_budget") or {}).items()
            },
            power_budget_kw=float(data.get("power_budget_kw", 0)),
            area_budget_tiles=float(data.get("area_budget_tiles", 0)),
            tolerance=float(data.get("tolerance", 0.15)),
            allow_deconstruction=bool(data.get("allow_deconstruction", False)),
            allow_military=bool(data.get("allow_military", False)),
            allow_cross_surface=bool(data.get("allow_cross_surface", False)),
            envelope_schema=int(data.get("envelope_schema", 1)),
            catalog_profile_hash=str(
                data.get("catalog_profile_hash", "")
            ),
            architecture=FactoryArchitecture(
                str(data.get("architecture", FactoryArchitecture.AUTO.value))
            ),
            module_template_versions={
                str(name): int(value)
                for name, value in (
                    data.get("module_template_versions") or {}
                ).items()
            },
            rail_standard=str(data.get("rail_standard", "")),
            research_closure_hash=str(
                data.get("research_closure_hash", "")
            ),
            stock_targets_hash=str(data.get("stock_targets_hash", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        data = self._canonical_dict()
        data["envelope_hash"] = self.envelope_hash
        return data

    def _canonical_dict(self) -> dict[str, Any]:
        data = {
            "mission_id": self.mission_id,
            "owner_player": self.owner_player,
            "force": self.force,
            "approved_surfaces": list(self.approved_surfaces),
            "expansion_zones": [dict(value) for value in self.expansion_zones],
            "allowed_actions": list(self.allowed_actions),
            "max_risk": self.max_risk.value,
            "material_budget": dict(self.material_budget),
            "power_budget_kw": float(self.power_budget_kw),
            "area_budget_tiles": float(self.area_budget_tiles),
            "tolerance": float(self.tolerance),
            "allow_deconstruction": self.allow_deconstruction,
            "allow_military": self.allow_military,
            "allow_cross_surface": self.allow_cross_surface,
        }
        if self.envelope_schema >= 2:
            data.update(
                {
                    "envelope_schema": self.envelope_schema,
                    "catalog_profile_hash": self.catalog_profile_hash,
                    "architecture": self.architecture.value,
                    "module_template_versions": dict(
                        self.module_template_versions
                    ),
                    "rail_standard": self.rail_standard,
                    "research_closure_hash": self.research_closure_hash,
                    "stock_targets_hash": self.stock_targets_hash,
                }
            )
        return data


@dataclass(frozen=True)
class MissionGrant:
    mission_id: str
    envelope_hash: str
    owner_player: int
    tick: int
    status: str = "active"

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "MissionGrant | None":
        if not data:
            return None
        return cls(
            mission_id=str(data.get("mission_id", "")),
            envelope_hash=str(data.get("envelope_hash", "")),
            owner_player=int(data.get("owner_player", 0)),
            tick=int(data.get("tick", 0)),
            status=str(data.get("status", "active")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mission_id": self.mission_id,
            "envelope_hash": self.envelope_hash,
            "owner_player": self.owner_player,
            "tick": self.tick,
            "status": self.status,
        }


@dataclass(frozen=True)
class MissionStage:
    id: str
    mission_id: str
    sequence: int
    kind: str
    objective: str
    status: MissionStageStatus = MissionStageStatus.PENDING
    dependencies: tuple[str, ...] = ()
    required_capabilities: tuple[str, ...] = ()
    research_plan_id: str = ""
    plan_ids: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    verification: dict[str, Any] = field(default_factory=dict)
    strategy_id: str = ""
    capability_fingerprint: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MissionStage":
        return cls(
            id=str(data.get("id", "")),
            mission_id=str(data.get("mission_id", "")),
            sequence=int(data.get("sequence", 0)),
            kind=str(data.get("kind", "construction")),
            objective=str(data.get("objective", "")),
            status=MissionStageStatus(
                str(data.get("status", MissionStageStatus.PENDING.value))
            ),
            dependencies=tuple(str(value) for value in data.get("dependencies", [])),
            required_capabilities=tuple(
                str(value) for value in data.get("required_capabilities", [])
            ),
            research_plan_id=str(data.get("research_plan_id", "")),
            plan_ids=tuple(str(value) for value in data.get("plan_ids", [])),
            blockers=tuple(str(value) for value in data.get("blockers", [])),
            verification=dict(data.get("verification") or {}),
            strategy_id=str(data.get("strategy_id", "")),
            capability_fingerprint=str(data.get("capability_fingerprint", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "mission_id": self.mission_id,
            "sequence": self.sequence,
            "kind": self.kind,
            "objective": self.objective,
            "status": self.status.value,
            "dependencies": list(self.dependencies),
            "required_capabilities": list(self.required_capabilities),
            "research_plan_id": self.research_plan_id,
            "plan_ids": list(self.plan_ids),
            "blockers": list(self.blockers),
            "verification": dict(self.verification),
            "strategy_id": self.strategy_id,
            "capability_fingerprint": self.capability_fingerprint,
        }


@dataclass(frozen=True)
class TechnologySpec:
    name: str
    researched: bool
    enabled: bool
    level: int = 0
    max_level: int = 0
    prerequisites: tuple[str, ...] = ()
    effects: tuple[dict[str, Any], ...] = ()
    science_ingredients: dict[str, float] = field(default_factory=dict)
    unit_count: float = 0.0
    unit_time: float = 0.0
    research_trigger: dict[str, Any] = field(default_factory=dict)
    military: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TechnologySpec":
        return cls(
            name=str(data.get("name", "")),
            researched=bool(data.get("researched", False)),
            enabled=bool(data.get("enabled", True)),
            level=int(data.get("level", 0)),
            max_level=int(data.get("max_level", 0)),
            prerequisites=tuple(
                str(value) for value in data.get("prerequisites", [])
            ),
            effects=tuple(dict(value) for value in data.get("effects", [])),
            science_ingredients={
                str(name): float(value)
                for name, value in (data.get("science_ingredients") or {}).items()
            },
            unit_count=float(data.get("unit_count", 0)),
            unit_time=float(data.get("unit_time", 0)),
            research_trigger=dict(data.get("research_trigger") or {}),
            military=bool(data.get("military", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "researched": self.researched,
            "enabled": self.enabled,
            "level": self.level,
            "max_level": self.max_level,
            "prerequisites": list(self.prerequisites),
            "effects": [dict(value) for value in self.effects],
            "science_ingredients": {
                name: float(value) for name, value in self.science_ingredients.items()
            },
            "unit_count": float(self.unit_count),
            "unit_time": float(self.unit_time),
            "research_trigger": dict(self.research_trigger),
            "military": self.military,
        }


@dataclass(frozen=True)
class CapabilitySnapshot:
    force: str
    tick: int
    fingerprint: str
    recipes: tuple[str, ...] = ()
    machines: tuple[str, ...] = ()
    entities: tuple[str, ...] = ()
    surfaces: tuple[str, ...] = ()
    technologies: tuple[str, ...] = ()
    modifiers: dict[str, float] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        force: str,
        tick: int,
        *,
        recipes: tuple[str, ...] | list[str] = (),
        machines: tuple[str, ...] | list[str] = (),
        entities: tuple[str, ...] | list[str] = (),
        surfaces: tuple[str, ...] | list[str] = (),
        technologies: tuple[str, ...] | list[str] = (),
        modifiers: dict[str, float] | None = None,
    ) -> "CapabilitySnapshot":
        canonical = {
            "force": force,
            "recipes": sorted(set(recipes)),
            "machines": sorted(set(machines)),
            "entities": sorted(set(entities)),
            "surfaces": sorted(set(surfaces)),
            "technologies": sorted(set(technologies)),
            "modifiers": {
                str(name): float(value)
                for name, value in sorted((modifiers or {}).items())
            },
        }
        fingerprint = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return cls(
            force=force,
            tick=tick,
            fingerprint=fingerprint,
            recipes=tuple(canonical["recipes"]),
            machines=tuple(canonical["machines"]),
            entities=tuple(canonical["entities"]),
            surfaces=tuple(canonical["surfaces"]),
            technologies=tuple(canonical["technologies"]),
            modifiers=canonical["modifiers"],
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CapabilitySnapshot":
        snapshot = cls.create(
            force=str(data.get("force", "player")),
            tick=int(data.get("tick", 0)),
            recipes=[str(value) for value in data.get("recipes", [])],
            machines=[str(value) for value in data.get("machines", [])],
            entities=[str(value) for value in data.get("entities", [])],
            surfaces=[str(value) for value in data.get("surfaces", [])],
            technologies=[str(value) for value in data.get("technologies", [])],
            modifiers={
                str(name): float(value)
                for name, value in (data.get("modifiers") or {}).items()
            },
        )
        supplied = str(data.get("fingerprint", ""))
        if (
            supplied
            and not supplied.startswith("fc-cap-v1-")
            and supplied != snapshot.fingerprint
        ):
            raise ValueError("capability fingerprint does not match its contents")
        if not supplied:
            return snapshot
        return cls(
            **{
                **snapshot.__dict__,
                "fingerprint": supplied,
            }
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "force": self.force,
            "tick": self.tick,
            "fingerprint": self.fingerprint,
            "recipes": list(self.recipes),
            "machines": list(self.machines),
            "entities": list(self.entities),
            "surfaces": list(self.surfaces),
            "technologies": list(self.technologies),
            "modifiers": dict(self.modifiers),
        }


@dataclass(frozen=True)
class ResearchPlan:
    id: str
    mission_id: str
    technologies: tuple[str, ...]
    science_requirements: dict[str, float] = field(default_factory=dict)
    capability_fingerprint: str = ""
    status: str = "drafted"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ResearchPlan":
        return cls(
            id=str(data.get("id", "")),
            mission_id=str(data.get("mission_id", "")),
            technologies=tuple(str(value) for value in data.get("technologies", [])),
            science_requirements={
                str(name): float(value)
                for name, value in (data.get("science_requirements") or {}).items()
            },
            capability_fingerprint=str(data.get("capability_fingerprint", "")),
            status=str(data.get("status", "drafted")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "mission_id": self.mission_id,
            "technologies": list(self.technologies),
            "science_requirements": {
                name: float(value) for name, value in self.science_requirements.items()
            },
            "capability_fingerprint": self.capability_fingerprint,
            "status": self.status,
        }


@dataclass(frozen=True)
class TopologyBlock:
    id: str
    capability: str
    objective: str
    recipe: str = ""
    target_item: str = ""
    target_rate_per_minute: float = 0.0
    zone_id: str = ""
    inputs: tuple[dict[str, Any], ...] = ()
    outputs: tuple[dict[str, Any], ...] = ()
    strategy_preferences: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TopologyBlock":
        return cls(
            id=str(data.get("id", "")),
            capability=str(
                data.get("capability")
                or data.get("domain")
                or "generic-production"
            ),
            objective=str(data.get("objective") or data.get("purpose") or ""),
            recipe=str(data.get("recipe", "")),
            target_item=str(data.get("target_item", "")),
            target_rate_per_minute=float(
                data.get("target_rate_per_minute", 0)
            ),
            zone_id=str(data.get("zone_id", "")),
            inputs=tuple(dict(value) for value in data.get("inputs", [])),
            outputs=tuple(dict(value) for value in data.get("outputs", [])),
            strategy_preferences=dict(
                data.get("strategy_preferences") or {}
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "capability": self.capability,
            "objective": self.objective,
            "recipe": self.recipe,
            "target_item": self.target_item,
            "target_rate_per_minute": float(self.target_rate_per_minute),
            "zone_id": self.zone_id,
            "inputs": [dict(value) for value in self.inputs],
            "outputs": [dict(value) for value in self.outputs],
            "strategy_preferences": dict(self.strategy_preferences),
        }
        return {
            key: value
            for key, value in data.items()
            if value not in ("", 0.0, [], {})
        }


@dataclass(frozen=True)
class TopologyFlow:
    id: str
    material_kind: str
    material_name: str
    source_id: str
    target_id: str
    rate_per_minute: float
    logistics_modes: tuple[str, ...] = ()
    target_port: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TopologyFlow":
        return cls(
            id=str(data.get("id", "")),
            material_kind=str(data.get("material_kind", "item")),
            material_name=str(
                data.get("material_name")
                or data.get("item")
                or data.get("fluid")
                or ""
            ),
            source_id=str(
                data.get("source_id")
                or data.get("source_block")
                or data.get("source_endpoint")
                or ""
            ),
            target_id=str(
                data.get("target_id")
                or data.get("target_block")
                or ""
            ),
            rate_per_minute=float(data.get("rate_per_minute", 0)),
            logistics_modes=tuple(
                str(value) for value in data.get("logistics_modes", [])
            ),
            target_port=str(
                data.get("target_port")
                or data.get("ingredient_port")
                or ""
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "material_kind": self.material_kind,
            "material_name": self.material_name,
            "source_id": self.source_id,
            "target_id": self.target_id,
            "rate_per_minute": float(self.rate_per_minute),
            "logistics_modes": list(self.logistics_modes),
            "target_port": self.target_port,
        }
        return {
            key: value
            for key, value in data.items()
            if value not in ("", 0.0, [])
        }


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    subject_id: str = ""
    path: str = ""
    repair_options: tuple[str, ...] = ()
    severity: str = "error"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ValidationIssue":
        return cls(
            code=str(data.get("code", "invalid_topology")),
            message=str(data.get("message", "")),
            subject_id=str(data.get("subject_id", "")),
            path=str(data.get("path", "")),
            repair_options=tuple(
                str(value) for value in data.get("repair_options", [])
            ),
            severity=str(data.get("severity", "error")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "subject_id": self.subject_id,
            "path": self.path,
            "repair_options": list(self.repair_options),
            "severity": self.severity,
        }


@dataclass(frozen=True)
class CapabilityCoverage:
    prototype: str
    prototype_type: str
    mechanic_family: str
    support_status: str
    required_technologies: tuple[str, ...] = ()
    unsupported_reason: str = ""
    capability_id: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CapabilityCoverage":
        return cls(
            prototype=str(data.get("prototype", "")),
            prototype_type=str(data.get("prototype_type", "recipe")),
            mechanic_family=str(data.get("mechanic_family", "")),
            support_status=str(data.get("support_status", "unsupported")),
            required_technologies=tuple(
                str(value)
                for value in data.get("required_technologies", [])
            ),
            unsupported_reason=str(data.get("unsupported_reason", "")),
            capability_id=str(data.get("capability_id", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "prototype": self.prototype,
            "prototype_type": self.prototype_type,
            "mechanic_family": self.mechanic_family,
            "support_status": self.support_status,
            "required_technologies": list(self.required_technologies),
            "unsupported_reason": self.unsupported_reason,
            "capability_id": self.capability_id,
        }


@dataclass(frozen=True)
class PlanSketch:
    id: str
    mission_id: str
    stage_id: str
    objective: str
    surfaces: tuple[str, ...]
    zones: tuple[dict[str, Any], ...] = ()
    blocks: tuple[dict[str, Any], ...] = ()
    flows: tuple[dict[str, Any], ...] = ()
    logistics_modes: tuple[str, ...] = ()
    strategy_preferences: dict[str, Any] = field(default_factory=dict)
    dependencies: tuple[str, ...] = ()
    acceptance_metrics: dict[str, float] = field(default_factory=dict)
    capability_fingerprint: str = ""
    sketch_schema: int = 1

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlanSketch":
        return cls(
            id=str(data.get("id", "")),
            mission_id=str(data.get("mission_id", "")),
            stage_id=str(data.get("stage_id", "")),
            objective=str(data.get("objective", "")),
            surfaces=tuple(str(value) for value in data.get("surfaces", [])),
            zones=tuple(dict(value) for value in data.get("zones", [])),
            blocks=tuple(dict(value) for value in data.get("blocks", [])),
            flows=tuple(dict(value) for value in data.get("flows", [])),
            logistics_modes=tuple(
                str(value) for value in data.get("logistics_modes", [])
            ),
            strategy_preferences=dict(data.get("strategy_preferences") or {}),
            dependencies=tuple(str(value) for value in data.get("dependencies", [])),
            acceptance_metrics={
                str(name): float(value)
                for name, value in (data.get("acceptance_metrics") or {}).items()
            },
            capability_fingerprint=str(data.get("capability_fingerprint", "")),
            sketch_schema=int(data.get("sketch_schema", 1)),
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "mission_id": self.mission_id,
            "stage_id": self.stage_id,
            "objective": self.objective,
            "surfaces": list(self.surfaces),
            "zones": [dict(value) for value in self.zones],
            "blocks": [dict(value) for value in self.blocks],
            "flows": [dict(value) for value in self.flows],
            "logistics_modes": list(self.logistics_modes),
            "strategy_preferences": dict(self.strategy_preferences),
            "dependencies": list(self.dependencies),
            "acceptance_metrics": {
                name: float(value) for name, value in self.acceptance_metrics.items()
            },
            "capability_fingerprint": self.capability_fingerprint,
        }
        if self.sketch_schema != 1:
            data["sketch_schema"] = self.sketch_schema
        return data

    @property
    def topology_blocks(self) -> tuple[TopologyBlock, ...]:
        return tuple(TopologyBlock.from_dict(value) for value in self.blocks)

    @property
    def topology_flows(self) -> tuple[TopologyFlow, ...]:
        return tuple(TopologyFlow.from_dict(value) for value in self.flows)


@dataclass(frozen=True)
class StrategyCandidate:
    id: str
    planner_id: str
    sketch_id: str
    supported: bool
    material_quote: dict[str, int] = field(default_factory=dict)
    power_kw: float = 0.0
    area_tiles: float = 0.0
    throughput_headroom: float = 0.0
    risk: RiskAssessment = field(default_factory=RiskAssessment)
    reasons: tuple[str, ...] = ()
    score: float = 0.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StrategyCandidate":
        return cls(
            id=str(data.get("id", "")),
            planner_id=str(data.get("planner_id", "")),
            sketch_id=str(data.get("sketch_id", "")),
            supported=bool(data.get("supported", False)),
            material_quote={
                str(name): int(value)
                for name, value in (data.get("material_quote") or {}).items()
            },
            power_kw=float(data.get("power_kw", 0)),
            area_tiles=float(data.get("area_tiles", 0)),
            throughput_headroom=float(data.get("throughput_headroom", 0)),
            risk=RiskAssessment.from_dict(data.get("risk")),
            reasons=tuple(str(value) for value in data.get("reasons", [])),
            score=float(data.get("score", 0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "planner_id": self.planner_id,
            "sketch_id": self.sketch_id,
            "supported": self.supported,
            "material_quote": dict(self.material_quote),
            "power_kw": float(self.power_kw),
            "area_tiles": float(self.area_tiles),
            "throughput_headroom": float(self.throughput_headroom),
            "risk": self.risk.to_dict(),
            "reasons": list(self.reasons),
            "score": float(self.score),
        }


@dataclass(frozen=True)
class MissionState:
    spec: MissionSpec
    envelope: MissionEnvelope
    stages: tuple[MissionStage, ...] = ()
    grant: MissionGrant | None = None
    status: MissionStatus = MissionStatus.DRAFTED
    current_stage_id: str = ""
    consumed_materials: dict[str, int] = field(default_factory=dict)
    consumed_power_kw: float = 0.0
    consumed_area_tiles: float = 0.0
    input_allocations: dict[str, float] = field(default_factory=dict)
    fluid_allocations: dict[str, float] = field(default_factory=dict)
    active_plan_ids: tuple[str, ...] = ()
    capability_fingerprint: str = ""
    blocker: str = ""
    revision: int = 1
    catalog_ledger: CatalogLedger | None = None
    architecture_quotes: tuple[ArchitectureQuote, ...] = ()
    module_instances: tuple[ModuleInstance, ...] = ()
    rail_network_ids: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MissionState":
        return cls(
            spec=MissionSpec.from_dict(dict(data.get("spec") or {})),
            envelope=MissionEnvelope.from_dict(dict(data.get("envelope") or {})),
            stages=tuple(
                MissionStage.from_dict(value) for value in data.get("stages", [])
            ),
            grant=MissionGrant.from_dict(data.get("grant")),
            status=MissionStatus(
                str(data.get("status", MissionStatus.DRAFTED.value))
            ),
            current_stage_id=str(data.get("current_stage_id", "")),
            consumed_materials={
                str(name): int(value)
                for name, value in (data.get("consumed_materials") or {}).items()
            },
            consumed_power_kw=float(data.get("consumed_power_kw", 0)),
            consumed_area_tiles=float(data.get("consumed_area_tiles", 0)),
            input_allocations={
                str(endpoint_id): float(rate)
                for endpoint_id, rate in (
                    data.get("input_allocations") or {}
                ).items()
            },
            fluid_allocations={
                str(endpoint_id): float(rate)
                for endpoint_id, rate in (
                    data.get("fluid_allocations") or {}
                ).items()
            },
            active_plan_ids=tuple(
                str(value) for value in data.get("active_plan_ids", [])
            ),
            capability_fingerprint=str(data.get("capability_fingerprint", "")),
            blocker=str(data.get("blocker", "")),
            revision=int(data.get("revision", 1)),
            catalog_ledger=CatalogLedger.from_dict(
                data.get("catalog_ledger")
            ),
            architecture_quotes=tuple(
                ArchitectureQuote.from_dict(value)
                for value in data.get("architecture_quotes", [])
            ),
            module_instances=tuple(
                ModuleInstance.from_dict(value)
                for value in data.get("module_instances", [])
            ),
            rail_network_ids=tuple(
                str(value) for value in data.get("rail_network_ids", [])
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.spec.id,
            "spec": self.spec.to_dict(),
            "envelope": self.envelope.to_dict(),
            "grant": self.grant.to_dict() if self.grant else None,
            "stages": [stage.to_dict() for stage in self.stages],
            "status": self.status.value,
            "current_stage_id": self.current_stage_id,
            "consumed_materials": dict(self.consumed_materials),
            "consumed_power_kw": float(self.consumed_power_kw),
            "consumed_area_tiles": float(self.consumed_area_tiles),
            "input_allocations": dict(self.input_allocations),
            "fluid_allocations": dict(self.fluid_allocations),
            "active_plan_ids": list(self.active_plan_ids),
            "capability_fingerprint": self.capability_fingerprint,
            "blocker": self.blocker,
            "revision": self.revision,
            "catalog_ledger": (
                self.catalog_ledger.to_dict()
                if self.catalog_ledger is not None
                else None
            ),
            "architecture_quotes": [
                quote.to_dict() for quote in self.architecture_quotes
            ],
            "module_instances": [
                instance.to_dict() for instance in self.module_instances
            ],
            "rail_network_ids": list(self.rail_network_ids),
        }


@dataclass(frozen=True)
class PlanAction:
    id: str
    type: str
    description: str
    payload: dict[str, Any] = field(default_factory=dict)
    mutates_world: bool = True
    risk: RiskLevel = RiskLevel.LOW
    preconditions: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    idempotency_key: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlanAction":
        return cls(
            id=str(data["id"]),
            type=str(data["type"]),
            description=str(data.get("description", "")),
            payload=dict(data.get("payload") or data.get("action") or {}),
            mutates_world=bool(data.get("mutates_world", True)),
            risk=RiskLevel(str(data.get("risk", RiskLevel.LOW.value))),
            preconditions=tuple(str(value) for value in data.get("preconditions", [])),
            depends_on=tuple(str(value) for value in data.get("depends_on", [])),
            idempotency_key=str(data.get("idempotency_key", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "description": self.description,
            "payload": dict(self.payload),
            "mutates_world": self.mutates_world,
            "risk": self.risk.value,
            "preconditions": list(self.preconditions),
            "depends_on": list(self.depends_on),
            "idempotency_key": self.idempotency_key,
        }


@dataclass(frozen=True)
class WorkPackage:
    id: str
    action_ids: tuple[str, ...]
    required_items: dict[str, int]
    supply_batches: tuple[tuple[str, ...], ...]
    status: str = "pending"
    assigned_worker: str = ""
    current_batch: int = 0
    current_action: int = 0
    supply_mode: str = "depot"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorkPackage":
        return cls(
            id=str(data.get("id", "")),
            action_ids=tuple(str(value) for value in data.get("action_ids", [])),
            required_items={str(name): int(count) for name, count in (data.get("required_items") or {}).items()},
            supply_batches=tuple(
                tuple(str(action_id) for action_id in batch)
                for batch in data.get("supply_batches", [])
            ),
            status=str(data.get("status", "pending")),
            assigned_worker=str(data.get("assigned_worker", "")),
            current_batch=int(data.get("current_batch", 0)),
            current_action=int(data.get("current_action", 0)),
            supply_mode=str(data.get("supply_mode", "depot")),
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "action_ids": list(self.action_ids),
            "required_items": dict(self.required_items),
            "supply_batches": [list(batch) for batch in self.supply_batches],
            "status": self.status,
            "assigned_worker": self.assigned_worker,
            "current_batch": self.current_batch,
            "current_action": self.current_action,
        }
        if self.supply_mode != "depot":
            data["supply_mode"] = self.supply_mode
        return data


@dataclass(frozen=True)
class ProductionBlock:
    id: str
    recipe: str
    machine: str
    machine_count: int
    graph_depth: int
    anchor: Position
    input_rates: dict[str, float]
    output_rates: dict[str, float]
    port_assignments: tuple[dict[str, Any], ...]
    action_ids: tuple[str, ...]
    bounding_box: dict[str, float]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProductionBlock":
        return cls(
            id=str(data.get("id", "")),
            recipe=str(data.get("recipe", "")),
            machine=str(data.get("machine", "")),
            machine_count=int(data.get("machine_count", 0)),
            graph_depth=int(data.get("graph_depth", 0)),
            anchor=Position.from_dict(data.get("anchor")),
            input_rates={
                str(name): float(rate)
                for name, rate in (data.get("input_rates") or {}).items()
            },
            output_rates={
                str(name): float(rate)
                for name, rate in (data.get("output_rates") or {}).items()
            },
            port_assignments=tuple(
                dict(value) for value in data.get("port_assignments", [])
            ),
            action_ids=tuple(str(value) for value in data.get("action_ids", [])),
            bounding_box={
                str(name): float(value)
                for name, value in (data.get("bounding_box") or {}).items()
            },
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "recipe": self.recipe,
            "machine": self.machine,
            "machine_count": self.machine_count,
            "graph_depth": self.graph_depth,
            "anchor": {"x": float(self.anchor.x), "y": float(self.anchor.y)},
            "input_rates": {
                name: float(rate) for name, rate in self.input_rates.items()
            },
            "output_rates": {
                name: float(rate) for name, rate in self.output_rates.items()
            },
            "port_assignments": [dict(value) for value in self.port_assignments],
            "action_ids": list(self.action_ids),
            "bounding_box": {
                name: float(value) for name, value in self.bounding_box.items()
            },
        }


@dataclass(frozen=True)
class MaterialFlow:
    id: str
    item: str
    rate_per_minute: float
    source_endpoint_id: str = ""
    source_block_id: str = ""
    target_block_id: str = ""
    ingredient_port_id: str = ""
    action_ids: tuple[str, ...] = ()
    material_kind: str = "item"
    source_fluid_endpoint_id: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MaterialFlow":
        return cls(
            id=str(data.get("id", "")),
            item=str(data.get("item", "")),
            rate_per_minute=float(data.get("rate_per_minute", 0)),
            source_endpoint_id=str(data.get("source_endpoint_id", "")),
            source_block_id=str(data.get("source_block_id", "")),
            target_block_id=str(data.get("target_block_id", "")),
            ingredient_port_id=str(data.get("ingredient_port_id", "")),
            action_ids=tuple(str(value) for value in data.get("action_ids", [])),
            material_kind=str(data.get("material_kind", "item")),
            source_fluid_endpoint_id=str(
                data.get("source_fluid_endpoint_id", "")
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "item": self.item,
            "rate_per_minute": float(self.rate_per_minute),
            "source_endpoint_id": self.source_endpoint_id,
            "source_block_id": self.source_block_id,
            "target_block_id": self.target_block_id,
            "ingredient_port_id": self.ingredient_port_id,
            "action_ids": list(self.action_ids),
        }
        if self.material_kind != "item":
            data["material_kind"] = self.material_kind
        if self.source_fluid_endpoint_id:
            data["source_fluid_endpoint_id"] = (
                self.source_fluid_endpoint_id
            )
        return data


@dataclass(frozen=True)
class InputAllocation:
    endpoint_id: str
    item: str
    declared_rate_per_minute: float
    usable_rate_per_minute: float
    allocated_rate_per_minute: float

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InputAllocation":
        return cls(
            endpoint_id=str(data.get("endpoint_id", "")),
            item=str(data.get("item", "")),
            declared_rate_per_minute=float(data.get("declared_rate_per_minute", 0)),
            usable_rate_per_minute=float(data.get("usable_rate_per_minute", 0)),
            allocated_rate_per_minute=float(data.get("allocated_rate_per_minute", 0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "endpoint_id": self.endpoint_id,
            "item": self.item,
            "declared_rate_per_minute": float(self.declared_rate_per_minute),
            "usable_rate_per_minute": float(self.usable_rate_per_minute),
            "allocated_rate_per_minute": float(self.allocated_rate_per_minute),
        }


@dataclass(frozen=True)
class FluidAllocation:
    endpoint_id: str
    fluid: str
    declared_rate_per_minute: float
    usable_rate_per_minute: float
    allocated_rate_per_minute: float
    minimum_temperature: float | None = None
    maximum_temperature: float | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FluidAllocation":
        return cls(
            endpoint_id=str(data.get("endpoint_id", "")),
            fluid=str(data.get("fluid", "")),
            declared_rate_per_minute=float(
                data.get("declared_rate_per_minute", 0)
            ),
            usable_rate_per_minute=float(
                data.get("usable_rate_per_minute", 0)
            ),
            allocated_rate_per_minute=float(
                data.get("allocated_rate_per_minute", 0)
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
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "endpoint_id": self.endpoint_id,
            "fluid": self.fluid,
            "declared_rate_per_minute": float(
                self.declared_rate_per_minute
            ),
            "usable_rate_per_minute": float(self.usable_rate_per_minute),
            "allocated_rate_per_minute": float(
                self.allocated_rate_per_minute
            ),
        }
        if self.minimum_temperature is not None:
            data["minimum_temperature"] = float(self.minimum_temperature)
        if self.maximum_temperature is not None:
            data["maximum_temperature"] = float(self.maximum_temperature)
        return data


@dataclass(frozen=True)
class VerificationTarget:
    item: str
    target_rate_per_minute: float
    minimum_rate_per_minute: float
    role: str = "intermediate"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VerificationTarget":
        return cls(
            item=str(data.get("item", "")),
            target_rate_per_minute=float(data.get("target_rate_per_minute", 0)),
            minimum_rate_per_minute=float(data.get("minimum_rate_per_minute", 0)),
            role=str(data.get("role", "intermediate")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "item": self.item,
            "target_rate_per_minute": float(self.target_rate_per_minute),
            "minimum_rate_per_minute": float(self.minimum_rate_per_minute),
            "role": self.role,
        }


@dataclass(frozen=True)
class VerificationSpec:
    target_item: str
    target_rate_per_minute: float
    minimum_rate_per_minute: float
    warmup_ticks: int = 3600
    window_ticks: int = 7200
    deadline_ticks: int = 21600
    targets: tuple[VerificationTarget, ...] = ()
    domain: str = ""
    contracts: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "VerificationSpec | None":
        if not data:
            return None
        return cls(
            target_item=str(data.get("target_item", "")),
            target_rate_per_minute=float(data.get("target_rate_per_minute", 0)),
            minimum_rate_per_minute=float(data.get("minimum_rate_per_minute", 0)),
            warmup_ticks=int(data.get("warmup_ticks", 3600)),
            window_ticks=int(data.get("window_ticks", 7200)),
            deadline_ticks=int(data.get("deadline_ticks", 21600)),
            targets=tuple(
                VerificationTarget.from_dict(item)
                for item in data.get("targets", [])
            ),
            domain=str(data.get("domain", "")),
            contracts=dict(data.get("contracts") or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "target_item": self.target_item,
            "target_rate_per_minute": float(self.target_rate_per_minute),
            "minimum_rate_per_minute": float(self.minimum_rate_per_minute),
            "warmup_ticks": self.warmup_ticks,
            "window_ticks": self.window_ticks,
            "deadline_ticks": self.deadline_ticks,
        }
        if self.targets:
            data["targets"] = [item.to_dict() for item in self.targets]
        if self.domain:
            data["domain"] = self.domain
        if self.contracts:
            data["contracts"] = dict(self.contracts)
        return data


@dataclass(frozen=True)
class BootstrapInventoryLedger:
    initial: dict[str, int] = field(default_factory=dict)
    current: dict[str, int] = field(default_factory=dict)
    produced: dict[str, int] = field(default_factory=dict)
    consumed: dict[str, int] = field(default_factory=dict)
    reserved: dict[str, int] = field(default_factory=dict)

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any] | None,
    ) -> "BootstrapInventoryLedger":
        value = data or {}

        def counts(name: str) -> dict[str, int]:
            return {
                str(item): int(count)
                for item, count in (
                    value.get(name) or {}
                ).items()
            }

        return cls(
            initial=counts("initial"),
            current=counts("current"),
            produced=counts("produced"),
            consumed=counts("consumed"),
            reserved=counts("reserved"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "initial": dict(self.initial),
            "current": dict(self.current),
            "produced": dict(self.produced),
            "consumed": dict(self.consumed),
            "reserved": dict(self.reserved),
        }

    @property
    def fingerprint(self) -> str:
        encoded = json.dumps(
            self.to_dict(),
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class BootstrapActionProgress:
    action_id: str
    action_type: str
    status: str = "pending"
    expected_amount: int = 0
    completed_amount: int = 0
    started_tick: int = 0
    updated_tick: int = 0
    details: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
    ) -> "BootstrapActionProgress":
        return cls(
            action_id=str(data.get("action_id", "")),
            action_type=str(data.get("action_type", "")),
            status=str(data.get("status", "pending")),
            expected_amount=int(data.get("expected_amount", 0)),
            completed_amount=int(data.get("completed_amount", 0)),
            started_tick=int(data.get("started_tick", 0)),
            updated_tick=int(data.get("updated_tick", 0)),
            details=dict(data.get("details") or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "action_type": self.action_type,
            "status": self.status,
            "expected_amount": self.expected_amount,
            "completed_amount": self.completed_amount,
            "started_tick": self.started_tick,
            "updated_tick": self.updated_tick,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class PlanRevision:
    plan_id: str
    revision: int
    goal: GoalSpec
    title: str
    summary: str
    actions: tuple[PlanAction, ...]
    entity_previews: tuple[dict[str, Any], ...] = ()
    tile_previews: tuple[dict[str, Any], ...] = ()
    required_items: dict[str, int] = field(default_factory=dict)
    acceptance_criteria: tuple[str, ...] = ()
    risk: RiskAssessment = field(default_factory=RiskAssessment)
    anchor: Position = field(default_factory=lambda: Position(0, 0))
    expected_metrics: dict[str, float] = field(default_factory=dict)
    planner_version: str = "procedural-v1"
    input_endpoints: tuple[InputEndpoint, ...] = ()
    work_packages: tuple[WorkPackage, ...] = ()
    verification: VerificationSpec | None = None
    revision_schema: int = 1
    production_blocks: tuple[ProductionBlock, ...] = ()
    material_flows: tuple[MaterialFlow, ...] = ()
    input_allocations: tuple[InputAllocation, ...] = ()
    mission_id: str = ""
    mission_stage_id: str = ""
    mission_envelope_hash: str = ""
    mission_quote: dict[str, Any] = field(default_factory=dict)
    fluid_endpoints: tuple[FluidEndpoint, ...] = ()
    fluid_allocations: tuple[FluidAllocation, ...] = ()
    layout_contract: LayoutContract | None = None

    @property
    def revision_hash(self) -> str:
        encoded = json.dumps(self._canonical_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlanRevision":
        return cls(
            plan_id=str(data.get("plan_id") or data.get("id", "")),
            revision=int(data.get("revision", 1)),
            goal=GoalSpec.from_dict(dict(data.get("goal") or {})),
            title=str(data.get("title", "")),
            summary=str(data.get("summary", "")),
            actions=tuple(PlanAction.from_dict(item) for item in data.get("actions", [])),
            entity_previews=tuple(dict(item) for item in data.get("entity_previews", data.get("entity_ghosts", []))),
            tile_previews=tuple(dict(item) for item in data.get("tile_previews", data.get("tile_ghosts", []))),
            required_items={str(name): int(count) for name, count in (data.get("required_items") or {}).items()},
            acceptance_criteria=tuple(str(value) for value in data.get("acceptance_criteria", [])),
            risk=RiskAssessment.from_dict(data.get("risk")),
            anchor=Position.from_dict(data.get("anchor")),
            expected_metrics={str(name): float(value) for name, value in (data.get("expected_metrics") or {}).items()},
            planner_version=str(data.get("planner_version", "procedural-v1")),
            input_endpoints=tuple(
                InputEndpoint.from_dict(item)
                for item in data.get("input_endpoints", [])
            ),
            work_packages=tuple(
                WorkPackage.from_dict(item)
                for item in data.get("work_packages", [])
            ),
            verification=VerificationSpec.from_dict(data.get("verification")),
            revision_schema=int(data.get("revision_schema", 1)),
            production_blocks=tuple(
                ProductionBlock.from_dict(item)
                for item in data.get("production_blocks", [])
            ),
            material_flows=tuple(
                MaterialFlow.from_dict(item)
                for item in data.get("material_flows", [])
            ),
            input_allocations=tuple(
                InputAllocation.from_dict(item)
                for item in data.get("input_allocations", [])
            ),
            mission_id=str(data.get("mission_id", "")),
            mission_stage_id=str(data.get("mission_stage_id", "")),
            mission_envelope_hash=str(data.get("mission_envelope_hash", "")),
            mission_quote=dict(data.get("mission_quote") or {}),
            fluid_endpoints=tuple(
                FluidEndpoint.from_dict(item)
                for item in data.get("fluid_endpoints", [])
            ),
            fluid_allocations=tuple(
                FluidAllocation.from_dict(item)
                for item in data.get("fluid_allocations", [])
            ),
            layout_contract=LayoutContract.from_dict(
                data.get("layout_contract")
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        data = self._canonical_dict()
        data["id"] = self.plan_id
        data["revision_hash"] = self.revision_hash
        data["status"] = "pending_approval"
        data["target_player"] = self.goal.player_index
        data["force"] = self.goal.force
        data["surface"] = self.goal.surface
        data["entity_ghosts"] = [dict(item) for item in self.entity_previews]
        data["tile_ghosts"] = [dict(item) for item in self.tile_previews]
        return data

    def to_task(self):
        from .tasks import CompanionTask, StepType, TaskStatus, TaskStep

        if self.work_packages:
            steps = [
                TaskStep(
                    id=f"{self.plan_id}-inspect",
                    type=StepType.INSPECT,
                    description="Recheck plan, endpoint, and power preconditions.",
                    action={
                        "plan_id": self.plan_id,
                        "revision_hash": self.revision_hash,
                        "input_endpoints": [item.to_dict() for item in self.input_endpoints],
                        "fluid_endpoints": [
                            item.to_dict() for item in self.fluid_endpoints
                        ],
                    },
                ),
                TaskStep(
                    id=f"{self.plan_id}-reserve",
                    type=StepType.RESERVE_MATERIALS,
                    description="Reserve the plan area, workers, and materials.",
                    action={
                        "plan_id": self.plan_id,
                        "revision_hash": self.revision_hash,
                        "items": dict(self.required_items),
                        "area": _preview_bounds(self.entity_previews, self.anchor),
                    },
                ),
                TaskStep(
                    id=f"{self.plan_id}-execute",
                    type=StepType.EXECUTE_PACKAGES,
                    description="Execute concurrent construction work packages.",
                    action={
                        "plan_id": self.plan_id,
                        "revision_hash": self.revision_hash,
                        "package_ids": [item.id for item in self.work_packages],
                    },
                ),
                TaskStep(
                    id=f"{self.plan_id}-verify",
                    type=StepType.VERIFY,
                    description="Verify construction and measured production.",
                    action={
                        "plan_id": self.plan_id,
                        "revision_hash": self.revision_hash,
                        "criteria": list(self.acceptance_criteria),
                        "expected_metrics": dict(self.expected_metrics),
                        "verification": self.verification.to_dict() if self.verification else {},
                    },
                ),
            ]
            return CompanionTask(
                id=f"fc-task-{self.goal.created_event_id or self.plan_id}",
                title=self.title,
                skill="procedural",
                goal=self.goal.text,
                force=self.goal.force,
                surface=self.goal.surface,
                target_player=self.goal.player_index,
                status=TaskStatus.AWAITING_APPROVAL,
                steps=steps,
                created_event_id=self.goal.created_event_id,
                acceptance_criteria=list(self.acceptance_criteria),
                required_items=dict(self.required_items),
                anchor=self.anchor,
                plan_id=self.plan_id,
                revision_hash=self.revision_hash,
                owner_player=self.goal.player_index,
                work_packages=[item.to_dict() for item in self.work_packages],
                verification=self.verification.to_dict() if self.verification else {},
                mission_id=self.mission_id,
                mission_stage_id=self.mission_stage_id,
                mission_envelope_hash=self.mission_envelope_hash,
            )

        steps: list[TaskStep] = [
            TaskStep(
                id=f"{self.plan_id}-inspect",
                type=StepType.INSPECT,
                description="Recheck plan preconditions.",
                action={"plan_id": self.plan_id, "revision_hash": self.revision_hash},
            ),
            TaskStep(
                id=f"{self.plan_id}-reserve",
                type=StepType.RESERVE_MATERIALS,
                description="Reserve the plan area, workers, and materials.",
                action={
                    "plan_id": self.plan_id,
                    "revision_hash": self.revision_hash,
                    "items": dict(self.required_items),
                    "area": _preview_bounds(self.entity_previews, self.anchor),
                },
            ),
        ]
        if self.required_items:
            steps.append(
                TaskStep(
                    id=f"{self.plan_id}-withdraw",
                    type=StepType.WITHDRAW,
                    description="Withdraw reserved construction materials.",
                    action={"items": dict(self.required_items)},
                )
            )
        for action in self.actions:
            if action.type in {
                "build",
                "register_input",
                "register_fluid",
                "register_supply",
                "set_station_name",
                "fuel_train",
                "configure_train",
                "launch_rocket",
            } and action.payload.get(
                "position"
            ):
                steps.append(
                    TaskStep(
                        id=f"move-{action.id}",
                        type=StepType.MOVE,
                        description=f"Move into reach for {action.description.lower()}",
                        action={
                            "position": dict(action.payload["position"]),
                            "plan_id": self.plan_id,
                            "revision_hash": self.revision_hash,
                            "idempotency_key": f"{self.revision_hash}:move:{action.id}",
                        },
                    )
                )
            try:
                step_type = StepType(action.type)
            except ValueError:
                step_type = StepType.CHAT
            steps.append(
                TaskStep(
                    id=action.id,
                    type=step_type,
                    description=action.description,
                    action={
                        **action.payload,
                        "plan_id": self.plan_id,
                        "revision_hash": self.revision_hash,
                        "risk": action.risk.value,
                        "idempotency_key": action.idempotency_key or f"{self.revision_hash}:{action.id}",
                    },
                )
            )
        steps.append(
            TaskStep(
                id=f"{self.plan_id}-verify",
                type=StepType.VERIFY,
                description="Verify the approved goal against the live factory.",
                action={
                    "plan_id": self.plan_id,
                    "revision_hash": self.revision_hash,
                    "criteria": list(self.acceptance_criteria),
                    "expected_metrics": dict(self.expected_metrics),
                    "verification": (
                        self.verification.to_dict() if self.verification else {}
                    ),
                },
            )
        )
        return CompanionTask(
            id=f"fc-task-{self.goal.created_event_id or self.plan_id}",
            title=self.title,
            skill="procedural",
            goal=self.goal.text,
            force=self.goal.force,
            surface=self.goal.surface,
            target_player=self.goal.player_index,
            status=TaskStatus.AWAITING_APPROVAL,
            steps=steps,
            created_event_id=self.goal.created_event_id,
            acceptance_criteria=list(self.acceptance_criteria),
            required_items=dict(self.required_items),
            anchor=self.anchor,
            plan_id=self.plan_id,
            revision_hash=self.revision_hash,
            owner_player=self.goal.player_index,
            mission_id=self.mission_id,
            mission_stage_id=self.mission_stage_id,
            mission_envelope_hash=self.mission_envelope_hash,
            verification=self.verification.to_dict() if self.verification else {},
        )

    def _canonical_dict(self) -> dict[str, Any]:
        data = {
            "protocol_version": 2,
            "plan_id": self.plan_id,
            "revision": self.revision,
            "goal": self.goal.to_dict(),
            "title": self.title,
            "summary": self.summary,
            "actions": [item.to_dict() for item in self.actions],
            "entity_previews": [dict(item) for item in self.entity_previews],
            "tile_previews": [dict(item) for item in self.tile_previews],
            "required_items": dict(self.required_items),
            "acceptance_criteria": list(self.acceptance_criteria),
            "risk": self.risk.to_dict(),
            "anchor": {"x": float(self.anchor.x), "y": float(self.anchor.y)},
            "expected_metrics": dict(self.expected_metrics),
            "planner_version": self.planner_version,
            "input_endpoints": [item.to_dict() for item in self.input_endpoints],
            "work_packages": [item.to_dict() for item in self.work_packages],
            "verification": self.verification.to_dict() if self.verification else None,
        }
        if self.revision_schema >= 2:
            data.update(
                {
                    "revision_schema": self.revision_schema,
                    "production_blocks": [
                        item.to_dict() for item in self.production_blocks
                    ],
                    "material_flows": [
                        item.to_dict() for item in self.material_flows
                    ],
                    "input_allocations": [
                        item.to_dict() for item in self.input_allocations
                    ],
                }
            )
        if self.revision_schema >= 3:
            data.update(
                {
                    "mission_id": self.mission_id,
                    "mission_stage_id": self.mission_stage_id,
                    "mission_envelope_hash": self.mission_envelope_hash,
                    "mission_quote": dict(self.mission_quote),
                }
            )
        if self.revision_schema >= 4:
            data.update(
                {
                    "fluid_endpoints": [
                        item.to_dict() for item in self.fluid_endpoints
                    ],
                    "fluid_allocations": [
                        item.to_dict() for item in self.fluid_allocations
                    ],
                }
            )
        if self.revision_schema >= 5:
            data["layout_contract"] = (
                self.layout_contract.to_dict()
                if self.layout_contract is not None
                else None
            )
        return data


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


def _preview_bounds(previews: tuple[dict[str, Any], ...], anchor: Position) -> dict[str, float]:
    positions = [Position.from_dict(item.get("position")) for item in previews]
    if not positions:
        positions = [anchor]
    return {
        "left_top_x": min(position.x for position in positions) - 2,
        "left_top_y": min(position.y for position in positions) - 2,
        "right_bottom_x": max(position.x for position in positions) + 2,
        "right_bottom_y": max(position.y for position in positions) + 2,
    }
