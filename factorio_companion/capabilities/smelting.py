from __future__ import annotations

import json
from typing import Any

from factorio_companion.capabilities.site_support import (
    area_for_previews,
    select_pole_name,
)
from factorio_companion.capabilities.smelting_actions import (
    SmeltingBuildWorkspace,
)
from factorio_companion.capabilities.smelting_layout import (
    prepare_smelting_layout,
)
from factorio_companion.capabilities.smelting_plan import (
    assemble_smelting_plan,
    exceeds_transport_belt_budget,
    record_routable_layout,
    transport_belt_budget,
)
from factorio_companion.capabilities.smelting_policy import (
    input_requirements,
    select_furnace_name,
    select_smelting_chest,
    smelting_endpoints,
)
from factorio_companion.capabilities.smelting_power import (
    route_smelting_power,
)
from factorio_companion.capabilities.smelting_routing import (
    SmeltingInputRouter,
)
from factorio_companion.capabilities.smelting_rows import emit_smelting_rows
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.planning import PlanRevision
from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.contracts.models.topology import PlanSketch, StrategyCandidate
from factorio_companion.models import WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog


class SmeltingCapabilityPlanner:
    id = "nauvis-smelting-v4"

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
    ) -> None:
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
        reasons: list[str] = []
        if domain != "smelting":
            reasons.append(f"domain {domain or 'unspecified'} is not smelting")
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current smelting compiler supports Nauvis only")
        furnace = select_furnace_name(capabilities)
        chest = select_smelting_chest(
            capabilities,
            str(sketch.strategy_preferences.get("output_chest", "")),
        )
        pole = select_pole_name(capabilities)
        for entity in ("transport-belt", "inserter", "long-handed-inserter"):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if not furnace:
            reasons.append("no currently placeable furnace is available")
        if not chest:
            reasons.append("no currently placeable output chest is available")
        if not pole:
            reasons.append("no currently placeable electric pole is available")
        endpoints = smelting_endpoints(self.snapshot, self.mission)
        try:
            requirements = input_requirements(self.stage, self.catalog, furnace)
        except MissionStrategyRequired as exc:
            reasons.append(str(exc))
            requirements = {}
        for item, required_rate in sorted(requirements.items()):
            available_rate = sum(
                endpoint.rate_per_minute
                for endpoint in endpoints
                if endpoint.item == item
            )
            if available_rate + 1e-6 < required_rate:
                reasons.append(
                    f"{item} inputs provide {available_rate:g}/min; "
                    f"smelting requires {required_rate:g}/min"
                )
        if not (self.snapshot.site_context or {}).get("power_poles"):
            reasons.append("smelting stage has no existing power anchor")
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
            area_tiles=area_for_previews(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=850.0 - len(plan.actions) / 1000.0,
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
        measured = observation.get("measured_rates") or {}
        targets = plan.verification.targets if plan.verification else ()
        deficient = {
            target.item: float(measured.get(target.item, 0))
            for target in targets
            if float(measured.get(target.item, 0)) < target.minimum_rate_per_minute
        }
        return {"ok": not deficient, "deficient": deficient}

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        rejected: tuple[tuple[float, float], ...] = ()
        stats: dict[str, Any] = {
            "route_failures": 0,
            "routable_candidates": 0,
            "over_budget_candidates": 0,
            "power_route_failures": 0,
            "best_belt_count": None,
            "best_anchor": None,
        }
        while True:
            layout = prepare_smelting_layout(
                self.mission,
                self.stage,
                self.snapshot,
                self.catalog,
                sketch,
                capabilities,
                rejected,
                stats,
            )
            workspace = SmeltingBuildWorkspace(
                self.mission,
                self.stage,
                self.catalog,
                layout,
            )
            rows = emit_smelting_rows(layout, workspace)
            try:
                routing = SmeltingInputRouter(
                    layout,
                    rows,
                    workspace,
                    capabilities,
                    self.catalog,
                ).route_all()
            except MissionStrategyRequired as exc:
                stats["route_failures"] = int(stats["route_failures"]) + 1
                if "no crossing-free" in str(exc) and len(rejected) < 255:
                    rejected = (*rejected, (layout.anchor_x, layout.row_y))
                    continue
                if "no crossing-free" in str(exc):
                    raise MissionStrategyRequired(
                        f"{exc}; layout-search={json.dumps(stats, sort_keys=True)}"
                    ) from None
                raise
            record_routable_layout(layout, workspace, stats)
            if exceeds_transport_belt_budget(self.mission, workspace):
                stats["over_budget_candidates"] = (
                    int(stats["over_budget_candidates"]) + 1
                )
                if len(rejected) < 255:
                    rejected = (*rejected, (layout.anchor_x, layout.row_y))
                    continue
                raise MissionStrategyRequired(
                    "no compact smelting candidate fits the approved "
                    f"transport-belt budget of {transport_belt_budget(self.mission)}; "
                    f"layout-search={json.dumps(stats, sort_keys=True)}"
                )
            power = route_smelting_power(layout, workspace, self.catalog)
            if power.failed_target is not None:
                stats["power_route_failures"] = int(stats["power_route_failures"]) + 1
                if len(rejected) < 255:
                    rejected = (*rejected, (layout.anchor_x, layout.row_y))
                    continue
                target = power.failed_target
                raise MissionStrategyRequired(
                    "could not route a connected smelting power pole to "
                    f"{target.x:g},{target.y:g}; layout-search="
                    f"{json.dumps(stats, sort_keys=True)}"
                )
            plan = assemble_smelting_plan(
                self.mission,
                self.stage,
                sketch,
                self.catalog,
                self.id,
                layout,
                workspace,
                rows,
                routing,
                power.anchor,
                len(rejected),
            )
            self._compiled[sketch.id] = plan
            return plan
