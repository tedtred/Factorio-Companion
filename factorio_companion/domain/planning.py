from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields
from enum import Enum

from .actions import Action, DomainAction, MaterialAmount, Point


@dataclass(frozen=True, slots=True)
class VerificationTarget:
    name: str
    target_rate_per_minute: float
    minimum_rate_per_minute: float
    role: str = "final"

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("verification target name is required")
        if self.target_rate_per_minute <= 0:
            raise ValueError("verification target rate must be positive")
        if not 0 < self.minimum_rate_per_minute <= self.target_rate_per_minute:
            raise ValueError("verification minimum must be positive and at most target")
        if self.role not in {"final", "intermediate"}:
            raise ValueError("verification role must be final or intermediate")


@dataclass(frozen=True, slots=True)
class VerificationContract:
    targets: tuple[VerificationTarget, ...]
    warmup_ticks: int = 3_600
    sample_ticks: int = 7_200
    deadline_ticks: int = 21_600

    def __post_init__(self) -> None:
        names = tuple(target.name for target in self.targets)
        if not names or len(names) != len(set(names)):
            raise ValueError("verification targets must be nonempty and unique")
        if self.warmup_ticks < 0 or self.sample_ticks <= 0:
            raise ValueError("verification timing must be positive")
        if self.deadline_ticks < self.warmup_ticks + self.sample_ticks:
            raise ValueError("verification deadline cannot precede the sample window")


@dataclass(frozen=True, slots=True)
class WorkPackageContract:
    id: str
    action_ids: tuple[str, ...]
    required_items: tuple[MaterialAmount, ...] = ()
    supply_mode: str = "depot"

    def __post_init__(self) -> None:
        if not self.id or not self.action_ids:
            raise ValueError("work package identity and actions are required")
        if len(self.action_ids) != len(set(self.action_ids)):
            raise ValueError("work package action IDs must be unique")
        item_names = tuple(item.name for item in self.required_items)
        if len(item_names) != len(set(item_names)):
            raise ValueError("work package materials must be unique by item")
        if self.supply_mode not in {"depot", "bootstrap"}:
            raise ValueError("unsupported work package supply mode")


@dataclass(frozen=True, slots=True)
class PlanRevision:
    plan_id: str
    revision: int
    title: str
    owner_player: int
    force: str
    surface: str
    capability_fingerprint: str
    actions: tuple[Action, ...]
    packages: tuple[WorkPackageContract, ...]
    material_manifest: tuple[MaterialAmount, ...]
    verification: VerificationContract
    planner_version: str
    mission_id: str = ""
    mission_stage_id: str = ""
    mission_envelope_hash: str = ""
    layout_contract_fingerprint: str = ""
    revision_schema: int = 6
    revision_hash: str = ""

    def __post_init__(self) -> None:
        if not self.plan_id or self.revision <= 0 or not self.title:
            raise ValueError("plan identity, revision, and title are required")
        if not self.force or not self.surface or not self.capability_fingerprint:
            raise ValueError("plan world and capability identity are required")
        if self.revision_schema != 6:
            raise ValueError("Factorio Companion 2.0 plans require revision schema 6")
        action_ids = tuple(action.id for action in self.actions)
        if not action_ids or len(action_ids) != len(set(action_ids)):
            raise ValueError("plan action IDs must be nonempty and unique")
        known = set(action_ids)
        for action in self.actions:
            missing = set(action.depends_on) - known
            if missing:
                raise ValueError(
                    f"action {action.id} has unknown dependencies: {sorted(missing)}"
                )
        _assert_acyclic(self.actions)
        package_ids = tuple(package.id for package in self.packages)
        if not package_ids or len(package_ids) != len(set(package_ids)):
            raise ValueError("plan package IDs must be nonempty and unique")
        packaged_actions = tuple(
            action_id for package in self.packages for action_id in package.action_ids
        )
        if len(packaged_actions) != len(set(packaged_actions)):
            raise ValueError("an action may belong to only one package")
        if set(packaged_actions) != known:
            raise ValueError("work packages must cover every plan action exactly once")
        material_names = tuple(item.name for item in self.material_manifest)
        if len(material_names) != len(set(material_names)):
            raise ValueError("plan materials must be unique by item")
        computed = hashlib.sha256(self.canonical_json().encode("ascii")).hexdigest()
        if self.revision_hash and self.revision_hash != computed:
            raise ValueError("supplied plan revision hash is not canonical")
        object.__setattr__(self, "revision_hash", computed)

    def canonical_json(self) -> str:
        value = (
            ("revision_schema", self.revision_schema),
            ("plan_id", self.plan_id),
            ("revision", self.revision),
            ("title", self.title),
            ("owner_player", self.owner_player),
            ("force", self.force),
            ("surface", self.surface),
            ("capability_fingerprint", self.capability_fingerprint),
            ("planner_version", self.planner_version),
            ("mission_id", self.mission_id),
            ("mission_stage_id", self.mission_stage_id),
            ("mission_envelope_hash", self.mission_envelope_hash),
            ("layout_contract_fingerprint", self.layout_contract_fingerprint),
            ("actions", tuple(_domain_action(action) for action in self.actions)),
            ("packages", _canonical(self.packages)),
            ("material_manifest", _canonical(self.material_manifest)),
            ("verification", _canonical(self.verification)),
        )
        return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def _domain_action(action: DomainAction) -> tuple[tuple[str, object], ...]:
    values: list[tuple[str, object]] = [
        ("type", action.kind.value),
    ]
    for field in fields(action):
        values.append((field.name, _canonical(getattr(action, field.name))))
    return tuple(values)


def _assert_acyclic(actions: tuple[Action, ...]) -> None:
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


def _canonical(value: object) -> object:
    if isinstance(value, DomainAction):
        return _domain_action(value)
    if isinstance(value, Point):
        return (("x", value.x), ("y", value.y))
    if isinstance(value, Enum):
        return value.value
    if hasattr(value, "__dataclass_fields__"):
        return tuple(
            (field.name, _canonical(getattr(value, field.name)))
            for field in fields(value)  # type: ignore[arg-type]
        )
    if isinstance(value, tuple):
        return tuple(_canonical(item) for item in value)
    if isinstance(value, list):
        return tuple(_canonical(item) for item in value)
    if isinstance(value, dict):
        return tuple(
            (str(key), _canonical(item))
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        )
    return value
