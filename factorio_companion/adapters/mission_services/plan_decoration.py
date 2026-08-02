"""Bind mission accounting and BlueprintIR evidence to a legacy plan DTO."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

from factorio_companion.blueprint_ir import (
    BlueprintIRError,
    PlanBlueprintCompiler,
)
from factorio_companion.capabilities.site_support import (
    planned_natural_clearances,
)
from factorio_companion.contracts.errors import (
    MissionStrategyRequired,
    TopologyValidationError,
)
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.planning import PlanRevision
from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    ValidationIssue,
)
from factorio_companion.factory_architecture import FactoryArchitecturePlanner
from factorio_companion.models import Position, WorldSnapshot
from factorio_companion.rail_network import (
    RailNetworkPlanner,
    RailServiceRequest,
)

from .stage_planning import CompiledMissionStage


class DecorateMissionPlan:
    def execute(
        self,
        compiled: CompiledMissionStage,
        mission: MissionState,
        stage: MissionStage,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        plan = compiled.plan
        quote = {
            **plan.mission_quote,
            "strategy_id": compiled.selected.id,
            "capability_fingerprint": capabilities.fingerprint,
        }
        if "gathering" in mission.envelope.allowed_actions:
            clearances = planned_natural_clearances(
                plan,
                compiled.snapshot.site_context or {},
                compiled.catalog,
            )
            if clearances:
                quote["natural_clearances"] = list(clearances)
        if mission.envelope.envelope_schema >= 2:
            self._add_architecture_quote(
                quote,
                mission,
                stage,
                sketch,
            )
            self._add_catalog_quote(
                quote,
                mission,
                sketch,
                plan,
                compiled,
            )
            if str(stage.verification.get("domain", "")) == "rail-deliveries":
                quote["rail_network"] = self._rail_network(
                    mission,
                    stage,
                    compiled.snapshot,
                    plan,
                    compiled.catalog_payload,
                ).to_dict()
        plan = replace(plan, mission_quote=quote)
        return self._add_blueprint_evidence(plan, capabilities, compiled)

    @staticmethod
    def _add_architecture_quote(
        quote: dict[str, Any],
        mission: MissionState,
        stage: MissionStage,
        sketch: PlanSketch,
    ) -> None:
        zone = next(
            (
                value
                for value in mission.envelope.expansion_zones
                if str(value.get("id", ""))
                == str((sketch.zones or ({},))[0].get("id", ""))
            ),
            mission.envelope.expansion_zones[0],
        )
        module_instances = FactoryArchitecturePlanner().place_modules(
            mission.spec.id,
            stage.id,
            mission.spec.architecture,
            sketch.blocks,
            zone,
            slot_offset=len(mission.module_instances),
        )
        quote.update(
            {
                "architecture": mission.spec.architecture.value,
                "catalog_profile_hash": mission.spec.catalog_profile_hash,
                "stock_targets_hash": mission.envelope.stock_targets_hash,
                "module_instances": [
                    instance.to_dict() for instance in module_instances
                ],
            }
        )

    @staticmethod
    def _add_catalog_quote(
        quote: dict[str, Any],
        mission: MissionState,
        sketch: PlanSketch,
        plan: PlanRevision,
        compiled: CompiledMissionStage,
    ) -> None:
        target_ids = tuple(
            str(value)
            for value in sketch.strategy_preferences.get(
                "catalog_target_ids",
                (),
            )
        )
        if not target_ids:
            return
        catalog_item = str(sketch.strategy_preferences.get("catalog_item", ""))
        quote["catalog_targets"] = list(target_ids)
        quote["catalog_item"] = catalog_item
        quote["catalog_amount"] = int(
            sketch.strategy_preferences.get("catalog_amount", 0)
        )
        final_action_ids = {
            action_id
            for block in plan.production_blocks
            if block.recipe == catalog_item
            for action_id in block.action_ids
        }
        quote["catalog_output_buffers"] = [
            {
                "entity": str(action.payload.get("entity", "")),
                "position": dict(action.payload.get("position") or {}),
            }
            for action in plan.actions
            if action.type == "build"
            and action.payload.get("position")
            and (
                action.id in final_action_ids
                or str(action.payload.get("block_id", "")).startswith(
                    f"smelting-{catalog_item}-buffer-"
                )
            )
            and compiled.catalog.entities.get(str(action.payload.get("entity", "")))
            is not None
            and compiled.catalog.entities[str(action.payload.get("entity", ""))].type
            in {
                "container",
                "logistic-container",
                "linked-container",
            }
        ]
        if not quote["catalog_output_buffers"]:
            raise MissionStrategyRequired(
                f"catalog target {catalog_item} has no managed output buffer"
            )
        behavior_check = str(
            sketch.strategy_preferences.get("catalog_behavior_check", "")
        )
        if behavior_check:
            quote["catalog_behavior_check"] = behavior_check
            quote["catalog_behavior_item"] = str(
                sketch.strategy_preferences.get(
                    "catalog_behavior_item",
                    catalog_item,
                )
            )

    @staticmethod
    def _rail_network(
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        plan: PlanRevision,
        catalog: dict[str, Any],
    ):
        stack_sizes = {
            str(value.get("name", "")): max(
                1,
                int(value.get("stack_size", 1)),
            )
            for value in catalog.get("items", [])
            if value.get("name")
        }
        patches = {
            str(value.get("name", "")): dict(value)
            for value in (snapshot.site_context or {}).get(
                "resource_patches",
                [],
            )
            if value.get("name")
        }
        requests: list[RailServiceRequest] = []
        for item, rate in sorted(
            (stage.verification.get("output_rates") or {}).items()
        ):
            patch = patches.get(str(item), {})
            patch_position = Position.from_dict(
                patch.get("position") or patch.get("center")
            )
            route_distance = max(
                257.0,
                math.hypot(
                    patch_position.x - plan.anchor.x,
                    patch_position.y - plan.anchor.y,
                ),
            )
            round_trip_minutes = max(
                1.0,
                route_distance * 2 / 600.0 + 0.5,
            )
            requests.append(
                RailServiceRequest(
                    id=f"{mission.spec.id}:{stage.id}:{str(item)}-service",
                    material_kind=("fluid" if str(item) == "crude-oil" else "item"),
                    material_name=str(item),
                    source_id=f"resource:{item}",
                    target_id=f"factory:{item}",
                    target_rate_per_minute=float(rate),
                    route_distance_tiles=route_distance,
                    round_trip_minutes=round_trip_minutes,
                    stack_size=stack_sizes.get(str(item), 1),
                    force_rail=True,
                )
            )
        return RailNetworkPlanner().build_network(
            network_id=f"{mission.spec.id}:{stage.id}:network",
            mission_id=mission.spec.id,
            force=mission.spec.force,
            surface=plan.goal.surface,
            architecture=mission.spec.architecture,
            requests=requests,
        )

    @staticmethod
    def _add_blueprint_evidence(
        plan: PlanRevision,
        capabilities: CapabilitySnapshot,
        compiled: CompiledMissionStage,
    ) -> PlanRevision:
        try:
            blueprint_ir = PlanBlueprintCompiler().compile(
                plan,
                compiled.catalog,
                capability_fingerprint=capabilities.fingerprint,
                available_entities=(
                    *capabilities.entities,
                    *capabilities.machines,
                ),
                available_recipes=capabilities.recipes,
            )
        except BlueprintIRError as exc:
            raise TopologyValidationError(
                (
                    ValidationIssue(
                        "blueprint_ir_validation_failed",
                        str(exc),
                        repair_options=(
                            "choose_another_zone",
                            "revise_logistics",
                            "reduce_rate",
                        ),
                    ),
                )
            ) from exc
        bounds = blueprint_ir.bounds
        return replace(
            plan,
            mission_quote={
                **plan.mission_quote,
                "blueprint_ir": {
                    "schema": blueprint_ir.ir_schema,
                    "fingerprint": blueprint_ir.fingerprint,
                    "entity_count": len(blueprint_ir.entities),
                    "tile_count": len(blueprint_ir.tiles),
                    "bounds": bounds.to_dict() if bounds is not None else None,
                    "backend": "native",
                    "factorio_authoritative": True,
                },
            },
        )
