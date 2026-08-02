from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

from factorio_companion.capabilities.site_support import (
    preview_area as _preview_area,
)
from factorio_companion.capabilities.site_support import (
    select_pole_name,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.world import (
    InputEndpoint,
)
from factorio_companion.contracts.models.technology import (
    CapabilitySnapshot,
)
from factorio_companion.contracts.models.mission import (
    MissionStage,
    MissionState,
)
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.contracts.models.planning import (
    PlanRevision,
    VerificationSpec,
)
from factorio_companion.models import WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.planning.types import MissingInputError

from .solid_assembly import SolidAssemblyCapabilityPlanner


class UraniumProcessingCapabilityPlanner:
    """Compile probabilistic uranium processing into verified isotope stock."""

    id = "nauvis-uranium-processing-v1"
    ore_rate_per_minute = 450.0
    u235_probability = 0.007
    u238_probability = 0.993

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        planner: ProceduralPlanner,
    ):
        self.mission = mission
        self.stage = stage
        self.snapshot = snapshot
        self.catalog = catalog
        self.planner = planner
        self._compiled: dict[str, PlanRevision] = {}

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        if domain != "uranium-processing":
            return False, (
                f"domain {domain or 'unspecified'} is not uranium processing",
            )
        reasons: list[str] = []
        if sketch.surfaces != ("nauvis",):
            reasons.append("the uranium-processing compiler supports Nauvis only")
        recipe = self.catalog.recipes.get("uranium-processing")
        if (
            recipe is None
            or not recipe.enabled
            or "uranium-processing" not in capabilities.recipes
        ):
            reasons.append("uranium-processing is not currently unlocked")
        machine = self.catalog.machines.get("centrifuge")
        if (
            machine is None
            or not machine.available
            or "centrifuge" not in capabilities.machines
            or "centrifuge" not in capabilities.entities
        ):
            reasons.append("centrifuge is not currently available")
        for entity in (
            "transport-belt",
            "fast-inserter",
            "steel-chest",
        ):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if not select_pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        if not (self.snapshot.site_context or {}).get("power_poles"):
            reasons.append("uranium processing has no existing power anchor")
        try:
            ProceduralPlanner.allocate_inputs(
                self._ore_endpoints(),
                {"uranium-ore": self._ore_rate()},
            )
        except MissingInputError as exc:
            reasons.append(str(exc))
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
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=860.0 - len(plan.actions) / 1000.0,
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
        targets = (
            plan.verification.contracts.get("stock_targets", {})
            if plan.verification
            else {}
        )
        stock = observation.get("stock_counts", {})
        missing = {
            item: max(0, int(amount) - int(stock.get(item, 0)))
            for item, amount in targets.items()
            if int(stock.get(item, 0)) < int(amount)
        }
        return {"ok": not missing, "missing": missing}

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        recipe = self.catalog.recipes.get("uranium-processing")
        if recipe is None:
            raise MissionStrategyRequired("uranium-processing recipe is unavailable")
        u235_product = next(
            (
                product
                for product in recipe.products
                if product.name == "uranium-235" and product.type == "item"
            ),
            None,
        )
        if u235_product is None:
            raise MissionStrategyRequired(
                "uranium-processing has no uranium-235 product"
            )
        ore_rate = self._ore_rate()
        ore_per_craft = next(
            (
                ingredient.amount
                for ingredient in recipe.ingredients
                if ingredient.name == "uranium-ore" and ingredient.type == "item"
            ),
            0.0,
        )
        if ore_per_craft <= 0:
            raise MissionStrategyRequired(
                "uranium-processing has no uranium-ore ingredient"
            )
        roll_rate = ore_rate / ore_per_craft
        synthetic_recipe = replace(
            recipe,
            products=(
                replace(
                    u235_product,
                    amount=1.0,
                    probability=1.0,
                ),
            ),
        )
        synthetic_catalog = replace(
            self.catalog,
            recipes={
                **self.catalog.recipes,
                "uranium-processing": synthetic_recipe,
            },
        )
        planner_stage = replace(
            self.stage,
            verification={
                "domain": "solid-assembly",
                "target_item": "uranium-235",
                "target_rate_per_minute": roll_rate,
                "minimum_output_buffers": 2,
                "defer_output_registration": True,
            },
        )
        adapter = SolidAssemblyCapabilityPlanner(
            self.mission,
            planner_stage,
            self.snapshot,
            synthetic_catalog,
            self.planner,
        )
        adapter_sketch = replace(
            sketch,
            strategy_preferences={
                **sketch.strategy_preferences,
                "domain": "solid-assembly",
                "target_item": "uranium-235",
                "target_rate_per_minute": roll_rate,
            },
        )
        plan = adapter._plan(adapter_sketch, capabilities)
        final_blocks = [
            block
            for block in plan.production_blocks
            if block.recipe == "uranium-processing"
        ]
        final_action_ids = {
            action_id for block in final_blocks for action_id in block.action_ids
        }
        chest_actions = sorted(
            (
                action
                for action in plan.actions
                if action.id in final_action_ids
                and action.type == "build"
                and synthetic_catalog.entities.get(
                    str(action.payload.get("entity", ""))
                )
                is not None
                and synthetic_catalog.entities[
                    str(action.payload.get("entity", ""))
                ].type
                in {"container", "logistic-container", "linked-container"}
            ),
            key=lambda action: (
                float(action.payload["position"]["y"]),
                float(action.payload["position"]["x"]),
                action.id,
            ),
        )
        if len(chest_actions) < 2:
            raise MissionStrategyRequired(
                "uranium processing needs at least two managed isotope buffers"
            )
        split = math.ceil(len(chest_actions) / 2)
        u235_rate = roll_rate * self.u235_probability
        u238_rate = roll_rate * self.u238_probability
        plan = adapter._register_output_contracts(
            plan,
            "uranium-235",
            u235_rate * split / len(chest_actions),
            final_recipe="uranium-processing",
            chest_indexes=tuple(range(1, split + 1)),
        )
        plan = adapter._register_output_contracts(
            plan,
            "uranium-238",
            u238_rate * (len(chest_actions) - split) / len(chest_actions),
            final_recipe="uranium-processing",
            chest_indexes=tuple(range(split + 1, len(chest_actions) + 1)),
        )
        stock_targets, catalog_targets = self._stock_targets()
        stock_buffers = [
            {
                "entity": str(action.payload["entity"]),
                "position": dict(action.payload["position"]),
            }
            for action in chest_actions
        ]
        endpoint_contracts = list(
            (plan.verification.contracts if plan.verification else {}).get(
                "endpoints",
                [],
            )
        )
        deadline_ticks = max(
            21600,
            math.ceil(
                stock_targets["uranium-235"] / max(u235_rate, 1e-9) * 3600 * 1.25
            ),
        )
        verification = VerificationSpec(
            "",
            0,
            0,
            warmup_ticks=0,
            window_ticks=0,
            deadline_ticks=deadline_ticks,
            domain="uranium-processing-stock",
            contracts={
                "endpoints": endpoint_contracts,
                "stock_buffers": stock_buffers,
                "stock_targets": stock_targets,
            },
        )
        quote = {
            **plan.mission_quote,
            "materials": dict(plan.required_items),
            "power_kw": float(plan.expected_metrics.get("estimated_power_kw", 0)),
            "ore_rate_per_minute": ore_rate,
            "isotope_rates": {
                "uranium-235": u235_rate,
                "uranium-238": u238_rate,
            },
            "prestock_catalog_targets": [
                {
                    "item": item,
                    "amount": amount,
                    "catalog_targets": list(catalog_targets.get(item, ())),
                    "buffers": stock_buffers,
                }
                for item, amount in sorted(stock_targets.items())
            ],
        }
        plan = replace(
            plan,
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            title=self.stage.objective,
            summary=(
                "Nine deterministic centrifuge cells process registered uranium "
                "ore while authoritative mixed buffers accumulate both isotopes."
            ),
            acceptance_criteria=(
                "Every centrifuge runs the currently unlocked "
                "uranium-processing recipe.",
                "Managed buffers contain at least 200 uranium-235 and 200 uranium-238.",
                "Filtered registered endpoints expose both isotopes to later recipes.",
            ),
            expected_metrics={
                "uranium-235-stock": float(stock_targets["uranium-235"]),
                "uranium-238-stock": float(stock_targets["uranium-238"]),
                "uranium-ore": ore_rate,
                "estimated_power_kw": float(
                    plan.expected_metrics.get("estimated_power_kw", 0)
                ),
            },
            planner_version=self.id,
            verification=verification,
            revision_schema=6,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _ore_rate(self) -> float:
        return max(
            1.0,
            float(
                self.stage.verification.get(
                    "ore_rate_per_minute",
                    self.ore_rate_per_minute,
                )
            ),
        )

    def _ore_endpoints(self) -> tuple[InputEndpoint, ...]:
        return tuple(
            sorted(
                (
                    endpoint
                    for endpoint in (
                        value
                        if isinstance(value, InputEndpoint)
                        else InputEndpoint.from_dict(value)
                        for value in self.snapshot.input_endpoints
                    )
                    if endpoint.item == "uranium-ore"
                    and endpoint.force == self.mission.spec.force
                    and endpoint.surface == "nauvis"
                    and endpoint.owner_player == self.mission.spec.owner_player
                    and endpoint.unit_number > 0
                ),
                key=lambda endpoint: (
                    endpoint.position.y,
                    endpoint.position.x,
                    endpoint.id,
                ),
            )
        )

    def _stock_targets(
        self,
    ) -> tuple[dict[str, int], dict[str, tuple[str, ...]]]:
        stock_targets = {
            "uranium-235": 200,
            "uranium-238": 200,
        }
        catalog_targets: dict[str, tuple[str, ...]] = {}
        ledger = self.mission.catalog_ledger
        if ledger is not None:
            for item in tuple(stock_targets):
                matching = [target for target in ledger.targets if target.item == item]
                if matching:
                    stock_targets[item] = max(
                        target.stock_amount for target in matching
                    )
                    catalog_targets[item] = tuple(
                        sorted(
                            target.catalog_id
                            for target in matching
                            if target.catalog_id
                        )
                    )
        return stock_targets, catalog_targets
