from __future__ import annotations

from typing import Any

from factorio_companion.capabilities.science_lab_phases import (
    ScienceLabBuildWorkspace,
    assemble_science_lab_plan,
    emit_science_lab_core,
    establish_science_lab_power,
    prepare_science_lab_site,
    route_science_input_endpoints,
)
from factorio_companion.capabilities.site_support import (
    position_tile as _position_tile,
)
from factorio_companion.capabilities.site_support import (
    preview_area as _preview_area,
)
from factorio_companion.capabilities.site_support import (
    select_pole_name,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.mission import (
    MissionStage,
    MissionState,
)
from factorio_companion.contracts.models.planning import (
    PlanRevision,
)
from factorio_companion.contracts.models.technology import (
    CapabilitySnapshot,
)
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.contracts.models.world import (
    InputEndpoint,
)
from factorio_companion.models import Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog


class ScienceLabCapabilityPlanner:
    id = "nauvis-science-labs-v1"

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
    ):
        self.mission = mission
        self.stage = stage
        self.snapshot = snapshot
        self.catalog = catalog
        self._compiled: dict[str, PlanRevision] = {}

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        science_items = self._science_items()
        reasons: list[str] = []
        if domain != "science-labs":
            reasons.append(f"domain {domain or 'unspecified'} is not science labs")
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current lab compiler supports Nauvis only")
        if not science_items:
            reasons.append("the lab stage has no science-pack contract")
        if len(science_items) > 5:
            reasons.append("the current lab cell supports at most five science packs")
        try:
            self._lab_count()
        except MissionStrategyRequired as exc:
            reasons.append(str(exc))
        for entity in ("lab", "transport-belt", "inserter"):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if (
            len(science_items) >= 2
            and "long-handed-inserter" not in capabilities.entities
        ):
            reasons.append("multi-pack lab cells require long-handed-inserters")
        if not select_pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        endpoints = self._endpoints()
        for item in science_items:
            matching = [endpoint for endpoint in endpoints if endpoint.item == item]
            if not matching:
                reasons.append(f"no registered {item} output is available")
            elif sum(endpoint.rate_per_minute for endpoint in matching) <= 0:
                reasons.append(f"registered {item} outputs declare no usable rate")
        if not (self.snapshot.site_context or {}).get("power_poles"):
            reasons.append("the lab stage has no existing power anchor")
        return not reasons, tuple(reasons)

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._plan(sketch, capabilities)
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=900.0 - len(plan.actions) / 1000.0,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def verify(
        self,
        plan: PlanRevision,
        observation: dict[str, Any],
    ) -> dict[str, Any]:
        del plan
        return {
            "ok": bool(observation.get("labs_powered", False)),
            "science_inputs": dict(observation.get("science_inputs") or {}),
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        site = prepare_science_lab_site(
            self._science_items(),
            self._endpoints(),
            self._lab_count(),
            self.mission,
            self.snapshot,
            capabilities,
        )
        workspace = ScienceLabBuildWorkspace(
            self.catalog,
            self.mission.spec.owner_player,
            self.mission.spec.id,
            self.stage.id,
            site.blocked_world,
            site.bounds,
        )
        underground_tunnels = {
            (tile[0], tile[1], axis)
            for value in site.context.get("blockers", [])
            if str(value.get("name", "")) == "underground-belt"
            for tile in (_position_tile(Position.from_dict(value.get("position"))),)
            for axis in (0, 1)
        }
        core = emit_science_lab_core(site, workspace)
        power = establish_science_lab_power(site, core, workspace)
        used_inputs: list[InputEndpoint] = []
        source_inserters: list[tuple[Position, str]] = []

        for item in site.science_items:
            route_science_input_endpoints(
                item,
                site.endpoint_groups[item],
                site.endpoints,
                list(core.port_networks[item]),
                workspace,
                capabilities,
                underground_tunnels,
                used_inputs,
                source_inserters,
            )

        power.ensure_source_power(source_inserters)

        plan = assemble_science_lab_plan(
            self.mission,
            self.stage,
            sketch,
            self.id,
            site,
            core,
            workspace,
            used_inputs,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _science_items(self) -> tuple[str, ...]:
        return tuple(
            str(value)
            for value in self.stage.verification.get("science_items", ())
            if str(value)
        )

    def _lab_count(self) -> int:
        try:
            value = int(self.stage.verification.get("lab_count", 8))
        except (TypeError, ValueError) as exc:
            raise MissionStrategyRequired(
                "the lab count must be an integer between one and eight"
            ) from exc
        if value < 1 or value > 8:
            raise MissionStrategyRequired(
                "the current lab cell supports between one and eight labs"
            )
        return value

    def _endpoints(self) -> tuple[InputEndpoint, ...]:
        return tuple(
            sorted(
                (
                    InputEndpoint.from_dict(value)
                    for value in self.snapshot.input_endpoints
                    if str(value.get("force", "")) == self.mission.spec.force
                    and str(value.get("surface", ""))
                    in self.mission.envelope.approved_surfaces
                ),
                key=lambda endpoint: (
                    endpoint.item,
                    endpoint.position.y,
                    endpoint.position.x,
                    endpoint.id,
                ),
            )
        )
