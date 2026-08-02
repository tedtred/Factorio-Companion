from __future__ import annotations

from factorio_companion.capabilities.production_infrastructure import (
    ProductionInfrastructure,
)
from factorio_companion.capabilities.rocket_propellant_phases import (
    assemble_rocket_propellant_plan,
    emit_propellant_machinery,
    emit_propellant_sources,
    power_and_validate_propellant,
    prepare_rocket_propellant_context,
    route_propellant_fluids,
)
from factorio_companion.capabilities.site_support import (
    approved_surface_zone,
    position_in_zone,
    preview_area,
    select_chest_name,
    select_pole_name,
    verify_production_rates,
)
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.planning import PlanRevision
from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.models import Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog


class RocketPropellantCapabilityPlanner:
    id = "nauvis-rocket-propellant-v1"
    verify = staticmethod(verify_production_rates)
    _propellant_recipes = (
        "advanced-oil-processing",
        "solid-fuel-from-heavy-oil",
        "solid-fuel-from-light-oil",
        "solid-fuel-from-petroleum-gas",
        "rocket-fuel",
    )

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
        self.infrastructure = ProductionInfrastructure(mission, snapshot, catalog)

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        reasons: list[str] = []
        if domain != "rocket-propellant":
            reasons.append(f"domain {domain or 'unspecified'} is not rocket propellant")
        if sketch.surfaces != ("nauvis",):
            reasons.append("the rocket-propellant compiler supports Nauvis only")
        for recipe_name in self._propellant_recipes:
            recipe = self.catalog.recipes.get(recipe_name)
            if (
                recipe is None
                or not recipe.enabled
                or recipe_name not in capabilities.recipes
            ):
                reasons.append(f"recipe {recipe_name} is not currently unlocked")
        assembler = self._rocket_assembler(reasons)
        for entity in (
            "pumpjack",
            "oil-refinery",
            "chemical-plant",
            "offshore-pump",
            "pipe",
            "pipe-to-ground",
            "transport-belt",
            assembler,
        ):
            if entity and entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if not any(
            name in capabilities.entities for name in ("fast-inserter", "inserter")
        ):
            reasons.append("no currently placeable inserter is available")
        if not select_chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not select_pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        self._append_site_reasons(reasons)
        return not reasons, tuple(dict.fromkeys(reasons))

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._propellant_plan(sketch, capabilities)
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=preview_area(plan),
            throughput_headroom=1.2,
            risk=plan.risk,
            score=880 - len(plan.actions) / 1000,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._propellant_plan(sketch, capabilities)

    def _propellant_plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        context = prepare_rocket_propellant_context(
            self.mission,
            self.stage,
            self.snapshot,
            self.catalog,
            self.infrastructure,
            self._propellant_recipes,
            capabilities,
        )
        machinery = emit_propellant_machinery(context)
        sources = emit_propellant_sources(context, machinery)
        routing = route_propellant_fluids(context, sources)
        power_anchor = power_and_validate_propellant(
            context,
            machinery,
            sources,
        )
        plan = assemble_rocket_propellant_plan(
            context,
            sketch,
            self.id,
            machinery,
            routing,
            power_anchor,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _rocket_assembler(self, reasons: list[str]) -> str:
        recipe = self.catalog.recipes.get("rocket-fuel")
        if recipe is None:
            return ""
        try:
            return self.catalog.machine_for_category(
                recipe.category,
                "nauvis",
            ).name
        except ValueError as exc:
            reasons.append(str(exc))
            return ""

    def _append_site_reasons(self, reasons: list[str]) -> None:
        context = self.snapshot.site_context or {}
        zone = approved_surface_zone(self.mission, "nauvis")
        if not any(
            position_in_zone(
                Position.from_dict(value.get("position")),
                zone,
            )
            for value in context.get("power_poles", [])
        ):
            reasons.append("rocket propellant has no in-zone power anchor")
        if not any(
            position_in_zone(
                Position.from_dict(value.get("position")),
                zone,
            )
            for value in context.get("offshore_pump_placements", [])
        ):
            reasons.append("bounded mission zone has no offshore-pump placement")
        crude_samples = [
            value
            for value in context.get("resource_samples_by_name", {}).get(
                "crude-oil",
                [],
            )
            if position_in_zone(
                Position.from_dict(value.get("position")),
                zone,
            )
        ]
        if len(crude_samples) < 4:
            reasons.append("rocket propellant requires four surveyed crude-oil wells")
