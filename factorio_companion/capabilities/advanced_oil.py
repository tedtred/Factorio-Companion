from __future__ import annotations

from factorio_companion.capabilities.advanced_oil_phases import (
    assemble_advanced_oil_plan,
    emit_advanced_oil_machinery,
    emit_advanced_oil_sources,
    power_and_validate_advanced_oil,
    prepare_advanced_oil_context,
    route_advanced_oil_networks,
)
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


class AdvancedOilComponentsCapabilityPlanner:
    id = "nauvis-advanced-oil-components-v1"
    verify = staticmethod(verify_production_rates)
    _recipe_names = (
        "advanced-oil-processing",
        "lubricant",
        "solid-fuel-from-light-oil",
        "solid-fuel-from-petroleum-gas",
        "electric-engine-unit",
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
        if domain != "advanced-oil-components":
            return False, (
                f"domain {domain or 'unspecified'} is not advanced oil components",
            )
        reasons: list[str] = []
        if sketch.surfaces != ("nauvis",):
            reasons.append("the advanced-oil compiler supports Nauvis only")
        for recipe_name in self._recipe_names:
            recipe = self.catalog.recipes.get(recipe_name)
            if (
                recipe is None
                or not recipe.enabled
                or recipe_name not in capabilities.recipes
            ):
                reasons.append(f"recipe {recipe_name} is not currently unlocked")
        assembler = self._engine_assembler(reasons)
        for entity in (
            "pumpjack",
            "oil-refinery",
            "chemical-plant",
            "offshore-pump",
            "pipe",
            "pipe-to-ground",
            "transport-belt",
            "underground-belt",
            assembler,
        ):
            if entity and entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if "long-handed-inserter" not in capabilities.entities:
            reasons.append(
                "advanced-oil electric engines require long-handed inserters"
            )
        if not any(
            name in capabilities.entities for name in ("fast-inserter", "inserter")
        ):
            reasons.append("no currently placeable inserter is available")
        if not select_chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not select_pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        self._append_site_reasons(reasons)
        self._append_input_reasons(reasons)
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
            throughput_headroom=1.25,
            risk=plan.risk,
            score=875 - len(plan.actions) / 1000,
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
        context = prepare_advanced_oil_context(
            self.mission,
            self.stage,
            self.snapshot,
            self.catalog,
            self.infrastructure,
            self._recipe_names,
            self._requested_outputs(),
            capabilities,
        )
        machinery = emit_advanced_oil_machinery(context)
        sources = emit_advanced_oil_sources(context, machinery)
        routing = route_advanced_oil_networks(context, machinery, sources)
        power_anchor = power_and_validate_advanced_oil(
            context,
            machinery,
            sources,
        )
        plan = assemble_advanced_oil_plan(
            context,
            sketch,
            self.id,
            machinery,
            routing,
            power_anchor,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _engine_assembler(self, reasons: list[str]) -> str:
        engine_recipe = self.catalog.recipes.get("electric-engine-unit")
        if engine_recipe is None:
            return ""
        try:
            return self.catalog.machine_for_category(
                engine_recipe.category,
                "nauvis",
            ).name
        except ValueError as exc:
            reasons.append(str(exc))
            return ""

    def _append_site_reasons(self, reasons: list[str]) -> None:
        context = self.snapshot.site_context or {}
        zone = approved_surface_zone(self.mission, "nauvis")
        power_poles = [
            value
            for value in context.get("power_poles", [])
            if position_in_zone(
                Position.from_dict(value.get("position")),
                zone,
            )
        ]
        if not power_poles:
            reasons.append("advanced oil has no in-zone power anchor")
        offshore_placements = [
            value
            for value in context.get("offshore_pump_placements", [])
            if position_in_zone(
                Position.from_dict(value.get("position")),
                zone,
            )
        ]
        if not offshore_placements:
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
        if len(crude_samples) < 2:
            reasons.append("advanced oil requires two surveyed in-zone crude-oil wells")

    def _append_input_reasons(self, reasons: list[str]) -> None:
        engine_recipe = self.catalog.recipes.get("electric-engine-unit")
        engine_product = (
            next(
                (
                    product
                    for product in engine_recipe.products
                    if product.name == "electric-engine-unit"
                    and product.type == "item"
                    and product.amount > 0
                ),
                None,
            )
            if engine_recipe is not None
            else None
        )
        requirements = (
            {
                ingredient.name: (
                    self._requested_outputs()["electric-engine-unit"]
                    * ingredient.amount
                    / engine_product.amount
                )
                for ingredient in engine_recipe.ingredients
                if ingredient.type == "item"
            }
            if engine_recipe is not None and engine_product is not None
            else {}
        )
        try:
            ProceduralPlanner.allocate_inputs(
                self.infrastructure.endpoints(),
                requirements,
            )
        except MissingInputError as exc:
            reasons.append(str(exc))

    def _requested_outputs(self) -> dict[str, float]:
        configured = self.stage.verification.get("output_rates") or {
            "electric-engine-unit": 12.0,
            "solid-fuel": 60.0,
        }
        outputs = {
            str(item): float(rate)
            for item, rate in sorted(configured.items())
            if float(rate) > 0
        }
        for required in ("electric-engine-unit", "solid-fuel"):
            if required not in outputs:
                raise MissionStrategyRequired(
                    f"advanced oil stage requires an output rate for {required}"
                )
        return outputs
