from __future__ import annotations

from factorio_companion.capabilities.production_infrastructure import (
    ProductionInfrastructure,
)
from factorio_companion.capabilities.site_support import (
    approved_surface_zone,
    position_in_zone,
    preview_area,
    select_chest_name,
    select_pole_name,
    verify_production_rates,
)
from factorio_companion.capabilities.sulfuric_electronics_phases import (
    assemble_sulfuric_electronics_plan,
    emit_sulfuric_machinery,
    emit_sulfuric_sources,
    power_and_validate_sulfuric,
    prepare_sulfuric_electronics_context,
    route_sulfuric_networks,
    size_sulfuric_electronics,
    sulfuric_output_rates,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.planning import PlanRevision
from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.models import Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.planning.types import MissingInputError


class SulfuricElectronicsCapabilityPlanner:
    id = "nauvis-sulfuric-electronics-v1"
    conservative_crude_per_pumpjack = 600.0
    verify = staticmethod(verify_production_rates)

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
        if domain != "sulfuric-electronics":
            reasons.append(
                f"domain {domain or 'unspecified'} is not sulfuric electronics"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the sulfuric electronics compiler supports Nauvis only")
        for recipe_name in (
            "basic-oil-processing",
            "sulfur",
            "sulfuric-acid",
            *sulfuric_output_rates(self.stage),
        ):
            recipe = self.catalog.recipes.get(recipe_name)
            if (
                recipe is None
                or not recipe.enabled
                or recipe_name not in capabilities.recipes
            ):
                reasons.append(f"recipe {recipe_name} is not currently unlocked")
        for entity_name in (
            "pumpjack",
            "oil-refinery",
            "chemical-plant",
            "offshore-pump",
            "pipe",
            "transport-belt",
        ):
            if entity_name not in capabilities.entities:
                reasons.append(f"{entity_name} is not currently placeable")
        if not select_chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not select_pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        if not any(
            name in capabilities.entities for name in ("fast-inserter", "inserter")
        ):
            reasons.append("no currently placeable inserter is available")
        try:
            sizing = size_sulfuric_electronics(
                self.stage,
                self.catalog,
                self.infrastructure,
                self.conservative_crude_per_pumpjack,
            )
            ProceduralPlanner.allocate_inputs(
                self.infrastructure.endpoints(),
                sizing["item_inputs"],
            )
            processing_recipe = self.catalog.recipes.get("processing-unit")
            if processing_recipe is not None:
                machine = self.catalog.machine_for_category(
                    processing_recipe.category,
                    "nauvis",
                )
                if machine.name not in capabilities.machines:
                    reasons.append(
                        f"{machine.name} is not currently available for processing-unit"
                    )
        except (MissionStrategyRequired, MissingInputError, ValueError) as exc:
            reasons.append(str(exc))
            return False, tuple(dict.fromkeys(reasons))
        self._append_site_reasons(reasons, sizing)
        return not reasons, tuple(dict.fromkeys(reasons))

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
            area_tiles=preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=790.0 - len(plan.actions) / 1000.0,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        context = prepare_sulfuric_electronics_context(
            self.mission,
            self.stage,
            self.snapshot,
            self.catalog,
            self.infrastructure,
            capabilities,
            self.conservative_crude_per_pumpjack,
        )
        machinery = emit_sulfuric_machinery(context)
        sources = emit_sulfuric_sources(context, machinery)
        routing = route_sulfuric_networks(context, machinery, sources)
        power_anchor = power_and_validate_sulfuric(
            context,
            machinery,
            sources,
        )
        plan = assemble_sulfuric_electronics_plan(
            context,
            sketch,
            self.id,
            routing,
            power_anchor,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _append_site_reasons(
        self,
        reasons: list[str],
        sizing: dict[str, object],
    ) -> None:
        context = self.snapshot.site_context or {}
        zone = approved_surface_zone(self.mission, "nauvis")
        if not any(
            position_in_zone(
                Position.from_dict(value.get("position")),
                zone,
            )
            for value in context.get("power_poles", [])
        ):
            reasons.append("sulfuric electronics has no in-zone power anchor")
        if not any(
            position_in_zone(
                Position.from_dict(value.get("position")),
                zone,
            )
            for value in context.get("offshore_pump_placements", [])
        ):
            reasons.append("bounded mission zone has no offshore-pump placement")
        wells = [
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
        pumpjack_count = int(sizing["pumpjack_count"])
        if len(wells) < pumpjack_count:
            reasons.append(
                f"bounded survey has {len(wells)} crude-oil wells; "
                f"the quote needs {pumpjack_count}"
            )
