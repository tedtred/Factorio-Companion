from __future__ import annotations

import base64
import hashlib
import importlib
import json
import math
import zlib
from collections import OrderedDict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Generic, TypeVar

from factorio_companion.domain.planning import (
    PlanRevision,
)

from .models import Position
from .planning.catalog import PrototypeCatalog

_ZERO_POSITION = Position(0, 0)

BLUEPRINT_EXCHANGE_VERSION = "0"
FACTORIO_BLUEPRINT_VERSION = (2 << 48) | (0 << 32) | (77 << 16)
RAIL_ENTITY_TYPES = {
    "curved-rail-a",
    "curved-rail-b",
    "elevated-curved-rail-a",
    "elevated-curved-rail-b",
    "elevated-half-diagonal-rail",
    "elevated-straight-rail",
    "half-diagonal-rail",
    "legacy-curved-rail",
    "legacy-straight-rail",
    "rail-ramp",
    "straight-rail",
}
ROLLING_STOCK_ENTITY_TYPES = {
    "artillery-wagon",
    "cargo-wagon",
    "fluid-wagon",
    "locomotive",
}


class BlueprintIRError(ValueError):
    pass


class BlueprintBackendError(RuntimeError):
    pass


@dataclass(frozen=True)
class AABB:
    left: float
    top: float
    right: float
    bottom: float

    def __post_init__(self) -> None:
        if self.right <= self.left or self.bottom <= self.top:
            raise BlueprintIRError("an AABB must have positive width and height")

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def height(self) -> float:
        return self.bottom - self.top

    def intersects(self, other: AABB) -> bool:
        return not (
            self.right <= other.left
            or other.right <= self.left
            or self.bottom <= other.top
            or other.bottom <= self.top
        )

    def translated(self, dx: float, dy: float) -> AABB:
        return AABB(
            self.left + dx,
            self.top + dy,
            self.right + dx,
            self.bottom + dy,
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "left": float(self.left),
            "top": float(self.top),
            "right": float(self.right),
            "bottom": float(self.bottom),
        }


@dataclass(frozen=True)
class BlueprintEntity:
    id: str
    name: str
    position: Position
    direction: int = 0
    recipe: str = ""
    belt_to_ground_type: str = ""
    entity_type: str = ""
    width: int = 1
    height: int = 1
    action_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BlueprintEntity:
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            position=Position.from_dict(data.get("position")),
            direction=int(data.get("direction", 0)),
            recipe=str(data.get("recipe", "")),
            belt_to_ground_type=str(
                data.get("belt_to_ground_type") or data.get("type") or ""
            ),
            entity_type=str(data.get("entity_type", "")),
            width=max(1, int(data.get("width", 1))),
            height=max(1, int(data.get("height", 1))),
            action_id=str(data.get("action_id", "")),
            metadata=dict(data.get("metadata") or {}),
        )

    @property
    def bounds(self) -> AABB:
        return AABB(
            self.position.x - self.width / 2,
            self.position.y - self.height / 2,
            self.position.x + self.width / 2,
            self.position.y + self.height / 2,
        )

    def transformed(
        self,
        *,
        translation: Position = _ZERO_POSITION,
        quarter_turns: int = 0,
        id_prefix: str = "",
    ) -> BlueprintEntity:
        turns = int(quarter_turns) % 4
        position = _rotate_position(self.position, turns)
        width, height = (
            (self.height, self.width) if turns % 2 else (self.width, self.height)
        )
        return replace(
            self,
            id=f"{id_prefix}{self.id}",
            position=Position(
                position.x + translation.x,
                position.y + translation.y,
            ),
            direction=(self.direction + turns * 4) % 16,
            width=width,
            height=height,
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "position": self.position.to_dict(),
            "direction": self.direction,
            "entity_type": self.entity_type,
            "width": self.width,
            "height": self.height,
        }
        if self.recipe:
            data["recipe"] = self.recipe
        if self.belt_to_ground_type:
            data["belt_to_ground_type"] = self.belt_to_ground_type
        if self.action_id:
            data["action_id"] = self.action_id
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        return data


