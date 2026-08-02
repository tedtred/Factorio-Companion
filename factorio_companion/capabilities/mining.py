from __future__ import annotations

from typing import Any

from factorio_companion.capabilities.mining_collection import (
    emit_mining_collection,
)
from factorio_companion.capabilities.mining_context import prepare_mining_context
from factorio_companion.capabilities.mining_fields import emit_mining_fields
from factorio_companion.capabilities.mining_plan import assemble_mining_plan
from factorio_companion.capabilities.mining_policy import (
    mining_build_rates,
    mining_fluid_endpoints,
    mining_fluid_requirements,
    mining_output_rates,
    mining_resource_samples,
    select_mining_chest,
    select_mining_pole,
)
from factorio_companion.capabilities.mining_power import emit_mining_power
from factorio_companion.capabilities.site_support import preview_area
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.planning import PlanRevision
from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.geometry.fluid_routing import (
    fluid_connection_points,
)
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.fluid_allocations import allocate_fluid_endpoints


class MiningCapabilityPlanner:
    id = "nauvis-mining-v1"
    rate_per_drill = 30.0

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
        if domain != "mining":
            return False, (f"domain {domain or 'unspecified'} is not mining",)
        reasons: list[str] = []
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current mining compiler supports Nauvis only")
        if "electric-mining-drill" not in capabilities.entities:
            reasons.append("electric-mining-drill is not currently placeable")
        preferred_chest = str(sketch.strategy_preferences.get("output_chest", ""))
        if not select_mining_chest(capabilities, preferred_chest):
            reasons.append("no currently placeable output chest is available")
        if not select_mining_pole(capabilities):
            reasons.append("no currently placeable electric pole is available")
        samples = mining_resource_samples(self.snapshot, sketch)
        build_rates = mining_build_rates(
            self.mission,
            self.stage,
            self.snapshot,
        )
        for item, rate in sorted(build_rates.items()):
            if not samples.get(item, []):
                reasons.append(
                    f"bounded survey has no {item} samples for the requested "
                    f"{rate:g}/min output"
                )
        fluid_requirements = mining_fluid_requirements(
            self.catalog,
            build_rates,
        )
        if fluid_requirements:
            self._append_fluid_support_reasons(
                reasons,
                capabilities,
                fluid_requirements,
            )
        if not (self.snapshot.site_context or {}).get("power_poles"):
            reasons.append("mining stage has no existing power anchor")
        return not reasons, tuple(reasons)

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._plan(sketch, capabilities)
        drill_count = plan.required_items.get("electric-mining-drill", 0)
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=drill_count * 90.0,
            area_tiles=preview_area(plan),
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
        contracts = plan.verification.contracts if plan.verification else {}
        registered = {
            str(value.get("id", "")) for value in observation.get("inputs", [])
        }
        expected = {
            str(value.get("endpoint_id", ""))
            for value in contracts.get("endpoints", [])
        }
        return {
            "ok": expected.issubset(registered),
            "missing_endpoints": sorted(expected - registered),
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        context = prepare_mining_context(
            self.mission,
            self.stage,
            self.snapshot,
            self.catalog,
            sketch,
            capabilities,
        )
        emit_mining_fields(context)
        fluid_routes = emit_mining_collection(context)
        power_anchor = emit_mining_power(context)
        plan = assemble_mining_plan(
            context,
            self.id,
            power_anchor,
            fluid_routes,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _append_fluid_support_reasons(
        self,
        reasons: list[str],
        capabilities: CapabilitySnapshot,
        requirements: dict[str, float],
    ) -> None:
        if "pipe" not in capabilities.entities:
            reasons.append("fluid-assisted mining requires placeable pipe")
        drill = self.catalog.entities.get("electric-mining-drill")
        if drill is None or not fluid_connection_points(
            drill,
            Position(0.5, 0.5),
            direction=Direction.NORTH,
        ):
            reasons.append(
                "electric-mining-drill exposes no catalogued fluid input ports"
            )
        try:
            allocate_fluid_endpoints(
                mining_fluid_endpoints(self.mission, self.snapshot),
                requirements,
            )
        except ValueError as exc:
            reasons.append(str(exc))

    def output_rates(self) -> dict[str, float]:
        return mining_output_rates(self.stage)
