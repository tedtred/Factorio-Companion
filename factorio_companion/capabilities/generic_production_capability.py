from __future__ import annotations

from dataclasses import replace
from typing import Any

from factorio_companion.capabilities.site_support import (
    preview_area as _preview_area,
)
from factorio_companion.capabilities.solid_assembly import (
    SolidAssemblyCapabilityPlanner,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.world import (
    GoalSpec,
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
)
from factorio_companion.generic_production import (
    GenericProductionCompiler,
    validate_generic_topology,
)
from factorio_companion.models import WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner


class GenericProductionCapabilityPlanner:
    id = GenericProductionCompiler.id

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        planner: ProceduralPlanner,
        catalog_payload: dict[str, Any],
    ):
        self.mission = mission
        self.stage = stage
        self.snapshot = snapshot
        self.catalog = catalog
        self.planner = planner
        self._compiled: dict[str, PlanRevision] = {}
        self.catalog_payload = catalog_payload
        self.compiler = GenericProductionCompiler(catalog, planner)
        self.solid_planner = SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            snapshot,
            catalog,
            planner,
            goal_compiler=self._compile_goal,
            item_source_requirements=self._item_source_requirements,
        )

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._plan(sketch, capabilities)
        power_kw = float(plan.expected_metrics.get("estimated_power_kw", 0))
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=power_kw,
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=1000.0 - len(plan.actions) / 1000.0,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    @staticmethod
    def verify(
        plan: PlanRevision,
        observation: dict[str, Any],
    ) -> dict[str, Any]:
        measured = observation.get("measured_rates") or {}
        targets = plan.verification.targets if plan.verification else ()
        deficient = [
            target.item
            for target in targets
            if float(measured.get(target.item, 0)) < target.minimum_rate_per_minute
        ]
        return {"ok": not deficient, "deficient_items": deficient}

    @staticmethod
    def _target(sketch: PlanSketch) -> str:
        explicit = str(sketch.strategy_preferences.get("target_item", ""))
        if explicit:
            return explicit
        source_blocks = {
            flow.source_id for flow in sketch.topology_flows if flow.source_id
        }
        candidates = [
            block
            for block in sketch.topology_blocks
            if block.id not in source_blocks and (block.target_item or block.recipe)
        ]
        if not candidates:
            candidates = [
                block
                for block in sketch.topology_blocks
                if block.target_item or block.recipe
            ]
        candidates.sort(key=lambda block: block.id)
        if len(candidates) == 1:
            return candidates[0].target_item or candidates[0].recipe
        return ""

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        reasons: list[str] = []
        domain = str(sketch.strategy_preferences.get("domain", ""))
        if domain not in {
            "generic-production",
            GenericProductionCompiler.id,
        }:
            reasons.append(
                f"domain {domain or 'unspecified'} is not generic production"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the first generic production compiler supports Nauvis only")
        target = self._target(sketch)
        if not target:
            reasons.append("generic production requires one final topology output")
        elif target not in capabilities.recipes:
            reasons.append(f"recipe {target} is not currently unlocked")

        source_ids = {
            str(value.get("id", ""))
            for value in (
                *self.snapshot.input_endpoints,
                *self.snapshot.fluid_endpoints,
            )
            if value.get("id")
        }
        reasons.extend(
            issue.message
            for issue in validate_generic_topology(
                sketch,
                capabilities,
                self.catalog_payload,
                material_source_ids=source_ids,
            )
            if issue.severity == "error"
        )
        if target and target in capabilities.recipes:
            target_rate = float(
                sketch.strategy_preferences.get(
                    "target_rate_per_minute",
                    sketch.acceptance_metrics.get(target, 0),
                )
            )
            if target_rate <= 0:
                target_rate = self._default_target_rate(target)
            try:
                self.compiler.graph(
                    target,
                    target_rate,
                    "nauvis",
                    item_terminals={
                        str(value.get("item", ""))
                        for value in self.snapshot.input_endpoints
                        if value.get("item") and str(value.get("item", "")) != target
                    },
                    fluid_terminals={
                        str(value.get("fluid", ""))
                        for value in self.snapshot.fluid_endpoints
                        if value.get("fluid")
                    },
                )
            except ValueError as exc:
                reasons.append(str(exc))
        return not reasons, tuple(dict.fromkeys(reasons))

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        target = self._target(sketch)
        target_rate = float(
            sketch.strategy_preferences.get(
                "target_rate_per_minute",
                sketch.acceptance_metrics.get(target, 0),
            )
        )
        if target_rate > 0:
            return self.solid_planner.compile(sketch, capabilities)
        updated = replace(
            sketch,
            strategy_preferences={
                **sketch.strategy_preferences,
                "target_item": target,
                "target_rate_per_minute": self._default_target_rate(target),
            },
        )
        return self.solid_planner.compile(updated, capabilities)

    def _compile_goal(self, goal: GoalSpec) -> PlanRevision:
        return self.compiler.compile(goal, self.snapshot)

    def _item_source_requirements(
        self,
        target: str,
        target_rate: float,
        terminals: set[str],
    ) -> dict[str, float]:
        graph = self.compiler.graph(
            target,
            target_rate,
            "nauvis",
            item_terminals=terminals,
            fluid_terminals={
                str(value.get("fluid", ""))
                for value in self.snapshot.fluid_endpoints
                if value.get("fluid")
            },
        )
        return graph.item_requirements

    def _default_target_rate(self, target: str) -> float:
        recipe = self.catalog.recipe_for_product(target)
        if recipe is None:
            raise MissionStrategyRequired(f"no enabled recipe produces {target}")
        machine = self.catalog.machine_for_category(
            recipe.category,
            "nauvis",
        )
        product = next(
            (value for value in recipe.products if value.name == target),
            recipe.products[0],
        )
        return 60 * machine.crafting_speed / recipe.energy * product.amount
