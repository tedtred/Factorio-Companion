"""Plan one bounded Base catalog batch using compatibility contracts."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import replace
from typing import Any, Protocol

from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.technology import (
    CapabilitySnapshot,
    TechnologySpec,
)
from factorio_companion.contracts.models.topology import PlanSketch, TopologyBlock
from factorio_companion.contracts.models.world import FluidEndpoint, InputEndpoint
from factorio_companion.generic_production import GenericProductionCompiler
from factorio_companion.legacy_catalog import LegacyCatalog
from factorio_companion.models import WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog


class CatalogWorldPort(Protocol):
    def prototype_catalog(self, force: str = "player") -> dict[str, Any]: ...


class PlanCatalogBatch:
    def __init__(self, world: CatalogWorldPort) -> None:
        self._world = world

    def execute(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> PlanSketch:
        if mission.catalog_ledger is None:
            raise MissionStrategyRequired(
                "catalog stage has no authoritative stock ledger"
            )
        catalog_payload = self._world.prototype_catalog(mission.spec.force)
        legacy = LegacyCatalog.load().bind_runtime(
            catalog_payload,
            technologies,
        )
        batches = legacy.pending_batches(mission.catalog_ledger, limit=100)
        if not batches:
            raise MissionStrategyRequired(
                "catalog ledger has no pending deterministic batch"
            )
        enabled_recipes = {
            str(recipe.get("name", ""))
            for recipe in catalog_payload.get("recipes", [])
            if recipe.get("enabled", False)
        }
        batch = next(
            (value for value in batches if value.recipe in enabled_recipes),
            None,
        )
        if batch is None:
            names = ", ".join(value.recipe for value in batches[:5])
            raise MissionStrategyRequired(
                "catalog batches are waiting on currently locked recipes: " + names
            )
        if batch.mechanic_family not in {
            "fixed-recipe",
            "fluid-recipe",
            "catalyst",
            "centrifuging",
            "smelting",
        }:
            raise MissionStrategyRequired(
                f"catalog target {batch.item} requires the unimplemented "
                f"{batch.mechanic_family} capability family"
            )
        recipe_payload = next(
            (
                recipe
                for recipe in catalog_payload.get("recipes", [])
                if str(recipe.get("name", "")) == batch.recipe
            ),
            None,
        )
        if recipe_payload is None:
            raise MissionStrategyRequired(
                f"catalog recipe {batch.recipe} is missing from the live catalog"
            )
        production_item = self._production_item(
            batch.item,
            batch.recipe,
            batch.behavior_check,
            recipe_payload,
        )
        desired_rate = self.desired_rate(batch.amount, recipe_payload)
        source_snapshot = self.source_snapshot(mission)
        target_rate, window_ticks = self.batch_throughput(
            PrototypeCatalog.from_dict(catalog_payload),
            production_item,
            desired_rate,
            batch.amount,
            source_snapshot.input_endpoints,
            source_snapshot.fluid_endpoints,
        )
        zone_id = str(mission.envelope.expansion_zones[0].get("id", ""))
        planner_domain = (
            "smelting"
            if batch.mechanic_family == "smelting"
            else GenericProductionCompiler.id
        )
        block = TopologyBlock(
            id=f"{stage.id}-{production_item}",
            capability=planner_domain,
            objective=(f"Manufacture {batch.amount} {batch.item} into managed stock."),
            recipe=batch.recipe,
            target_item=production_item,
            target_rate_per_minute=target_rate,
            zone_id=zone_id,
            outputs=(
                {
                    "material_kind": "item",
                    "material_name": production_item,
                    "rate_per_minute": target_rate,
                },
            ),
            strategy_preferences={
                "buffer_kind": "managed-chest",
                "batch_amount": batch.amount,
            },
        )
        return PlanSketch(
            id=(
                f"{mission.spec.id}-{stage.id}-{batch.item}-{capabilities.fingerprint}"
            ),
            mission_id=mission.spec.id,
            stage_id=stage.id,
            objective=block.objective,
            surfaces=mission.envelope.approved_surfaces,
            zones=({"id": zone_id},),
            blocks=(block.to_dict(),),
            logistics_modes=(
                "belt",
                "underground-belt",
                "pipe",
                "underground-pipe",
                "managed-chest",
            ),
            strategy_preferences={
                "domain": planner_domain,
                "target_item": production_item,
                "target_rate_per_minute": target_rate,
                "catalog_target_ids": (batch.catalog_id,),
                "catalog_item": production_item,
                "catalog_recipe": batch.recipe,
                "catalog_amount": batch.amount,
                "catalog_behavior_check": batch.behavior_check,
                "catalog_behavior_item": batch.item,
                "catalog_mechanic_family": batch.mechanic_family,
                "batch_production": True,
                "catalog_window_ticks": window_ticks,
            },
            acceptance_metrics={production_item: target_rate * 0.9},
            capability_fingerprint=capabilities.fingerprint,
            sketch_schema=2,
        )

    @staticmethod
    def _production_item(
        catalog_item: str,
        recipe_name: str,
        behavior_check: str,
        recipe_payload: dict[str, Any],
    ) -> str:
        product_names = tuple(
            sorted(
                {
                    str(product.get("name", ""))
                    for product in recipe_payload.get("products", [])
                    if str(product.get("type", "item")) == "item"
                    and str(product.get("name", ""))
                    and float(product.get("probability", 1) or 0) > 0
                }
            )
        )
        if catalog_item in product_names:
            return catalog_item
        if len(product_names) != 1 or not behavior_check:
            raise MissionStrategyRequired(
                f"catalog recipe {recipe_name} does not produce "
                f"{catalog_item}: {', '.join(product_names) or 'no item output'}"
            )
        return product_names[0]

    @staticmethod
    def desired_rate(
        batch_amount: int,
        recipe_payload: dict[str, Any],
    ) -> float:
        desired_rate = max(1.0, math.ceil(batch_amount / 2))
        solid_ingredients = tuple(
            ingredient
            for ingredient in recipe_payload.get("ingredients", [])
            if str(ingredient.get("type", "item")) == "item"
        )
        if len(solid_ingredients) > 5:
            radial_cell_limit = min(
                120.0 / float(ingredient.get("amount", 1) or 1)
                for ingredient in solid_ingredients
            )
            desired_rate = min(desired_rate, radial_cell_limit)
        return desired_rate

    def source_snapshot(self, mission: MissionState) -> WorldSnapshot:
        snapshot_reader = getattr(self._world, "snapshot", None)
        snapshot = (
            snapshot_reader()
            if callable(snapshot_reader)
            else WorldSnapshot(
                tick=0,
                players=[],
                surfaces=list(mission.envelope.approved_surfaces),
            )
        )
        surface = mission.envelope.approved_surfaces[0]
        inputs_reader = getattr(self._world, "inputs", None)
        fluid_inputs_reader = getattr(self._world, "fluid_inputs", None)
        item_endpoints = (
            [
                {
                    **value.to_dict(),
                    "allocated_rate_per_minute": (value.allocated_rate_per_minute),
                    "available_rate_per_minute": (value.available_rate_per_minute),
                    "egress_available": value.egress_available,
                }
                for value in inputs_reader(
                    mission.spec.force,
                    surface,
                    mission.spec.owner_player,
                )
            ]
            if callable(inputs_reader)
            else snapshot.input_endpoints
        )
        fluid_endpoints = (
            [
                {
                    **value.to_dict(),
                    "allocated_rate_per_minute": (value.allocated_rate_per_minute),
                    "available_rate_per_minute": (value.available_rate_per_minute),
                }
                for value in fluid_inputs_reader(
                    mission.spec.force,
                    surface,
                    mission.spec.owner_player,
                )
            ]
            if callable(fluid_inputs_reader)
            else snapshot.fluid_endpoints
        )
        return replace(
            snapshot,
            input_endpoints=item_endpoints,
            fluid_endpoints=fluid_endpoints,
        )

    @staticmethod
    def batch_throughput(
        catalog: PrototypeCatalog,
        target_item: str,
        desired_rate: float,
        batch_amount: int,
        item_endpoints: Iterable[dict[str, Any] | InputEndpoint],
        fluid_endpoints: Iterable[dict[str, Any] | FluidEndpoint],
    ) -> tuple[float, int]:
        items = tuple(
            value
            if isinstance(value, InputEndpoint)
            else InputEndpoint.from_dict(value)
            for value in item_endpoints
        )
        fluids = tuple(
            value
            if isinstance(value, FluidEndpoint)
            else FluidEndpoint.from_dict(value)
            for value in fluid_endpoints
        )
        item_terminals = {
            endpoint.item for endpoint in items if endpoint.item != target_item
        }
        fluid_terminals = {endpoint.fluid for endpoint in fluids}
        try:
            graph = GenericProductionCompiler(catalog, None).graph(
                target_item,
                1.0,
                "nauvis",
                item_terminals=item_terminals,
                fluid_terminals=fluid_terminals,
            )
        except ValueError as exc:
            raise MissionStrategyRequired(str(exc)) from exc
        limits = [float(desired_rate)]
        missing: list[str] = []
        for item, per_output_rate in graph.item_requirements.items():
            available = sum(
                endpoint.available_rate for endpoint in items if endpoint.item == item
            )
            if available <= 0:
                missing.append(f"item {item}")
            elif per_output_rate > 0:
                limits.append(available / per_output_rate)
        for fluid, per_output_rate in graph.fluid_requirements.items():
            available = sum(
                endpoint.available_rate
                for endpoint in fluids
                if endpoint.fluid == fluid
            )
            if available <= 0:
                missing.append(f"fluid {fluid}")
            elif per_output_rate > 0:
                limits.append(available / per_output_rate)
        if missing:
            raise MissionStrategyRequired(
                "catalog batch has no available registered source for "
                + ", ".join(sorted(missing))
            )
        target_rate = min(limits)
        if target_rate <= 1e-6:
            raise MissionStrategyRequired(
                f"catalog batch throughput for {target_item} is zero"
            )
        minimum_rate = target_rate * 0.9
        production_ticks = math.ceil(
            max(1, int(batch_amount)) / minimum_rate * 3600 * 1.05
        )
        return round(target_rate, 6), max(7200, production_ticks)
