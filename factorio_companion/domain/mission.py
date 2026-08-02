"""Canonical mission aggregate and envelope values."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from typing import Any, TypeAlias

from .actions import MaterialAmount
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
from .immutable import FrozenMap
from .json_values import FrozenJsonObject, freeze_json_object

WireValue: TypeAlias = Any


@dataclass(frozen=True)
class MissionSpec:
    id: str
    objective: str
    title: str
    owner_player: int
    force: str
    created_event_id: int = 0
    preferred_surfaces: tuple[str, ...] = ("nauvis",)
    constraints: FrozenJsonObject = field(default_factory=FrozenJsonObject)
    completion_metrics: FrozenMap[str, float] = field(default_factory=FrozenMap)
    catalog_profile: str = ""
    catalog_profile_hash: str = ""
    architecture: FactoryArchitecture = FactoryArchitecture.AUTO
    completion_policy: str = ""
    linked_military_mission_id: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "constraints", freeze_json_object(self.constraints))
        object.__setattr__(
            self,
            "completion_metrics",
            FrozenMap(self.completion_metrics),
        )

    @classmethod
    def from_dict(cls, data: dict[str, WireValue]) -> MissionSpec:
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
            constraints=freeze_json_object(dict(data.get("constraints") or {})),
            completion_metrics=FrozenMap(
                (str(name), float(value))
                for name, value in (data.get("completion_metrics") or {}).items()
            ),
            catalog_profile=str(data.get("catalog_profile", "")),
            catalog_profile_hash=str(data.get("catalog_profile_hash", "")),
            architecture=FactoryArchitecture(
                str(data.get("architecture", FactoryArchitecture.AUTO.value))
            ),
            completion_policy=str(data.get("completion_policy", "")),
            linked_military_mission_id=str(data.get("linked_military_mission_id", "")),
        )

    def to_dict(self) -> dict[str, WireValue]:
        return {
            "id": self.id,
            "objective": self.objective,
            "title": self.title,
            "owner_player": self.owner_player,
            "force": self.force,
            "created_event_id": self.created_event_id,
            "preferred_surfaces": list(self.preferred_surfaces),
            "constraints": self.constraints.to_dict(),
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
    expansion_zones: tuple[FrozenJsonObject, ...]
    allowed_actions: tuple[str, ...] = (
        "construction",
        "configuration",
        "research",
    )
    max_risk: RiskLevel = RiskLevel.MEDIUM
    material_budget: FrozenMap[str, int] = field(default_factory=FrozenMap)
    power_budget_kw: float = 0.0
    area_budget_tiles: float = 0.0
    tolerance: float = 0.15
    allow_deconstruction: bool = False
    allow_military: bool = False
    allow_cross_surface: bool = False
    envelope_schema: int = 1
    catalog_profile_hash: str = ""
    architecture: FactoryArchitecture = FactoryArchitecture.AUTO
    module_template_versions: FrozenMap[str, int] = field(default_factory=FrozenMap)
    rail_standard: str = ""
    research_closure_hash: str = ""
    stock_targets_hash: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "expansion_zones",
            tuple(freeze_json_object(value) for value in self.expansion_zones),
        )
        object.__setattr__(self, "material_budget", FrozenMap(self.material_budget))
        object.__setattr__(
            self,
            "module_template_versions",
            FrozenMap(self.module_template_versions),
        )

    @property
    def envelope_hash(self) -> str:
        encoded = json.dumps(
            self._canonical_dict(),
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @classmethod
    def from_dict(cls, data: dict[str, WireValue]) -> MissionEnvelope:
        return cls(
            mission_id=str(data.get("mission_id", "")),
            owner_player=int(data.get("owner_player", 0)),
            force=str(data.get("force", "player")),
            approved_surfaces=tuple(
                str(value) for value in data.get("approved_surfaces", [])
            ),
            expansion_zones=tuple(
                freeze_json_object(dict(value))
                for value in data.get("expansion_zones", [])
            ),
            allowed_actions=tuple(
                str(value)
                for value in data.get(
                    "allowed_actions",
                    ["construction", "configuration", "research"],
                )
            ),
            max_risk=RiskLevel(str(data.get("max_risk", RiskLevel.MEDIUM.value))),
            material_budget=FrozenMap(
                (str(name), int(value))
                for name, value in (data.get("material_budget") or {}).items()
            ),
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
            module_template_versions=FrozenMap(
                (str(name), int(value))
                for name, value in (data.get("module_template_versions") or {}).items()
            ),
            rail_standard=str(data.get("rail_standard", "")),
            research_closure_hash=str(data.get("research_closure_hash", "")),
            stock_targets_hash=str(data.get("stock_targets_hash", "")),
        )

    def to_dict(self) -> dict[str, WireValue]:
        data = self._canonical_dict()
        data["envelope_hash"] = self.envelope_hash
        return data

    def _canonical_dict(self) -> dict[str, WireValue]:
        data = {
            "mission_id": self.mission_id,
            "owner_player": self.owner_player,
            "force": self.force,
            "approved_surfaces": list(self.approved_surfaces),
            "expansion_zones": [
                value.to_dict() for value in self.expansion_zones
            ],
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
    def from_dict(cls, data: dict[str, WireValue] | None) -> MissionGrant | None:
        if not data:
            return None
        return cls(
            mission_id=str(data.get("mission_id", "")),
            envelope_hash=str(data.get("envelope_hash", "")),
            owner_player=int(data.get("owner_player", 0)),
            tick=int(data.get("tick", 0)),
            status=str(data.get("status", "active")),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
    verification: FrozenJsonObject = field(default_factory=FrozenJsonObject)
    strategy_id: str = ""
    capability_fingerprint: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "verification",
            freeze_json_object(self.verification),
        )

    @classmethod
    def from_dict(cls, data: dict[str, WireValue]) -> MissionStage:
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
            verification=freeze_json_object(
                dict(data.get("verification") or {})
            ),
            strategy_id=str(data.get("strategy_id", "")),
            capability_fingerprint=str(data.get("capability_fingerprint", "")),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
            "verification": self.verification.to_dict(),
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
    consumed_materials: FrozenMap[str, int] = field(default_factory=FrozenMap)
    consumed_power_kw: float = 0.0
    consumed_area_tiles: float = 0.0
    input_allocations: FrozenMap[str, float] = field(default_factory=FrozenMap)
    fluid_allocations: FrozenMap[str, float] = field(default_factory=FrozenMap)
    active_plan_ids: tuple[str, ...] = ()
    capability_fingerprint: str = ""
    blocker: str = ""
    revision: int = 1
    catalog_ledger: CatalogLedger | None = None
    architecture_quotes: tuple[ArchitectureQuote, ...] = ()
    module_instances: tuple[ModuleInstance, ...] = ()
    rail_network_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "consumed_materials",
            FrozenMap(self.consumed_materials),
        )
        object.__setattr__(
            self,
            "input_allocations",
            FrozenMap(self.input_allocations),
        )
        object.__setattr__(
            self,
            "fluid_allocations",
            FrozenMap(self.fluid_allocations),
        )

    @property
    def id(self) -> str:
        return self.spec.id

    @property
    def objective(self) -> str:
        return self.spec.objective

    @property
    def owner_player(self) -> int:
        return self.spec.owner_player

    @property
    def force(self) -> str:
        return self.spec.force

    @property
    def envelope_hash(self) -> str:
        return self.envelope.envelope_hash

    @property
    def power_budget_kw(self) -> float:
        return self.envelope.power_budget_kw

    @property
    def area_budget_tiles(self) -> float:
        return self.envelope.area_budget_tiles

    @property
    def approved_surfaces(self) -> tuple[str, ...]:
        return self.envelope.approved_surfaces

    @property
    def allowed_actions(self) -> tuple[str, ...]:
        return self.envelope.allowed_actions

    def approve(self, grant: MissionGrant) -> MissionState:
        if self.status != MissionStatus.AWAITING_APPROVAL:
            raise ValueError("only an awaiting mission can be approved")
        if grant.envelope_hash != self.envelope_hash:
            raise ValueError("mission grant does not match the envelope")
        first = next(
            stage for stage in self.stages if stage.status == MissionStageStatus.PENDING
        )
        stages = tuple(
            replace(stage, status=MissionStageStatus.PLANNING)
            if stage.id == first.id
            else stage
            for stage in self.stages
        )
        return replace(
            self,
            grant=grant,
            status=MissionStatus.ACTIVE,
            stages=stages,
            current_stage_id=first.id,
        )

    def consume(self, materials: tuple[MaterialAmount, ...]) -> MissionState:
        if self.status != MissionStatus.ACTIVE:
            raise ValueError("only an active mission may consume its budget")
        consumed = dict(self.consumed_materials)
        for value in materials:
            total = consumed.get(value.name, 0) + value.amount
            if total > self.envelope.material_budget.get(value.name, 0):
                raise ValueError(f"mission budget exceeded for {value.name}")
            consumed[value.name] = total
        return replace(self, consumed_materials=FrozenMap(sorted(consumed.items())))

    def activate_plan(self, plan_id: str) -> MissionState:
        if self.status != MissionStatus.ACTIVE:
            raise ValueError("only an active mission may activate a plan")
        if not plan_id:
            raise ValueError("plan ID is required")
        return replace(
            self,
            active_plan_ids=tuple(dict.fromkeys((*self.active_plan_ids, plan_id))),
        )

    def consume_capacity(self, power_kw: float, area_tiles: float) -> MissionState:
        if self.status != MissionStatus.ACTIVE:
            raise ValueError("only an active mission may consume capacity")
        next_power = self.consumed_power_kw + power_kw
        next_area = self.consumed_area_tiles + area_tiles
        if power_kw < 0 or next_power > self.envelope.power_budget_kw:
            raise ValueError("mission power budget exceeded")
        if area_tiles < 0 or next_area > self.envelope.area_budget_tiles:
            raise ValueError("mission area budget exceeded")
        return replace(
            self,
            consumed_power_kw=next_power,
            consumed_area_tiles=next_area,
        )

    def complete_stage(self, stage_id: str) -> MissionState:
        if self.status != MissionStatus.ACTIVE:
            raise ValueError("only an active mission stage may complete")
        if stage_id != self.current_stage_id:
            raise ValueError("only the current mission stage may complete")
        stages = tuple(
            replace(stage, status=MissionStageStatus.COMPLETE, blockers=())
            if stage.id == stage_id
            else stage
            for stage in self.stages
        )
        next_stage = next(
            (stage for stage in stages if stage.status == MissionStageStatus.PENDING),
            None,
        )
        if next_stage is not None:
            stages = tuple(
                replace(stage, status=MissionStageStatus.PLANNING)
                if stage.id == next_stage.id
                else stage
                for stage in stages
            )
        return replace(
            self,
            stages=stages,
            current_stage_id=next_stage.id if next_stage else "",
            status=MissionStatus.ACTIVE if next_stage else MissionStatus.COMPLETE,
            active_plan_ids=(),
        )

    def block(self, reason: str) -> MissionState:
        if self.status in {MissionStatus.COMPLETE, MissionStatus.CANCELLED}:
            raise ValueError("terminal mission cannot be blocked")
        if not reason:
            raise ValueError("mission blocker is required")
        return replace(self, status=MissionStatus.BLOCKED, blocker=reason)

    def cancel(self) -> MissionState:
        if self.status == MissionStatus.COMPLETE:
            raise ValueError("completed mission cannot be cancelled")
        return replace(
            self,
            status=MissionStatus.CANCELLED,
            active_plan_ids=(),
            blocker="",
        )

    @classmethod
    def from_dict(cls, data: dict[str, WireValue]) -> MissionState:
        envelope_data = dict(data.get("envelope") or {})
        envelope_data["power_budget_kw"] = max(
            float(envelope_data.get("power_budget_kw", 0)),
            float(data.get("consumed_power_kw", 0)),
        )
        envelope_data["area_budget_tiles"] = max(
            float(envelope_data.get("area_budget_tiles", 0)),
            float(data.get("consumed_area_tiles", 0)),
        )
        return cls(
            spec=MissionSpec.from_dict(dict(data.get("spec") or {})),
            envelope=MissionEnvelope.from_dict(envelope_data),
            stages=tuple(
                MissionStage.from_dict(value) for value in data.get("stages", [])
            ),
            grant=MissionGrant.from_dict(data.get("grant")),
            status=MissionStatus(str(data.get("status", MissionStatus.DRAFTED.value))),
            current_stage_id=str(data.get("current_stage_id", "")),
            consumed_materials=FrozenMap(
                (str(name), int(value))
                for name, value in (data.get("consumed_materials") or {}).items()
            ),
            consumed_power_kw=float(data.get("consumed_power_kw", 0)),
            consumed_area_tiles=float(data.get("consumed_area_tiles", 0)),
            input_allocations=FrozenMap(
                (str(endpoint_id), float(rate))
                for endpoint_id, rate in (data.get("input_allocations") or {}).items()
            ),
            fluid_allocations=FrozenMap(
                (str(endpoint_id), float(rate))
                for endpoint_id, rate in (data.get("fluid_allocations") or {}).items()
            ),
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

    def to_dict(self) -> dict[str, WireValue]:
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


Mission = MissionState
