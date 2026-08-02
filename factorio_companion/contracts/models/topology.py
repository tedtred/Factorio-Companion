from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .world import (
    RiskAssessment,
)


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
    def from_dict(cls, data: dict[str, Any]) -> TopologyBlock:
        return cls(
            id=str(data.get("id", "")),
            capability=str(
                data.get("capability") or data.get("domain") or "generic-production"
            ),
            objective=str(data.get("objective") or data.get("purpose") or ""),
            recipe=str(data.get("recipe", "")),
            target_item=str(data.get("target_item", "")),
            target_rate_per_minute=float(data.get("target_rate_per_minute", 0)),
            zone_id=str(data.get("zone_id", "")),
            inputs=tuple(dict(value) for value in data.get("inputs", [])),
            outputs=tuple(dict(value) for value in data.get("outputs", [])),
            strategy_preferences=dict(data.get("strategy_preferences") or {}),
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
            key: value for key, value in data.items() if value not in ("", 0.0, [], {})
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
    def from_dict(cls, data: dict[str, Any]) -> TopologyFlow:
        return cls(
            id=str(data.get("id", "")),
            material_kind=str(data.get("material_kind", "item")),
            material_name=str(
                data.get("material_name") or data.get("item") or data.get("fluid") or ""
            ),
            source_id=str(
                data.get("source_id")
                or data.get("source_block")
                or data.get("source_endpoint")
                or ""
            ),
            target_id=str(data.get("target_id") or data.get("target_block") or ""),
            rate_per_minute=float(data.get("rate_per_minute", 0)),
            logistics_modes=tuple(
                str(value) for value in data.get("logistics_modes", [])
            ),
            target_port=str(
                data.get("target_port") or data.get("ingredient_port") or ""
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
        return {key: value for key, value in data.items() if value not in ("", 0.0, [])}


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    subject_id: str = ""
    path: str = ""
    repair_options: tuple[str, ...] = ()
    severity: str = "error"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ValidationIssue:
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
    def from_dict(cls, data: dict[str, Any]) -> CapabilityCoverage:
        return cls(
            prototype=str(data.get("prototype", "")),
            prototype_type=str(data.get("prototype_type", "recipe")),
            mechanic_family=str(data.get("mechanic_family", "")),
            support_status=str(data.get("support_status", "unsupported")),
            required_technologies=tuple(
                str(value) for value in data.get("required_technologies", [])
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
    def from_dict(cls, data: dict[str, Any]) -> PlanSketch:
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
        data: dict[str, Any] = {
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
    def from_dict(cls, data: dict[str, Any]) -> StrategyCandidate:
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
