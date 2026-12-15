"""Canonical immutable factory plan model."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, TypeAlias

from factorio_companion.models import Position

from .action_operations import operation_from_payload
from .actions import Action, MaterialAmount
from .enums import (
    RiskLevel,
)
from .factory import (
    LayoutContract,
)
from .gameplay import (
    FluidEndpoint,
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
)
from .immutable import FrozenMap
from .json_values import FrozenJsonObject, freeze_json_object

WireValue: TypeAlias = Any


@dataclass(frozen=True)
class PlanAction:
    id: str
    type: str
    description: str
    payload: FrozenJsonObject = field(default_factory=FrozenJsonObject)
    mutates_world: bool = True
    risk: RiskLevel = RiskLevel.LOW
    preconditions: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    idempotency_key: str = ""
    _operation: Action = field(init=False, repr=False, compare=False)
    _physical_position: Position | None = field(
        init=False, repr=False, compare=False
    )
    _block_id: str = field(init=False, repr=False, compare=False)
    _cohesion_key: str = field(init=False, repr=False, compare=False)
    _graph_depth: int = field(init=False, repr=False, compare=False)
    _manifest_item: str = field(init=False, repr=False, compare=False)
    _manifest_count: int = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        payload = freeze_json_object(self.payload)
        object.__setattr__(self, "payload", payload)
        object.__setattr__(
            self,
            "_operation",
            operation_from_payload(
                action_id=self.id,
                action_type=self.type,
                idempotency_key=self.idempotency_key,
                depends_on=self.depends_on,
                payload=payload,
            ),
        )
        raw_position = payload.get("position")
        object.__setattr__(
            self,
            "_physical_position",
            Position.from_dict(raw_position) if raw_position else None,
        )
        block_id = str(payload.get("block_id", ""))
        flow_id = str(payload.get("flow_id", ""))
        object.__setattr__(self, "_block_id", block_id)
        object.__setattr__(self, "_cohesion_key", flow_id or block_id)
        raw_graph_depth = payload.get("graph_depth", 0)
        graph_depth = (
            int(raw_graph_depth)
            if isinstance(raw_graph_depth, bool | int | float | str)
            else 0
        )
        object.__setattr__(self, "_graph_depth", graph_depth)
        if self.type == "build":
            manifest_item = str(payload.get("item") or payload.get("entity"))
            manifest_count = 1
        elif self.type == "fuel_train":
            manifest_item = str(payload.get("item") or "coal")
            raw_count = payload.get("count") or 100
            manifest_count = max(
                1,
                int(raw_count)
                if isinstance(raw_count, bool | int | float | str)
                else 100,
            )
        elif self.type == "upgrade_entity":
            manifest_item = str(payload.get("item") or "")
            manifest_count = 1
        elif self.type in {"repair_entity", "load_ammo"}:
            manifest_item = str(payload.get("item") or "")
            raw_count = payload.get("count") or 1
            manifest_count = max(
                1,
                int(raw_count)
                if isinstance(raw_count, bool | int | float | str)
                else 1,
            )
        else:
            manifest_item = ""
            manifest_count = 0
        object.__setattr__(self, "_manifest_item", manifest_item)
        object.__setattr__(self, "_manifest_count", manifest_count)

    @property
    def operation(self) -> Action:
        return self._operation

    @property
    def physical_position(self) -> Position | None:
        return self._physical_position

    @property
    def block_id(self) -> str:
        return self._block_id

    @property
    def cohesion_key(self) -> str:
        return self._cohesion_key

    @property
    def graph_depth(self) -> int:
        return self._graph_depth

    @property
    def manifest_item(self) -> str:
        return self._manifest_item

    @property
    def manifest_count(self) -> int:
        return self._manifest_count

    @classmethod
    def from_dict(cls, data: dict[str, WireValue]) -> PlanAction:
        return cls(
            id=str(data["id"]),
            type=str(data["type"]),
            description=str(data.get("description", "")),
            payload=freeze_json_object(
                dict(data.get("payload") or data.get("action") or {})
            ),
            mutates_world=bool(data.get("mutates_world", True)),
            risk=RiskLevel(str(data.get("risk", RiskLevel.LOW.value))),
            preconditions=tuple(str(value) for value in data.get("preconditions", [])),
            depends_on=tuple(str(value) for value in data.get("depends_on", [])),
            idempotency_key=str(data.get("idempotency_key", "")),
        )

    def to_dict(self) -> dict[str, WireValue]:
        return {
            "id": self.id,
            "type": self.type,
            "description": self.description,
            "payload": self.payload.to_dict(),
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
    required_items: FrozenMap[str, int]
    supply_batches: tuple[tuple[str, ...], ...]
    status: str = "pending"
    assigned_worker: str = ""
    current_batch: int = 0
    current_action: int = 0
    supply_mode: str = "depot"

    def __post_init__(self) -> None:
        object.__setattr__(self, "required_items", FrozenMap(self.required_items))

    @classmethod
    def from_dict(cls, data: dict[str, WireValue]) -> WorkPackage:
        return cls(
            id=str(data.get("id", "")),
            action_ids=tuple(str(value) for value in data.get("action_ids", [])),
            required_items=FrozenMap(
                (str(name), int(count))
                for name, count in (data.get("required_items") or {}).items()
            ),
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

    def to_dict(self) -> dict[str, WireValue]:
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
    input_rates: FrozenMap[str, float]
    output_rates: FrozenMap[str, float]
    port_assignments: tuple[FrozenJsonObject, ...]
    action_ids: tuple[str, ...]
    bounding_box: FrozenMap[str, float]

    def __post_init__(self) -> None:
        object.__setattr__(self, "input_rates", FrozenMap(self.input_rates))
        object.__setattr__(self, "output_rates", FrozenMap(self.output_rates))
        object.__setattr__(
            self,
            "port_assignments",
            tuple(freeze_json_object(value) for value in self.port_assignments),
        )
        object.__setattr__(self, "bounding_box", FrozenMap(self.bounding_box))

    @classmethod
    def from_dict(cls, data: dict[str, WireValue]) -> ProductionBlock:
        return cls(
            id=str(data.get("id", "")),
            recipe=str(data.get("recipe", "")),
            machine=str(data.get("machine", "")),
            machine_count=int(data.get("machine_count", 0)),
            graph_depth=int(data.get("graph_depth", 0)),
            anchor=Position.from_dict(data.get("anchor")),
            input_rates=FrozenMap(
                (str(name), float(rate))
                for name, rate in (data.get("input_rates") or {}).items()
            ),
            output_rates=FrozenMap(
                (str(name), float(rate))
                for name, rate in (data.get("output_rates") or {}).items()
            ),
            port_assignments=tuple(
                freeze_json_object(dict(value))
                for value in data.get("port_assignments", [])
            ),
            action_ids=tuple(str(value) for value in data.get("action_ids", [])),
            bounding_box=FrozenMap(
                (str(name), float(value))
                for name, value in (data.get("bounding_box") or {}).items()
            ),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
            "port_assignments": [
                value.to_dict() for value in self.port_assignments
            ],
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
    def from_dict(cls, data: dict[str, WireValue]) -> MaterialFlow:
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
            source_fluid_endpoint_id=str(data.get("source_fluid_endpoint_id", "")),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
            data["source_fluid_endpoint_id"] = self.source_fluid_endpoint_id
        return data


@dataclass(frozen=True)
class InputAllocation:
    endpoint_id: str
    item: str
    declared_rate_per_minute: float
    usable_rate_per_minute: float
    allocated_rate_per_minute: float

    @classmethod
    def from_dict(cls, data: dict[str, WireValue]) -> InputAllocation:
        return cls(
            endpoint_id=str(data.get("endpoint_id", "")),
            item=str(data.get("item", "")),
            declared_rate_per_minute=float(data.get("declared_rate_per_minute", 0)),
            usable_rate_per_minute=float(data.get("usable_rate_per_minute", 0)),
            allocated_rate_per_minute=float(data.get("allocated_rate_per_minute", 0)),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
    def from_dict(cls, data: dict[str, WireValue]) -> FluidAllocation:
        return cls(
            endpoint_id=str(data.get("endpoint_id", "")),
            fluid=str(data.get("fluid", "")),
            declared_rate_per_minute=float(data.get("declared_rate_per_minute", 0)),
            usable_rate_per_minute=float(data.get("usable_rate_per_minute", 0)),
            allocated_rate_per_minute=float(data.get("allocated_rate_per_minute", 0)),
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

    def to_dict(self) -> dict[str, WireValue]:
        data: dict[str, WireValue] = {
            "endpoint_id": self.endpoint_id,
            "fluid": self.fluid,
            "declared_rate_per_minute": float(self.declared_rate_per_minute),
            "usable_rate_per_minute": float(self.usable_rate_per_minute),
            "allocated_rate_per_minute": float(self.allocated_rate_per_minute),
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
    def from_dict(cls, data: dict[str, WireValue]) -> VerificationTarget:
        return cls(
            item=str(data.get("item", "")),
            target_rate_per_minute=float(data.get("target_rate_per_minute", 0)),
            minimum_rate_per_minute=float(data.get("minimum_rate_per_minute", 0)),
            role=str(data.get("role", "intermediate")),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
    contracts: FrozenJsonObject = field(default_factory=FrozenJsonObject)

    def __post_init__(self) -> None:
        object.__setattr__(self, "contracts", freeze_json_object(self.contracts))

    @classmethod
    def from_dict(cls, data: dict[str, WireValue] | None) -> VerificationSpec | None:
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
                VerificationTarget.from_dict(item) for item in data.get("targets", [])
            ),
            domain=str(data.get("domain", "")),
            contracts=freeze_json_object(dict(data.get("contracts") or {})),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
            data["contracts"] = self.contracts.to_dict()
        return data


@dataclass(frozen=True)
class BootstrapInventoryLedger:
    initial: FrozenMap[str, int] = field(default_factory=FrozenMap)
    current: FrozenMap[str, int] = field(default_factory=FrozenMap)
    produced: FrozenMap[str, int] = field(default_factory=FrozenMap)
    consumed: FrozenMap[str, int] = field(default_factory=FrozenMap)
    reserved: FrozenMap[str, int] = field(default_factory=FrozenMap)

    def __post_init__(self) -> None:
        for name in ("initial", "current", "produced", "consumed", "reserved"):
            object.__setattr__(self, name, FrozenMap(getattr(self, name)))

    @classmethod
    def from_dict(
        cls,
        data: dict[str, WireValue] | None,
    ) -> BootstrapInventoryLedger:
        value = data or {}

        def counts(name: str) -> FrozenMap[str, int]:
            return FrozenMap(
                (str(item), int(count))
                for item, count in (value.get(name) or {}).items()
            )

        return cls(
            initial=counts("initial"),
            current=counts("current"),
            produced=counts("produced"),
            consumed=counts("consumed"),
            reserved=counts("reserved"),
        )

    def to_dict(self) -> dict[str, WireValue]:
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
    details: FrozenJsonObject = field(default_factory=FrozenJsonObject)

    def __post_init__(self) -> None:
        object.__setattr__(self, "details", freeze_json_object(self.details))

    @classmethod
    def from_dict(
        cls,
        data: dict[str, WireValue],
    ) -> BootstrapActionProgress:
        return cls(
            action_id=str(data.get("action_id", "")),
            action_type=str(data.get("action_type", "")),
            status=str(data.get("status", "pending")),
            expected_amount=int(data.get("expected_amount", 0)),
            completed_amount=int(data.get("completed_amount", 0)),
            started_tick=int(data.get("started_tick", 0)),
            updated_tick=int(data.get("updated_tick", 0)),
            details=freeze_json_object(dict(data.get("details") or {})),
        )

    def to_dict(self) -> dict[str, WireValue]:
        return {
            "action_id": self.action_id,
            "action_type": self.action_type,
            "status": self.status,
            "expected_amount": self.expected_amount,
            "completed_amount": self.completed_amount,
            "started_tick": self.started_tick,
            "updated_tick": self.updated_tick,
            "details": self.details.to_dict(),
        }


@dataclass(frozen=True)
class PlanRevision:
    plan_id: str
    revision: int
    goal: GoalSpec
    title: str
    summary: str
    actions: tuple[PlanAction, ...]
    entity_previews: tuple[FrozenJsonObject, ...] = ()
    tile_previews: tuple[FrozenJsonObject, ...] = ()
    required_items: FrozenMap[str, int] = field(default_factory=FrozenMap)
    acceptance_criteria: tuple[str, ...] = ()
    risk: RiskAssessment = field(default_factory=RiskAssessment)
    anchor: Position = field(default_factory=lambda: Position(0, 0))
    expected_metrics: FrozenMap[str, float] = field(default_factory=FrozenMap)
    planner_version: str = "procedural-v1"
    input_endpoints: tuple[InputEndpoint, ...] = ()
    work_packages: tuple[WorkPackage, ...] = ()
    verification: VerificationSpec | None = None
    revision_schema: int = 6
    production_blocks: tuple[ProductionBlock, ...] = ()
    material_flows: tuple[MaterialFlow, ...] = ()
    input_allocations: tuple[InputAllocation, ...] = ()
    mission_id: str = ""
    mission_stage_id: str = ""
    mission_envelope_hash: str = ""
    mission_quote: FrozenJsonObject = field(default_factory=FrozenJsonObject)
    fluid_endpoints: tuple[FluidEndpoint, ...] = ()
    fluid_allocations: tuple[FluidAllocation, ...] = ()
    layout_contract: LayoutContract | None = None
    _revision_hash: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.revision_schema != 6:
            raise ValueError("Factorio Companion 2.0 plans require revision schema 6")
        object.__setattr__(
            self,
            "entity_previews",
            tuple(freeze_json_object(value) for value in self.entity_previews),
        )
        object.__setattr__(
            self,
            "tile_previews",
            tuple(freeze_json_object(value) for value in self.tile_previews),
        )
        object.__setattr__(self, "required_items", FrozenMap(self.required_items))
        object.__setattr__(self, "expected_metrics", FrozenMap(self.expected_metrics))
        object.__setattr__(
            self,
            "mission_quote",
            freeze_json_object(self.mission_quote),
        )
        self._validate_action_graph()
        object.__setattr__(self, "_revision_hash", self._compute_revision_hash())

    def _validate_action_graph(self) -> None:
        action_ids = tuple(action.id for action in self.actions)
        if len(action_ids) != len(set(action_ids)):
            raise ValueError("plan action IDs must be unique")
        known = set(action_ids)
        for action in self.actions:
            missing = set(action.depends_on) - known
            if missing:
                raise ValueError(
                    f"action {action.id} has unknown dependencies: {sorted(missing)}"
                )
        _assert_acyclic(self.actions)
        package_ids = tuple(package.id for package in self.work_packages)
        if len(package_ids) != len(set(package_ids)):
            raise ValueError("plan package IDs must be unique")
        packaged = tuple(
            action_id
            for package in self.work_packages
            for action_id in package.action_ids
        )
        if len(packaged) != len(set(packaged)):
            raise ValueError("an action may belong to only one package")
        if self.work_packages and set(packaged) != known:
            raise ValueError("work packages must cover every plan action exactly once")

    @property
    def revision_hash(self) -> str:
        return self._revision_hash

    @property
    def owner_player(self) -> int:
        return self.goal.player_index

    @property
    def force(self) -> str:
        return self.goal.force

    @property
    def surface(self) -> str:
        return self.goal.surface

    @property
    def capability_fingerprint(self) -> str:
        if self.layout_contract is not None:
            return self.layout_contract.capability_fingerprint
        return str(self.mission_quote.get("capability_fingerprint", ""))

    @property
    def packages(self) -> tuple[WorkPackage, ...]:
        return self.work_packages

    @property
    def material_manifest(self) -> tuple[MaterialAmount, ...]:
        return tuple(
            MaterialAmount(name, amount)
            for name, amount in sorted(self.required_items.items())
            if amount > 0
        )

    @property
    def layout_contract_fingerprint(self) -> str:
        return self.layout_contract.fingerprint if self.layout_contract else ""

    @classmethod
    def from_dict(cls, data: dict[str, WireValue]) -> PlanRevision:
        revision_schema = int(data.get("revision_schema", 0))
        if revision_schema != 6:
            raise ValueError("Factorio Companion 2.0 plans require revision schema 6")
        plan = cls(
            plan_id=str(data.get("plan_id") or data.get("id", "")),
            revision=int(data.get("revision", 1)),
            goal=GoalSpec.from_dict(dict(data.get("goal") or {})),
            title=str(data.get("title", "")),
            summary=str(data.get("summary", "")),
            actions=tuple(
                PlanAction.from_dict(item) for item in data.get("actions", [])
            ),
            entity_previews=tuple(
                freeze_json_object(dict(item))
                for item in (
                    data.get("entity_previews", data.get("entity_ghosts", [])) or []
                )
            ),
            tile_previews=tuple(
                freeze_json_object(dict(item))
                for item in (
                    data.get("tile_previews", data.get("tile_ghosts", [])) or []
                )
            ),
            required_items=FrozenMap(
                (str(name), int(count))
                for name, count in (data.get("required_items") or {}).items()
            ),
            acceptance_criteria=tuple(
                str(value) for value in data.get("acceptance_criteria", [])
            ),
            risk=RiskAssessment.from_dict(data.get("risk")),
            anchor=Position.from_dict(data.get("anchor")),
            expected_metrics=FrozenMap(
                (str(name), float(value))
                for name, value in (data.get("expected_metrics") or {}).items()
            ),
            planner_version=str(data.get("planner_version", "procedural-v1")),
            input_endpoints=tuple(
                InputEndpoint.from_dict(item)
                for item in data.get("input_endpoints", [])
            ),
            work_packages=tuple(
                WorkPackage.from_dict(item) for item in data.get("work_packages", [])
            ),
            verification=VerificationSpec.from_dict(data.get("verification")),
            revision_schema=revision_schema,
            production_blocks=tuple(
                ProductionBlock.from_dict(item)
                for item in data.get("production_blocks", [])
            ),
            material_flows=tuple(
                MaterialFlow.from_dict(item) for item in data.get("material_flows", [])
            ),
            input_allocations=tuple(
                InputAllocation.from_dict(item)
                for item in data.get("input_allocations", [])
            ),
            mission_id=str(data.get("mission_id", "")),
            mission_stage_id=str(data.get("mission_stage_id", "")),
            mission_envelope_hash=str(data.get("mission_envelope_hash", "")),
            mission_quote=freeze_json_object(
                dict(data.get("mission_quote") or {})
            ),
            fluid_endpoints=tuple(
                FluidEndpoint.from_dict(item)
                for item in data.get("fluid_endpoints", [])
            ),
            fluid_allocations=tuple(
                FluidAllocation.from_dict(item)
                for item in data.get("fluid_allocations", [])
            ),
            layout_contract=LayoutContract.from_dict(data.get("layout_contract")),
        )
        supplied_hash = str(data.get("revision_hash", ""))
        if supplied_hash and supplied_hash != plan.revision_hash:
            raise ValueError("supplied plan revision hash is not canonical")
        return plan

    def to_dict(self) -> dict[str, WireValue]:
        if self._compute_revision_hash() != self._revision_hash:
            raise ValueError("plan revision mutated after its hash was computed")
        data = self._canonical_dict()
        data["id"] = self.plan_id
        data["revision_hash"] = self.revision_hash
        data["status"] = "pending_approval"
        data["target_player"] = self.goal.player_index
        data["force"] = self.goal.force
        data["surface"] = self.goal.surface
        data["entity_ghosts"] = [item.to_dict() for item in self.entity_previews]
        data["tile_ghosts"] = [item.to_dict() for item in self.tile_previews]
        return data

    def _canonical_dict(self) -> dict[str, WireValue]:
        data = {
            "protocol_version": 2,
            "plan_id": self.plan_id,
            "revision": self.revision,
            "goal": self.goal.to_dict(),
            "title": self.title,
            "summary": self.summary,
            "actions": [item.to_dict() for item in self.actions],
            "entity_previews": [item.to_dict() for item in self.entity_previews],
            "tile_previews": [item.to_dict() for item in self.tile_previews],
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
        data.update(
            {
                "revision_schema": self.revision_schema,
                "production_blocks": [
                    item.to_dict() for item in self.production_blocks
                ],
                "material_flows": [item.to_dict() for item in self.material_flows],
                "input_allocations": [
                    item.to_dict() for item in self.input_allocations
                ],
                "mission_id": self.mission_id,
                "mission_stage_id": self.mission_stage_id,
                "mission_envelope_hash": self.mission_envelope_hash,
                "mission_quote": self.mission_quote.to_dict(),
                "fluid_endpoints": [item.to_dict() for item in self.fluid_endpoints],
                "fluid_allocations": [
                    item.to_dict() for item in self.fluid_allocations
                ],
                "layout_contract": (
                    self.layout_contract.to_dict()
                    if self.layout_contract is not None
                    else None
                ),
            }
        )
        return data

    def _compute_revision_hash(self) -> str:
        encoded = json.dumps(
            self._canonical_dict(),
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


def _assert_acyclic(actions: tuple[PlanAction, ...]) -> None:
    dependencies = {action.id: action.depends_on for action in actions}
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(action_id: str) -> None:
        if action_id in visited:
            return
        if action_id in visiting:
            raise ValueError("plan action dependency graph contains a cycle")
        visiting.add(action_id)
        for dependency in dependencies[action_id]:
            visit(dependency)
        visiting.remove(action_id)
        visited.add(action_id)

    for action_id in dependencies:
        visit(action_id)
