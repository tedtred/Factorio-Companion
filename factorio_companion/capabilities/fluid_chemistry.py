from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from typing import Any

from factorio_companion.capabilities.fluid_chemistry_phases import (
    assemble_chemistry_plan,
    commission_chemistry_machines,
    emit_basic_refineries,
    emit_chemical_outputs,
    emit_chemistry_sources,
    emit_local_solid_inputs,
    prepare_chemistry_context,
    route_chemistry_networks,
)
from factorio_companion.capabilities.production_infrastructure import (
    ProductionInfrastructure,
)
from factorio_companion.capabilities.site_support import (
    preview_area as _preview_area,
)
from factorio_companion.capabilities.site_support import (
    select_chest_name,
    select_pole_name,
)
from factorio_companion.capability_coverage import GENERIC_PRODUCTION_CAPABILITY
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.domain.mission import (
    MissionStage,
    MissionState,
)
from factorio_companion.domain.planning import (
    PlanRevision,
)
from factorio_companion.domain.technology import (
    CapabilitySnapshot,
)
from factorio_companion.models import WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog

# Stage domains of a plain "make N of this per minute" order.
PRODUCTION_DOMAINS = frozenset({"generic-production", GENERIC_PRODUCTION_CAPABILITY})


def shared_fluid_supply(draws: Iterable[tuple[float, float]]) -> float:
    """Supply that gives every consumer on one fluid network what it needs.

    Each draw is ``(needed rate, rate the machines can pull at full speed)``.
    Since Factorio 2.1 a scarce fluid is shared between consumers in
    proportion to how much each can pull, so a lightly loaded machine takes
    more than it needs and starves the others. The supply must therefore
    cover the hungriest consumer's share of the total pull, not only the sum
    of the needs. A single consumer simply gets its need.
    """
    values = [(need, max(need, pull)) for need, pull in draws if need > 0]
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0][0]
    total_pull = sum(pull for _, pull in values)
    return max(
        sum(need for need, _ in values),
        max(need / pull for need, pull in values) * total_pull,
    )


