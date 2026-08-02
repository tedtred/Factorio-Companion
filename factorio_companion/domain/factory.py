"""Canonical factory architecture, catalog, module, and rail values."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, TypeAlias

from factorio_companion.models import Position

from .enums import (
    FactoryArchitecture,
)
from .immutable import FrozenMap
from .json_values import FrozenJsonObject, freeze_json_object
from .technology import (
    TechnologySpec,
)

WireValue: TypeAlias = Any


@dataclass(frozen=True)
class LegacyPrototypeMap:
    legacy_name: str
    current_name: str
    prototype_type: str
    mapping_kind: str = "exact"
    rationale: str = ""
    behavior_check: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, WireValue]) -> LegacyPrototypeMap:
        return cls(
            legacy_name=str(data.get("legacy_name", "")),
            current_name=str(data.get("current_name", "")),
            prototype_type=str(data.get("prototype_type", "item")),
            mapping_kind=str(data.get("mapping_kind", "exact")),
            rationale=str(data.get("rationale", "")),
            behavior_check=str(data.get("behavior_check", "")),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
    def from_dict(cls, data: dict[str, WireValue]) -> CatalogTarget:
        return cls(
            item=str(data.get("item", "")),
            target_kind=str(data.get("target_kind", "stock")),
            catalog_id=str(data.get("catalog_id", "")),
            stock_amount=int(data.get("stock_amount", 0)),
            target_rate_per_minute=float(data.get("target_rate_per_minute", 0)),
            minimum_rate_per_minute=float(data.get("minimum_rate_per_minute", 0)),
            stock_class=str(data.get("stock_class", "general")),
            behavior_check=str(data.get("behavior_check", "")),
            permission_class=str(data.get("permission_class", "construction")),
        )

    def to_dict(self) -> dict[str, WireValue]:
        data = {
            "item": self.item,
            "target_kind": self.target_kind,
            "catalog_id": self.catalog_id,
            "stock_amount": self.stock_amount,
            "target_rate_per_minute": float(self.target_rate_per_minute),
            "minimum_rate_per_minute": float(self.minimum_rate_per_minute),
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
    def from_dict(cls, data: dict[str, WireValue]) -> CatalogEntry:
        return cls(
            legacy_name=str(data.get("legacy_name") or data.get("name") or ""),
            current_name=str(
                data.get("current_name")
                or data.get("legacy_name")
                or data.get("name")
                or ""
            ),
            recipe=str(data.get("recipe", "")),
            product_amount=float(data.get("product_amount", 1)),
            technologies=tuple(str(value) for value in data.get("technologies", [])),
            item_group=str(data.get("item_group", "")),
            mechanic_family=str(data.get("mechanic_family", "fixed-recipe")),
            stock_class=str(data.get("stock_class", "general")),
            stack_size=max(1, int(data.get("stack_size", 1))),
            military=bool(data.get("military", False)),
            mapping_kind=str(data.get("mapping_kind", "exact")),
            behavior_check=str(data.get("behavior_check", "")),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
    legacy_technologies: tuple[TechnologySpec, ...] = ()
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
    def from_dict(cls, data: dict[str, WireValue]) -> CatalogProfile:
        return cls(
            id=str(data.get("id", "")),
            source_game_version=str(data.get("source_game_version", "1.0.0")),
            runtime_game_version=str(data.get("runtime_game_version", "2.0.77")),
            difficulty=str(data.get("difficulty", "normal")),
            entries=tuple(
                CatalogEntry.from_dict(value) for value in data.get("entries", [])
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
                str(value) for value in data.get("finite_technologies", [])
            ),
            legacy_technologies=tuple(
                TechnologySpec.from_dict(value)
                for value in data.get("legacy_technologies", [])
            ),
            excluded_prototypes=tuple(
                str(value) for value in data.get("excluded_prototypes", [])
            ),
            declared_hash=str(
                data.get("manifest_hash") or data.get("declared_hash") or ""
            ),
        )

    def to_dict(self) -> dict[str, WireValue]:
        return {
            **self._canonical_dict(),
            "manifest_hash": self.manifest_hash,
        }

    def _canonical_dict(self) -> dict[str, WireValue]:
        return {
            "id": self.id,
            "source_game_version": self.source_game_version,
            "runtime_game_version": self.runtime_game_version,
            "difficulty": self.difficulty,
            "entries": [entry.to_dict() for entry in self.entries],
            "item_mappings": [mapping.to_dict() for mapping in self.item_mappings],
            "technology_mappings": [
                mapping.to_dict() for mapping in self.technology_mappings
            ],
            "finite_technologies": list(self.finite_technologies),
            "legacy_technologies": [
                technology.to_dict() for technology in self.legacy_technologies
            ],
            "excluded_prototypes": list(self.excluded_prototypes),
        }


@dataclass(frozen=True)
class CatalogLedger:
    mission_id: str
    profile_id: str
    profile_hash: str
    targets: tuple[CatalogTarget, ...]
    current_stock: FrozenMap[str, int] = field(default_factory=FrozenMap)
    produced_totals: FrozenMap[str, int] = field(default_factory=FrozenMap)
    behavior_checks: FrozenMap[str, bool] = field(default_factory=FrozenMap)
    researched_technologies: tuple[str, ...] = ()
    completed_items: tuple[str, ...] = ()
    launch_count: int = 0
    final_launch_tick: int = 0
    status: str = "pending"

    def __post_init__(self) -> None:
        object.__setattr__(self, "current_stock", FrozenMap(self.current_stock))
        object.__setattr__(self, "produced_totals", FrozenMap(self.produced_totals))
        object.__setattr__(self, "behavior_checks", FrozenMap(self.behavior_checks))

    @classmethod
    def from_dict(cls, data: dict[str, WireValue] | None) -> CatalogLedger | None:
        if not data:
            return None
        return cls(
            mission_id=str(data.get("mission_id", "")),
            profile_id=str(data.get("profile_id", "")),
            profile_hash=str(data.get("profile_hash", "")),
            targets=tuple(
                CatalogTarget.from_dict(value) for value in data.get("targets", [])
            ),
            current_stock=FrozenMap(
                (str(name), int(value))
                for name, value in (data.get("current_stock") or {}).items()
            ),
            produced_totals=FrozenMap(
                (str(name), int(value))
                for name, value in (data.get("produced_totals") or {}).items()
            ),
            behavior_checks=FrozenMap(
                (str(name), bool(value))
                for name, value in (data.get("behavior_checks") or {}).items()
            ),
            researched_technologies=tuple(
                str(value) for value in data.get("researched_technologies", [])
            ),
            completed_items=tuple(
                str(value) for value in data.get("completed_items", [])
            ),
            launch_count=int(data.get("launch_count", 0)),
            final_launch_tick=int(data.get("final_launch_tick", 0)),
            status=str(data.get("status", "pending")),
        )

    def to_dict(self) -> dict[str, WireValue]:
        return {
            "mission_id": self.mission_id,
            "profile_id": self.profile_id,
            "profile_hash": self.profile_hash,
            "targets": [target.to_dict() for target in self.targets],
            "current_stock": dict(self.current_stock),
            "produced_totals": dict(self.produced_totals),
            "behavior_checks": dict(self.behavior_checks),
            "researched_technologies": list(self.researched_technologies),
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
    def from_dict(cls, data: dict[str, WireValue]) -> ArchitectureQuote:
        return cls(
            architecture=FactoryArchitecture(
                str(data.get("architecture", FactoryArchitecture.AUTO.value))
            ),
            feasible=bool(data.get("feasible", False)),
            transport_cost=float(data.get("transport_cost", 0)),
            footprint_tiles=float(data.get("footprint_tiles", 0)),
            material_cost=int(data.get("material_cost", 0)),
            expansion_headroom=float(data.get("expansion_headroom", 0)),
            power_kw=float(data.get("power_kw", 0)),
            reasons=tuple(str(value) for value in data.get("reasons", [])),
            module_count=int(data.get("module_count", 0)),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
    def from_dict(cls, data: dict[str, WireValue]) -> ModulePort:
        return cls(
            id=str(data.get("id", "")),
            side=str(data.get("side", "north")),
            offset=int(data.get("offset", 0)),
            material_kind=str(data.get("material_kind", "item")),
            direction=str(data.get("direction", "input")),
            capacity_per_minute=float(data.get("capacity_per_minute", 0)),
            material_name=str(data.get("material_name", "")),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
    ports: tuple[FrozenJsonObject, ...]
    rotations: tuple[int, ...] = (0,)
    throughput_per_minute: float = 0.0
    requirements: FrozenJsonObject = field(default_factory=FrozenJsonObject)
    parameters: FrozenJsonObject = field(default_factory=FrozenJsonObject)
    entity_roles: FrozenMap[str, str] = field(default_factory=FrozenMap)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "ports",
            tuple(freeze_json_object(value) for value in self.ports),
        )
        object.__setattr__(
            self,
            "requirements",
            freeze_json_object(self.requirements),
        )
        object.__setattr__(
            self,
            "parameters",
            freeze_json_object(self.parameters),
        )
        object.__setattr__(self, "entity_roles", FrozenMap(self.entity_roles))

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
        data: dict[str, WireValue],
    ) -> GeometryTemplateSpec:
        return cls(
            id=str(data.get("id", "")),
            version=int(data.get("version", 1)),
            capability=str(data.get("capability", "")),
            variant=str(data.get("variant", "")),
            blueprint_string=str(data.get("blueprint_string", "")),
            width=max(1, int(data.get("width", 1))),
            height=max(1, int(data.get("height", 1))),
            service_margin=max(0, int(data.get("service_margin", 0))),
            ports=tuple(
                freeze_json_object(dict(value)) for value in data.get("ports", [])
            ),
            rotations=tuple(int(value) % 4 for value in data.get("rotations", [0])),
            throughput_per_minute=float(data.get("throughput_per_minute", 0)),
            requirements=freeze_json_object(
                dict(data.get("requirements") or {})
            ),
            parameters=freeze_json_object(dict(data.get("parameters") or {})),
            entity_roles=FrozenMap(
                (str(name), str(value))
                for name, value in (data.get("entity_roles") or {}).items()
            ),
        )

    def to_dict(self) -> dict[str, WireValue]:
        return {
            "id": self.id,
            "version": self.version,
            "capability": self.capability,
            "variant": self.variant,
            "blueprint_string": self.blueprint_string,
            "width": self.width,
            "height": self.height,
            "service_margin": self.service_margin,
            "ports": [value.to_dict() for value in self.ports],
            "rotations": list(self.rotations),
            "throughput_per_minute": float(self.throughput_per_minute),
            "requirements": self.requirements.to_dict(),
            "parameters": self.parameters.to_dict(),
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
    port_bindings: FrozenMap[str, str] = field(default_factory=FrozenMap)
    bounds: FrozenMap[str, float] = field(default_factory=FrozenMap)

    def __post_init__(self) -> None:
        object.__setattr__(self, "port_bindings", FrozenMap(self.port_bindings))
        object.__setattr__(self, "bounds", FrozenMap(self.bounds))

    @classmethod
    def from_dict(
        cls,
        data: dict[str, WireValue],
    ) -> GeometryTemplateInstance:
        return cls(
            id=str(data.get("id", "")),
            template_id=str(data.get("template_id", "")),
            template_version=int(data.get("template_version", 1)),
            template_fingerprint=str(data.get("template_fingerprint", "")),
            block_id=str(data.get("block_id", "")),
            position=Position.from_dict(data.get("position")),
            rotation=int(data.get("rotation", 0)) % 4,
            port_bindings=FrozenMap(
                (str(name), str(value))
                for name, value in (data.get("port_bindings") or {}).items()
            ),
            bounds=FrozenMap(
                (str(name), float(value))
                for name, value in (data.get("bounds") or {}).items()
            ),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
            "bounds": {name: float(value) for name, value in self.bounds.items()},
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
    def from_dict(cls, data: dict[str, WireValue]) -> LayoutScore:
        return cls(
            area=float(data.get("area", 0)),
            route_tiles=int(data.get("route_tiles", 0)),
            underground_pairs=int(data.get("underground_pairs", 0)),
            pole_count=int(data.get("pole_count", 0)),
            material_count=int(data.get("material_count", 0)),
            canonical_fingerprint=str(data.get("canonical_fingerprint", "")),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
    routes: tuple[FrozenJsonObject, ...]
    bounds: FrozenMap[str, float]
    production_core_bounds: FrozenMap[str, float]
    score: LayoutScore
    layout_schema: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "routes",
            tuple(freeze_json_object(value) for value in self.routes),
        )
        object.__setattr__(self, "bounds", FrozenMap(self.bounds))
        object.__setattr__(
            self,
            "production_core_bounds",
            FrozenMap(self.production_core_bounds),
        )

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
        data: dict[str, WireValue] | None,
    ) -> LayoutContract | None:
        if not data:
            return None
        return cls(
            compiler_version=str(data.get("compiler_version", "")),
            template_manifest_hash=str(data.get("template_manifest_hash", "")),
            blueprint_ir_fingerprint=str(data.get("blueprint_ir_fingerprint", "")),
            capability_fingerprint=str(data.get("capability_fingerprint", "")),
            world_profile_fingerprint=str(data.get("world_profile_fingerprint", "")),
            site_context_hash=str(data.get("site_context_hash", "")),
            seed=int(data.get("seed", 0)),
            instances=tuple(
                GeometryTemplateInstance.from_dict(value)
                for value in data.get("instances", [])
            ),
            routes=tuple(
                freeze_json_object(dict(value)) for value in data.get("routes", [])
            ),
            bounds=FrozenMap(
                (str(name), float(value))
                for name, value in (data.get("bounds") or {}).items()
            ),
            production_core_bounds=FrozenMap(
                (str(name), float(value))
                for name, value in (data.get("production_core_bounds") or {}).items()
            ),
            score=LayoutScore.from_dict(dict(data.get("score") or {})),
            layout_schema=int(data.get("layout_schema", 1)),
        )

    def to_dict(self) -> dict[str, WireValue]:
        return {
            "layout_schema": self.layout_schema,
            "compiler_version": self.compiler_version,
            "template_manifest_hash": self.template_manifest_hash,
            "blueprint_ir_fingerprint": self.blueprint_ir_fingerprint,
            "capability_fingerprint": self.capability_fingerprint,
            "world_profile_fingerprint": (self.world_profile_fingerprint),
            "site_context_hash": self.site_context_hash,
            "seed": self.seed,
            "instances": [value.to_dict() for value in self.instances],
            "routes": [value.to_dict() for value in self.routes],
            "bounds": {name: float(value) for name, value in self.bounds.items()},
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
    def from_dict(cls, data: dict[str, WireValue]) -> ModuleTemplate:
        return cls(
            id=str(data.get("id", "")),
            version=int(data.get("version", 1)),
            capability=str(data.get("capability", "")),
            width=int(data.get("width", 32)),
            height=int(data.get("height", 32)),
            service_margin=int(data.get("service_margin", 2)),
            ports=tuple(ModulePort.from_dict(value) for value in data.get("ports", [])),
            architectures=tuple(
                FactoryArchitecture(str(value))
                for value in data.get("architectures", [])
            ),
            expansion_cells=int(data.get("expansion_cells", 0)),
            geometry_template_ids=tuple(
                str(value) for value in data.get("geometry_template_ids", [])
            ),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
            data["geometry_template_ids"] = list(self.geometry_template_ids)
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
    port_bindings: FrozenMap[str, str] = field(default_factory=FrozenMap)
    status: str = "planned"

    def __post_init__(self) -> None:
        object.__setattr__(self, "port_bindings", FrozenMap(self.port_bindings))

    @classmethod
    def from_dict(cls, data: dict[str, WireValue]) -> ModuleInstance:
        return cls(
            id=str(data.get("id", "")),
            template_id=str(data.get("template_id", "")),
            template_version=int(data.get("template_version", 1)),
            mission_id=str(data.get("mission_id", "")),
            stage_id=str(data.get("stage_id", "")),
            position=Position.from_dict(data.get("position")),
            rotation=int(data.get("rotation", 0)),
            port_bindings=FrozenMap(
                (str(name), str(value))
                for name, value in (data.get("port_bindings") or {}).items()
            ),
            status=str(data.get("status", "planned")),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
    def from_dict(cls, data: dict[str, WireValue]) -> RailStopContract:
        return cls(
            id=str(data.get("id", "")),
            station_name=str(data.get("station_name", "")),
            role=str(data.get("role", "loading")),
            material_kind=str(data.get("material_kind", "item")),
            material_name=str(data.get("material_name", "")),
            target_rate_per_minute=float(data.get("target_rate_per_minute", 0)),
            train_limit=max(1, int(data.get("train_limit", 1))),
            cargo_filter=str(data.get("cargo_filter", "")),
        )

    def to_dict(self) -> dict[str, WireValue]:
        return {
            "id": self.id,
            "station_name": self.station_name,
            "role": self.role,
            "material_kind": self.material_kind,
            "material_name": self.material_name,
            "target_rate_per_minute": float(self.target_rate_per_minute),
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
    def from_dict(cls, data: dict[str, WireValue]) -> RailService:
        return cls(
            id=str(data.get("id", "")),
            network_id=str(data.get("network_id", "")),
            material_kind=str(data.get("material_kind", "item")),
            material_name=str(data.get("material_name", "")),
            source_id=str(data.get("source_id", "")),
            target_id=str(data.get("target_id", "")),
            target_rate_per_minute=float(data.get("target_rate_per_minute", 0)),
            minimum_rate_per_minute=float(data.get("minimum_rate_per_minute", 0)),
            locomotives=max(1, int(data.get("locomotives", 1))),
            wagons=max(1, int(data.get("wagons", 1))),
            train_count=max(1, int(data.get("train_count", 1))),
            stops=tuple(
                RailStopContract.from_dict(value) for value in data.get("stops", [])
            ),
            status=str(data.get("status", "planned")),
        )

    def to_dict(self) -> dict[str, WireValue]:
        return {
            "id": self.id,
            "network_id": self.network_id,
            "material_kind": self.material_kind,
            "material_name": self.material_name,
            "source_id": self.source_id,
            "target_id": self.target_id,
            "target_rate_per_minute": float(self.target_rate_per_minute),
            "minimum_rate_per_minute": float(self.minimum_rate_per_minute),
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
    def from_dict(cls, data: dict[str, WireValue]) -> RailNetworkSpec:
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
            item_train_locomotives=int(data.get("item_train_locomotives", 1)),
            item_train_wagons=int(data.get("item_train_wagons", 4)),
            fluid_train_locomotives=int(data.get("fluid_train_locomotives", 1)),
            fluid_train_wagons=int(data.get("fluid_train_wagons", 2)),
            services=tuple(
                RailService.from_dict(value) for value in data.get("services", [])
            ),
            reuse_policy=str(data.get("reuse_policy", "validated-only")),
            status=str(data.get("status", "planned")),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
