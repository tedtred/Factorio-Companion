from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from .enums import (
    FactoryArchitecture,
    MissionStageStatus,
    MissionStatus,
    RiskLevel,
)
from .factory import (
    ArchitectureQuote,
    CatalogLedger,
    ModuleInstance,
)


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
    def from_dict(cls, data: dict[str, Any]) -> MissionSpec:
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
            linked_military_mission_id=str(data.get("linked_military_mission_id", "")),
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
    def from_dict(cls, data: dict[str, Any]) -> MissionEnvelope:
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
            catalog_profile_hash=str(data.get("catalog_profile_hash", "")),
            architecture=FactoryArchitecture(
                str(data.get("architecture", FactoryArchitecture.AUTO.value))
            ),
            module_template_versions={
                str(name): int(value)
                for name, value in (data.get("module_template_versions") or {}).items()
            },
            rail_standard=str(data.get("rail_standard", "")),
            research_closure_hash=str(data.get("research_closure_hash", "")),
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
                    "module_template_versions": dict(self.module_template_versions),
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
    def from_dict(cls, data: dict[str, Any] | None) -> MissionGrant | None:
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
    def from_dict(cls, data: dict[str, Any]) -> MissionStage:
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
    def from_dict(cls, data: dict[str, Any]) -> MissionState:
        return cls(
            spec=MissionSpec.from_dict(dict(data.get("spec") or {})),
            envelope=MissionEnvelope.from_dict(dict(data.get("envelope") or {})),
            stages=tuple(
                MissionStage.from_dict(value) for value in data.get("stages", [])
            ),
            grant=MissionGrant.from_dict(data.get("grant")),
            status=MissionStatus(str(data.get("status", MissionStatus.DRAFTED.value))),
            current_stage_id=str(data.get("current_stage_id", "")),
            consumed_materials={
                str(name): int(value)
                for name, value in (data.get("consumed_materials") or {}).items()
            },
            consumed_power_kw=float(data.get("consumed_power_kw", 0)),
            consumed_area_tiles=float(data.get("consumed_area_tiles", 0)),
            input_allocations={
                str(endpoint_id): float(rate)
                for endpoint_id, rate in (data.get("input_allocations") or {}).items()
            },
            fluid_allocations={
                str(endpoint_id): float(rate)
                for endpoint_id, rate in (data.get("fluid_allocations") or {}).items()
            },
            active_plan_ids=tuple(
                str(value) for value in data.get("active_plan_ids", [])
            ),
            capability_fingerprint=str(data.get("capability_fingerprint", "")),
            blocker=str(data.get("blocker", "")),
            revision=int(data.get("revision", 1)),
            catalog_ledger=CatalogLedger.from_dict(data.get("catalog_ledger")),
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