class FluidChemistryCapabilityPlanner:
    id = "nauvis-fluid-chemistry-v1"
    conservative_crude_per_pumpjack = 600.0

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
        self.infrastructure = ProductionInfrastructure(mission, snapshot, catalog)

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        reasons: list[str] = []
        adopted = domain in PRODUCTION_DOMAINS
        if domain != "fluids-chemistry" and not (
            adopted and self._makes_gas_for_order()
        ):
            return False, (
                f"domain {domain or 'unspecified'} is not fluid chemistry",
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current fluid compiler supports Nauvis only")
        required_recipes = {
            "basic-oil-processing",
            *(
                self._recipe_for_output(item).name
                for item in self._output_rates()
                if self._recipe_for_output(item) is not None
            ),
        }
        for recipe_name in sorted(required_recipes):
            recipe = self.catalog.recipes.get(recipe_name)
            if (
                recipe is None
                or not recipe.enabled
                or recipe_name not in capabilities.recipes
            ):
                reasons.append(f"recipe {recipe_name} is not currently unlocked")
        needs_water = self._needs_water()
        for entity in (
            "pumpjack",
            "oil-refinery",
            "chemical-plant",
            *(("offshore-pump",) if needs_water else ()),
            "pipe",
            "transport-belt",
        ):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if not any(
            entity in capabilities.entities for entity in ("fast-inserter", "inserter")
        ):
            reasons.append("no currently placeable solid-item inserter is available")
        if not select_chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not select_pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        context = self.snapshot.site_context or {}
        if not context.get("power_poles"):
            reasons.append("fluid stage has no existing power anchor")
        if needs_water and not context.get("offshore_pump_placements"):
            reasons.append("bounded survey has no validated offshore-pump placement")
        try:
            sizing = self._sizing()
        except MissionStrategyRequired as exc:
            reasons.append(str(exc))
            return False, tuple(dict.fromkeys(reasons))
        crude_samples = context.get("resource_samples_by_name", {}).get(
            "crude-oil",
            [],
        )
        if len(crude_samples) < sizing["pumpjack_count"]:
            reasons.append(
                (
                    "no petroleum gas supply is registered, and making it from "
                    f"crude oil needs {sizing['pumpjack_count']} crude-oil wells "
                    f"within reach where the survey found {len(crude_samples)}"
                )
                if adopted
                else (
                    f"bounded survey has {len(crude_samples)} crude-oil wells; "
                    f"the conservative quote needs {sizing['pumpjack_count']}"
                )
            )
        for item, required in sorted(sizing["item_inputs"].items()):
            available = sum(
                endpoint.available_rate
                for endpoint in self.infrastructure.endpoints(item)
            )
            if available + 1e-6 < required:
                reasons.append(
                    f"registered {item} provides {available:g}/min; "
                    f"fluid chemistry requires {required:g}/min"
                )
        return not reasons, tuple(dict.fromkeys(reasons))

    def _makes_gas_for_order(self) -> bool:
        """Whether a plain production order is this planner's to take.

        That is so when the product comes straight out of a chemical plant
        fed with petroleum gas and the player registered no gas supply. With
        a registered supply the mixed item-and-fluid planner pipes it in, and
        any deeper recipe tree is that planner's too.
        """

        target = str(self.stage.verification.get("target_item", ""))
        recipe = self._recipe_for_output(target) if target else None
        if recipe is None or self.stage.verification.get("output_rates"):
            return False
        fluids = {
            ingredient.name
            for ingredient in recipe.ingredients
            if ingredient.type == "fluid"
        }
        if "petroleum-gas" not in fluids or fluids - {"petroleum-gas", "water"}:
            return False
        return not any(
            str(value.get("fluid", "")) == "petroleum-gas"
            for value in self.snapshot.fluid_endpoints
        )

    def _needs_water(self) -> bool:
        return any(
            ingredient.name == "water" and ingredient.type == "fluid"
            for item in self._output_rates()
            for recipe in (self._recipe_for_output(item),)
            if recipe is not None
            for ingredient in recipe.ingredients
        )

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
            score=825.0 - len(plan.actions) / 1000.0,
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
        ctx = prepare_chemistry_context(
            self.mission,
            self.stage,
            self.snapshot,
            self.catalog,
            self.infrastructure,
            self._sizing(),
            capabilities,
        )
        refinery = emit_basic_refineries(ctx)
        chemistry = emit_chemical_outputs(
            ctx,
            refinery,
            self._recipe_for_output,
        )
        emit_local_solid_inputs(ctx, chemistry, self._recipe_for_output)

        sources = emit_chemistry_sources(ctx, refinery, chemistry)

        routing = route_chemistry_networks(
            ctx,
            refinery,
            chemistry,
            sources,
            capabilities,
            self._recipe_for_output,
        )

        commission_chemistry_machines(ctx, refinery, chemistry)

        plan = assemble_chemistry_plan(
            ctx,
            sketch,
            self.id,
            refinery,
            chemistry,
            sources,
            routing,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _sizing(self) -> dict[str, Any]:
        outputs = self._output_rates()
        if not outputs:
            raise MissionStrategyRequired(
                "fluid chemistry stage has no requested output rates"
            )
        machine_counts: dict[str, int] = {}
        fluid_inputs: Counter[str] = Counter()
        item_inputs: Counter[str] = Counter()
        fluid_draws: dict[str, list[tuple[float, float]]] = {}
        for output_item, output_rate in sorted(outputs.items()):
            recipe = self._recipe_for_output(output_item)
            if recipe is None or not recipe.enabled:
                raise MissionStrategyRequired(
                    f"no enabled deterministic chemistry recipe produces {output_item}"
                )
            products = [
                product
                for product in recipe.products
                if product.name == output_item
                and product.type == "item"
                and product.probability == 1
            ]
            if len(products) != 1 or products[0].amount <= 0:
                raise MissionStrategyRequired(
                    f"chemistry output {output_item} is probabilistic or ambiguous"
                )
            machine = self.infrastructure.machine("chemical-plant")
            crafts_per_minute = output_rate / products[0].amount
            capacity = machine.crafting_speed * 60 / recipe.energy
            machine_counts[output_item] = math.ceil(crafts_per_minute / capacity)
            for ingredient in recipe.ingredients:
                demand = crafts_per_minute * ingredient.amount
                if ingredient.type == "fluid":
                    fluid_inputs[ingredient.name] += demand
                    fluid_draws.setdefault(ingredient.name, []).append(
                        (
                            demand,
                            machine_counts[output_item] * capacity * ingredient.amount,
                        )
                    )
                else:
                    item_inputs[ingredient.name] += demand

        petroleum_rate = shared_fluid_supply(fluid_draws.get("petroleum-gas", ()))
        if petroleum_rate <= 0:
            raise MissionStrategyRequired(
                "fluid chemistry quote has no petroleum-gas demand"
            )
        refinery_recipe = self.catalog.recipes.get("basic-oil-processing")
        if refinery_recipe is None or not refinery_recipe.enabled:
            raise MissionStrategyRequired(
                "basic-oil-processing is not currently available"
            )
        petroleum_products = [
            product
            for product in refinery_recipe.products
            if product.name == "petroleum-gas"
            and product.type == "fluid"
            and product.probability == 1
        ]
        crude_ingredients = [
            ingredient
            for ingredient in refinery_recipe.ingredients
            if ingredient.name == "crude-oil" and ingredient.type == "fluid"
        ]
        if len(petroleum_products) != 1 or len(crude_ingredients) != 1:
            raise MissionStrategyRequired(
                "basic-oil-processing has unsupported products or inputs"
            )
        refinery = self.infrastructure.machine("oil-refinery")
        petroleum_per_refinery = (
            petroleum_products[0].amount
            * refinery.crafting_speed
            * 60
            / refinery_recipe.energy
        )
        refinery_count = math.ceil(petroleum_rate / petroleum_per_refinery)
        crude_rate = (
            petroleum_rate * crude_ingredients[0].amount / petroleum_products[0].amount
        )
        pumpjack_count = math.ceil(crude_rate / self.conservative_crude_per_pumpjack)
        return {
            "outputs": outputs,
            "machine_counts": machine_counts,
            "fluid_inputs": dict(fluid_inputs),
            "item_inputs": dict(item_inputs),
            "refinery_count": refinery_count,
            "pumpjack_count": pumpjack_count,
            "crude_rate": crude_rate,
        }

    def _output_rates(self) -> dict[str, float]:
        configured = self.stage.verification.get("output_rates") or {}
        if configured:
            return {
                str(item): float(rate)
                for item, rate in configured.items()
                if float(rate) > 0
            }
        target = str(self.stage.verification.get("target_item", ""))
        if str(self.stage.verification.get("domain", "")) in PRODUCTION_DOMAINS:
            rate = float(self.stage.verification.get("target_rate_per_minute", 0))
            return {target: rate} if target and rate > 0 else {}
        return {"plastic-bar": 180.0, "sulfur": 30.0}

    def _recipe_for_output(self, item: str):
        chemical_plant = self.catalog.machines.get("chemical-plant")
        categories = set(
            chemical_plant.categories if chemical_plant is not None else ()
        )
        candidates = [
            recipe
            for recipe in self.catalog.recipes.values()
            if recipe.enabled
            and recipe.category in categories
            and any(
                product.name == item and product.type == "item"
                for product in recipe.products
            )
        ]
        candidates.sort(
            key=lambda recipe: (recipe.name != item, recipe.energy, recipe.name)
        )
        return candidates[0] if candidates else None