@dataclass(frozen=True)
class BlueprintTile:
    id: str
    name: str
    position: Position

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BlueprintTile:
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            position=Position.from_dict(data.get("position")),
        )

    def transformed(
        self,
        *,
        translation: Position = _ZERO_POSITION,
        quarter_turns: int = 0,
        id_prefix: str = "",
    ) -> BlueprintTile:
        position = _rotate_position(self.position, quarter_turns)
        return replace(
            self,
            id=f"{id_prefix}{self.id}",
            position=Position(
                position.x + translation.x,
                position.y + translation.y,
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "position": self.position.to_dict(),
        }


@dataclass(frozen=True)
class BlueprintWire:
    id: str
    source_entity_id: str
    target_entity_id: str
    color: str = "copper"
    source_connector: int = 1
    target_connector: int = 1

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BlueprintWire:
        return cls(
            id=str(data.get("id", "")),
            source_entity_id=str(data.get("source_entity_id", "")),
            target_entity_id=str(data.get("target_entity_id", "")),
            color=str(data.get("color", "copper")),
            source_connector=int(data.get("source_connector", 1)),
            target_connector=int(data.get("target_connector", 1)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source_entity_id": self.source_entity_id,
            "target_entity_id": self.target_entity_id,
            "color": self.color,
            "source_connector": self.source_connector,
            "target_connector": self.target_connector,
        }


@dataclass(frozen=True)
class BlueprintPort:
    id: str
    material_kind: str
    direction: str
    position: Position
    facing: int
    capacity_per_minute: float
    material_name: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BlueprintPort:
        return cls(
            id=str(data.get("id", "")),
            material_kind=str(data.get("material_kind", "item")),
            direction=str(data.get("direction", "input")),
            position=Position.from_dict(data.get("position")),
            facing=int(data.get("facing", 0)),
            capacity_per_minute=float(data.get("capacity_per_minute", 0)),
            material_name=str(data.get("material_name", "")),
        )

    def transformed(
        self,
        *,
        translation: Position = _ZERO_POSITION,
        quarter_turns: int = 0,
        id_prefix: str = "",
    ) -> BlueprintPort:
        turns = int(quarter_turns) % 4
        position = _rotate_position(self.position, turns)
        return replace(
            self,
            id=f"{id_prefix}{self.id}",
            position=Position(
                position.x + translation.x,
                position.y + translation.y,
            ),
            facing=(self.facing + turns * 4) % 16,
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "material_kind": self.material_kind,
            "direction": self.direction,
            "position": self.position.to_dict(),
            "facing": self.facing,
            "capacity_per_minute": float(self.capacity_per_minute),
        }
        if self.material_name:
            data["material_name"] = self.material_name
        return data


@dataclass(frozen=True)
class BlueprintValidationIssue:
    code: str
    message: str
    entity_ids: tuple[str, ...] = ()
    severity: str = "error"

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "entity_ids": list(self.entity_ids),
            "severity": self.severity,
        }


@dataclass(frozen=True)
class BlueprintValidationReport:
    issues: tuple[BlueprintValidationIssue, ...] = ()

    @property
    def valid(self) -> bool:
        return not any(issue.severity == "error" for issue in self.issues)

    def require(self) -> None:
        if not self.valid:
            raise BlueprintIRError(
                "; ".join(
                    issue.message
                    for issue in self.issues
                    if issue.severity == "error"
                )
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "issues": [issue.to_dict() for issue in self.issues],
        }


T = TypeVar("T")


class SparseSpatialIndex(Generic[T]):
    """Sparse deterministic AABB index used during bounded layout search."""

    def __init__(self, cell_size: int = 8):
        if cell_size <= 0:
            raise ValueError("spatial-index cell size must be positive")
        self.cell_size = int(cell_size)
        self._cells: dict[tuple[int, int], list[str]] = {}
        self._records: dict[str, tuple[AABB, T]] = {}

    def __len__(self) -> int:
        return len(self._records)

    def add(self, record_id: str, bounds: AABB, value: T) -> None:
        if not record_id:
            raise ValueError("spatial-index record ID is required")
        if record_id in self._records:
            raise ValueError(f"duplicate spatial-index record: {record_id}")
        self._records[record_id] = (bounds, value)
        for cell in self._cells_for(bounds):
            self._cells.setdefault(cell, []).append(record_id)

    def remove(self, record_id: str) -> None:
        record = self._records.pop(record_id, None)
        if record is None:
            return
        for cell in self._cells_for(record[0]):
            values = self._cells.get(cell)
            if values is None:
                continue
            values.remove(record_id)
            if not values:
                del self._cells[cell]

    def query(self, bounds: AABB) -> tuple[tuple[str, AABB, T], ...]:
        ids = {
            record_id
            for cell in self._cells_for(bounds)
            for record_id in self._cells.get(cell, ())
        }
        return tuple(
            (record_id, self._records[record_id][0], self._records[record_id][1])
            for record_id in sorted(ids)
            if self._records[record_id][0].intersects(bounds)
        )

    def values(self) -> Iterator[T]:
        for record_id in sorted(self._records):
            yield self._records[record_id][1]

    def _cells_for(self, bounds: AABB) -> tuple[tuple[int, int], ...]:
        epsilon = 1e-9
        left = math.floor(bounds.left / self.cell_size)
        top = math.floor(bounds.top / self.cell_size)
        right = math.floor((bounds.right - epsilon) / self.cell_size)
        bottom = math.floor((bounds.bottom - epsilon) / self.cell_size)
        return tuple(
            (x, y)
            for y in range(top, bottom + 1)
            for x in range(left, right + 1)
        )


@dataclass(frozen=True)
class BlueprintIR:
    label: str
    entities: tuple[BlueprintEntity, ...] = ()
    tiles: tuple[BlueprintTile, ...] = ()
    wires: tuple[BlueprintWire, ...] = ()
    ports: tuple[BlueprintPort, ...] = ()
    description: str = ""
    capability_fingerprint: str = ""
    source_plan_hash: str = ""
    ir_schema: int = 1

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BlueprintIR:
        return cls(
            label=str(data.get("label", "")),
            entities=tuple(
                BlueprintEntity.from_dict(value)
                for value in data.get("entities", [])
            ),
            tiles=tuple(
                BlueprintTile.from_dict(value)
                for value in data.get("tiles", [])
            ),
            wires=tuple(
                BlueprintWire.from_dict(value)
                for value in data.get("wires", [])
            ),
            ports=tuple(
                BlueprintPort.from_dict(value)
                for value in data.get("ports", [])
            ),
            description=str(data.get("description", "")),
            capability_fingerprint=str(
                data.get("capability_fingerprint", "")
            ),
            source_plan_hash=str(data.get("source_plan_hash", "")),
            ir_schema=int(data.get("ir_schema", 1)),
        )

    @property
    def fingerprint(self) -> str:
        canonical = self.to_dict()
        canonical.pop("source_plan_hash", None)
        encoded = json.dumps(
            canonical,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @property
    def bounds(self) -> AABB | None:
        boxes = [entity.bounds for entity in self.entities]
        boxes.extend(
            AABB(
                tile.position.x,
                tile.position.y,
                tile.position.x + 1,
                tile.position.y + 1,
            )
            for tile in self.tiles
        )
        if not boxes:
            return None
        return AABB(
            min(value.left for value in boxes),
            min(value.top for value in boxes),
            max(value.right for value in boxes),
            max(value.bottom for value in boxes),
        )

    def transformed(
        self,
        *,
        translation: Position = _ZERO_POSITION,
        quarter_turns: int = 0,
        id_prefix: str = "",
    ) -> BlueprintIR:
        return replace(
            self,
            entities=tuple(
                entity.transformed(
                    translation=translation,
                    quarter_turns=quarter_turns,
                    id_prefix=id_prefix,
                )
                for entity in self.entities
            ),
            tiles=tuple(
                tile.transformed(
                    translation=translation,
                    quarter_turns=quarter_turns,
                    id_prefix=id_prefix,
                )
                for tile in self.tiles
            ),
            wires=tuple(
                replace(
                    wire,
                    id=f"{id_prefix}{wire.id}",
                    source_entity_id=f"{id_prefix}{wire.source_entity_id}",
                    target_entity_id=f"{id_prefix}{wire.target_entity_id}",
                )
                for wire in self.wires
            ),
            ports=tuple(
                port.transformed(
                    translation=translation,
                    quarter_turns=quarter_turns,
                    id_prefix=id_prefix,
                )
                for port in self.ports
            ),
            source_plan_hash="",
        )

    def validate(
        self,
        catalog: PrototypeCatalog | None = None,
        *,
        available_entities: Iterable[str] = (),
        available_recipes: Iterable[str] = (),
    ) -> BlueprintValidationReport:
        issues: list[BlueprintValidationIssue] = []
        known_available_entities = set(available_entities)
        known_available_recipes = set(available_recipes)
        entity_ids: set[str] = set()
        wire_ids: set[str] = set()
        tile_ids: set[str] = set()
        port_ids: set[str] = set()
        index: SparseSpatialIndex[BlueprintEntity] = SparseSpatialIndex()
        for entity in sorted(self.entities, key=lambda value: value.id):
            if not entity.id or entity.id in entity_ids:
                issues.append(
                    BlueprintValidationIssue(
                        "invalid_entity_id",
                        "Blueprint entity IDs must be nonempty and unique.",
                        (entity.id,),
                    )
                )
            entity_ids.add(entity.id)
            if not entity.name:
                issues.append(
                    BlueprintValidationIssue(
                        "missing_entity_name",
                        f"Blueprint entity {entity.id} has no prototype name.",
                        (entity.id,),
                    )
                )
            if entity.direction < 0 or entity.direction > 15:
                issues.append(
                    BlueprintValidationIssue(
                        "invalid_direction",
                        (
                            f"Blueprint entity {entity.id} has invalid direction "
                            f"{entity.direction}."
                        ),
                        (entity.id,),
                    )
                )
            if entity.belt_to_ground_type not in {"", "input", "output"}:
                issues.append(
                    BlueprintValidationIssue(
                        "invalid_underground_type",
                        (
                            f"Blueprint entity {entity.id} has invalid "
                            "underground endpoint type."
                        ),
                        (entity.id,),
                    )
                )
            if catalog is not None:
                prototype = _catalog_entity(catalog, entity.name)
                if (
                    (
                        (
                            prototype is None
                            and catalog.strict_entities
                        )
                        or (
                            prototype is not None
                            and not prototype.available
                        )
                    )
                    and entity.name not in known_available_entities
                ):
                    issues.append(
                        BlueprintValidationIssue(
                            "unavailable_entity",
                            (
                                f"Blueprint entity {entity.id} uses unavailable "
                                f"prototype {entity.name}."
                            ),
                            (entity.id,),
                        )
                    )
                if (
                    entity.recipe
                    and entity.recipe not in catalog.recipes
                    and entity.recipe not in known_available_recipes
                ):
                    issues.append(
                        BlueprintValidationIssue(
                            "unavailable_recipe",
                            (
                                f"Blueprint entity {entity.id} uses unavailable "
                                f"recipe {entity.recipe}."
                            ),
                            (entity.id,),
                        )
                    )
            for other_id, _other_bounds, other in index.query(entity.bounds):
                if _overlap_is_legal(entity, other):
                    continue
                issues.append(
                    BlueprintValidationIssue(
                        "entity_collision",
                        (
                            f"Blueprint entities {other_id} and {entity.id} "
                            "have overlapping deterministic footprints."
                        ),
                        (other_id, entity.id),
                    )
                )
            if entity.id and entity.id not in index._records:
                index.add(entity.id, entity.bounds, entity)

        tile_positions: dict[tuple[float, float], str] = {}
        for tile in sorted(self.tiles, key=lambda value: value.id):
            if not tile.id or tile.id in tile_ids:
                issues.append(
                    BlueprintValidationIssue(
                        "invalid_tile_id",
                        "Blueprint tile IDs must be nonempty and unique.",
                        (tile.id,),
                    )
                )
            tile_ids.add(tile.id)
            key = (tile.position.x, tile.position.y)
            if key in tile_positions:
                issues.append(
                    BlueprintValidationIssue(
                        "duplicate_tile",
                        (
                            f"Blueprint tiles {tile_positions[key]} and {tile.id} "
                            "occupy the same position."
                        ),
                        (tile_positions[key], tile.id),
                    )
                )
            tile_positions[key] = tile.id

        for port in self.ports:
            if not port.id or port.id in port_ids:
                issues.append(
                    BlueprintValidationIssue(
                        "invalid_port_id",
                        "Blueprint port IDs must be nonempty and unique.",
                        (port.id,),
                    )
                )
            port_ids.add(port.id)
            if port.material_kind not in {"item", "fluid", "power", "rail"}:
                issues.append(
                    BlueprintValidationIssue(
                        "invalid_port_kind",
                        f"Blueprint port {port.id} has an invalid material kind.",
                        (port.id,),
                    )
                )
            if port.direction not in {"input", "output", "bidirectional"}:
                issues.append(
                    BlueprintValidationIssue(
                        "invalid_port_direction",
                        f"Blueprint port {port.id} has an invalid direction.",
                        (port.id,),
                    )
                )
            if port.capacity_per_minute <= 0:
                issues.append(
                    BlueprintValidationIssue(
                        "invalid_port_capacity",
                        f"Blueprint port {port.id} has no positive capacity.",
                        (port.id,),
                    )
                )

        for wire in self.wires:
            if not wire.id or wire.id in wire_ids:
                issues.append(
                    BlueprintValidationIssue(
                        "invalid_wire_id",
                        "Blueprint wire IDs must be nonempty and unique.",
                        (wire.source_entity_id, wire.target_entity_id),
                    )
                )
            wire_ids.add(wire.id)
            missing = tuple(
                value
                for value in (
                    wire.source_entity_id,
                    wire.target_entity_id,
                )
                if value not in entity_ids
            )
            if missing:
                issues.append(
                    BlueprintValidationIssue(
                        "missing_wire_entity",
                        (
                            f"Blueprint wire {wire.id} references unknown "
                            f"entities: {', '.join(missing)}."
                        ),
                        missing,
                    )
                )
            if wire.color not in {"copper", "red", "green"}:
                issues.append(
                    BlueprintValidationIssue(
                        "invalid_wire_color",
                        f"Blueprint wire {wire.id} has invalid color {wire.color}.",
                        (
                            wire.source_entity_id,
                            wire.target_entity_id,
                        ),
                    )
                )
        return BlueprintValidationReport(tuple(issues))

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "ir_schema": self.ir_schema,
            "label": self.label,
            "entities": [
                value.to_dict()
                for value in sorted(self.entities, key=lambda item: item.id)
            ],
            "tiles": [
                value.to_dict()
                for value in sorted(self.tiles, key=lambda item: item.id)
            ],
            "wires": [
                value.to_dict()
                for value in sorted(self.wires, key=lambda item: item.id)
            ],
            "ports": [
                value.to_dict()
                for value in sorted(self.ports, key=lambda item: item.id)
            ],
        }
        if self.description:
            data["description"] = self.description
        if self.capability_fingerprint:
            data["capability_fingerprint"] = self.capability_fingerprint
        if self.source_plan_hash:
            data["source_plan_hash"] = self.source_plan_hash
        return data


@dataclass(frozen=True)
class BlueprintTemplate:
    id: str
    version: int
    ir: BlueprintIR

    @property
    def fingerprint(self) -> str:
        encoded = json.dumps(
            {
                "id": self.id,
                "version": self.version,
                "ir": self.ir.to_dict(),
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def instantiate(
        self,
        instance_id: str,
        position: Position,
        *,
        quarter_turns: int = 0,
    ) -> BlueprintIR:
        if not instance_id:
            raise BlueprintIRError("template instance ID is required")
        return self.ir.transformed(
            translation=position,
            quarter_turns=quarter_turns,
            id_prefix=f"{instance_id}:",
        )


U = TypeVar("U")


class DeterministicTemplateCache(Generic[U]):
    def __init__(self, max_entries: int = 128):
        if max_entries <= 0:
            raise ValueError("template-cache size must be positive")
        self.max_entries = int(max_entries)
        self._values: OrderedDict[str, U] = OrderedDict()

    @staticmethod
    def key(
        capability_fingerprint: str,
        template_id: str,
        template_version: int,
        inputs: dict[str, Any] | None = None,
    ) -> str:
        encoded = json.dumps(
            {
                "capability_fingerprint": capability_fingerprint,
                "template_id": template_id,
                "template_version": int(template_version),
                "inputs": inputs or {},
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def get(self, key: str) -> U | None:
        value = self._values.pop(key, None)
        if value is not None:
            self._values[key] = value
        return value

    def put(self, key: str, value: U) -> None:
        self._values.pop(key, None)
        self._values[key] = value
        while len(self._values) > self.max_entries:
            self._values.popitem(last=False)

    def clear(self) -> None:
        self._values.clear()


class PlanBlueprintCompiler:
    """Converts immutable build actions to backend-neutral blueprint geometry."""

    def compile(
        self,
        plan: PlanRevision,
        catalog: PrototypeCatalog,
        *,
        capability_fingerprint: str = "",
        available_entities: Iterable[str] = (),
        available_recipes: Iterable[str] = (),
    ) -> BlueprintIR:
        entities: list[BlueprintEntity] = []
        tiles = tuple(
            BlueprintTile(
                id=str(value.get("id") or f"tile-{index:05d}"),
                name=str(value.get("name", "")),
                position=Position.from_dict(value.get("position")),
            )
            for index, value in enumerate(plan.tile_previews, 1)
            if value.get("name") and value.get("position")
        )
        for action in plan.actions:
            if action.type != "build":
                continue
            payload = action.payload
            name = str(payload.get("entity", ""))
            if not name or payload.get("position") is None:
                continue
            prototype = _catalog_entity(catalog, name)
            width = prototype.width if prototype is not None else 1
            height = prototype.height if prototype is not None else 1
            footprint = payload.get("footprint")
            if isinstance(footprint, Mapping):
                # A planner that knows the facing states the tiles it really
                # takes: a turned boiler is not as wide as it is tall, and an
                # offshore pump reaches out over the water, not onto its pipe.
                width = max(1, int(footprint.get("width", width)))
                height = max(1, int(footprint.get("height", height)))
            entity_type = (
                str(
                    getattr(
                        prototype,
                        "type",
                        getattr(prototype, "entity_type", ""),
                    )
                )
                if prototype is not None
                else ""
            )
            metadata = {
                key: payload[key]
                for key in (
                    "block_id",
                    "flow_id",
                    "port_id",
                    "role",
                    "station_name",
                    "filter_item",
                )
                if payload.get(key) not in {None, ""}
            }
            entities.append(
                BlueprintEntity(
                    id=action.id,
                    name=name,
                    position=Position.from_dict(payload.get("position")),
                    direction=int(payload.get("direction", 0)),
                    recipe=str(payload.get("recipe", "")),
                    belt_to_ground_type=str(
                        payload.get("belt_to_ground_type", "")
                    ),
                    entity_type=entity_type,
                    width=width,
                    height=height,
                    action_id=action.id,
                    metadata=metadata,
                )
            )
        ir = BlueprintIR(
            label=plan.title or plan.plan_id,
            description=plan.summary,
            entities=tuple(entities),
            tiles=tiles,
            capability_fingerprint=capability_fingerprint,
            source_plan_hash=plan.revision_hash,
        )
        ir.validate(
            catalog,
            available_entities=available_entities,
            available_recipes=available_recipes,
        ).require()
        return ir


class NativeBlueprintCodec:
    """Small deterministic codec for diagnostics and player-facing exports."""

    def encode(self, ir: BlueprintIR) -> str:
        ir.validate().require()
        entity_number_by_id = {
            entity.id: index
            for index, entity in enumerate(
                sorted(ir.entities, key=lambda value: value.id),
                1,
            )
        }
        entities: list[dict[str, Any]] = []
        wires_by_entity: dict[str, list[BlueprintWire]] = {}
        for wire in ir.wires:
            wires_by_entity.setdefault(wire.source_entity_id, []).append(wire)
            wires_by_entity.setdefault(wire.target_entity_id, []).append(wire)
        for entity in sorted(ir.entities, key=lambda value: value.id):
            encoded: dict[str, Any] = {
                "entity_number": entity_number_by_id[entity.id],
                "name": entity.name,
                "position": entity.position.to_dict(),
            }
            if entity.direction:
                encoded["direction"] = entity.direction
            if entity.recipe:
                encoded["recipe"] = entity.recipe
            if entity.belt_to_ground_type:
                encoded["type"] = entity.belt_to_ground_type
            connections = _encode_wire_connections(
                entity.id,
                wires_by_entity.get(entity.id, ()),
                entity_number_by_id,
            )
            if connections:
                encoded["connections"] = connections
            entities.append(encoded)
        blueprint: dict[str, Any] = {
            "item": "blueprint",
            "label": ir.label or "Factorio Companion plan",
            "version": FACTORIO_BLUEPRINT_VERSION,
            "entities": entities,
        }
        if ir.description:
            blueprint["description"] = ir.description
        if ir.tiles:
            blueprint["tiles"] = [
                {
                    "name": tile.name,
                    "position": tile.position.to_dict(),
                }
                for tile in sorted(ir.tiles, key=lambda value: value.id)
            ]
        payload = json.dumps(
            {"blueprint": blueprint},
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return BLUEPRINT_EXCHANGE_VERSION + base64.b64encode(
            zlib.compress(payload, 9)
        ).decode("ascii")

    def decode(self, value: str) -> dict[str, Any]:
        if not value or value[0] != BLUEPRINT_EXCHANGE_VERSION:
            raise BlueprintIRError("unsupported Factorio blueprint exchange version")
        try:
            raw = base64.b64decode(value[1:], validate=True)
            decoded = zlib.decompress(raw)
            result = json.loads(decoded.decode("utf-8"))
        except (ValueError, zlib.error, json.JSONDecodeError) as exc:
            raise BlueprintIRError("invalid Factorio blueprint exchange string") from exc
        if not isinstance(result, dict) or "blueprint" not in result:
            raise BlueprintIRError("exchange string does not contain a blueprint")
        return result


class DraftsmanBlueprintAdapter:
    """Optional static validation/export backend.

    Draftsman is intentionally imported lazily. The live Factorio catalog and
    Factorio-side validation remain authoritative.
    """

    package_name = "draftsman"

    @property
    def available(self) -> bool:
        try:
            importlib.import_module(self.package_name)
        except ImportError:
            return False
        return True

    def version(self) -> str:
        if not self.available:
            return ""
        module = importlib.import_module(self.package_name)
        return str(getattr(module, "__version__", "unknown"))

    def encode(self, ir: BlueprintIR) -> str:
        ir.validate().require()
        if not self.available:
            raise BlueprintBackendError(
                "factorio-draftsman is not installed; use the optional "
                "'blueprint' dependency extra"
            )
        try:
            blueprintable = importlib.import_module(
                "draftsman.blueprintable"
            )
            blueprint = blueprintable.Blueprint()
            blueprint.label = ir.label
            blueprint.description = ir.description
            blueprint.version = (2, 0)
            for entity in sorted(ir.entities, key=lambda value: value.id):
                arguments: dict[str, Any] = {
                    "id": entity.id,
                    "position": (
                        entity.position.x,
                        entity.position.y,
                    ),
                }
                if entity.direction:
                    arguments["direction"] = entity.direction
                if entity.recipe:
                    arguments["recipe"] = entity.recipe
                if entity.belt_to_ground_type:
                    arguments["type"] = entity.belt_to_ground_type
                blueprint.entities.append(entity.name, **arguments)
            return str(blueprint.to_string(version=(2, 0)))
        except Exception as exc:
            raise BlueprintBackendError(
                f"Draftsman could not encode the deterministic IR: {exc}"
            ) from exc


def _catalog_entity(catalog: PrototypeCatalog, name: str) -> Any | None:
    return catalog.entities.get(name) or catalog.machines.get(name)


def _rotate_position(position: Position, quarter_turns: int) -> Position:
    turns = int(quarter_turns) % 4
    if turns == 0:
        return position
    if turns == 1:
        return Position(-position.y, position.x)
    if turns == 2:
        return Position(-position.x, -position.y)
    return Position(position.y, -position.x)


def _overlap_is_legal(
    left: BlueprintEntity,
    right: BlueprintEntity,
) -> bool:
    for endpoint, segment in ((left, right), (right, left)):
        if (
            segment.entity_type in {"pipe", "pipe-to-ground"}
            and segment.metadata.get("template_role")
            == "inter-port-route"
            and any(
                Position.from_dict(value) == segment.position
                for value in endpoint.metadata.get(
                    "legal_fluid_connection_positions",
                    (),
                )
            )
        ):
            return True
    if (
        left.entity_type in RAIL_ENTITY_TYPES
        and right.entity_type in RAIL_ENTITY_TYPES
    ):
        return not (
            left.name == right.name
            and left.position == right.position
            and left.direction == right.direction
        )
    return (
        left.entity_type in RAIL_ENTITY_TYPES
        and right.entity_type in ROLLING_STOCK_ENTITY_TYPES
    ) or (
        right.entity_type in RAIL_ENTITY_TYPES
        and left.entity_type in ROLLING_STOCK_ENTITY_TYPES
    )


def _encode_wire_connections(
    entity_id: str,
    wires: Iterable[BlueprintWire],
    entity_number_by_id: dict[str, int],
) -> dict[str, Any]:
    connections: dict[str, dict[str, list[dict[str, int]]]] = {}
    for wire in sorted(wires, key=lambda value: value.id):
        source = wire.source_entity_id == entity_id
        connector = (
            wire.source_connector if source else wire.target_connector
        )
        target_id = (
            wire.target_entity_id if source else wire.source_entity_id
        )
        target_connector = (
            wire.target_connector if source else wire.source_connector
        )
        target_number = entity_number_by_id.get(target_id)
        if target_number is None:
            continue
        color = "Cu0" if wire.color == "copper" else wire.color
        connections.setdefault(str(connector), {}).setdefault(
            color,
            [],
        ).append(
            {
                "entity_id": target_number,
                "circuit_id": target_connector,
            }
        )
    return connections
