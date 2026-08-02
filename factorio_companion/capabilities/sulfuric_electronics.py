from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from itertools import permutations
from typing import Any

from factorio_companion.capabilities.production_infrastructure import (
    ProductionInfrastructure,
)
from factorio_companion.capabilities.site_support import (
    append_managed_fluid_outputs as _append_managed_fluid_outputs,
)
from factorio_companion.capabilities.site_support import (
    approved_surface_zone,
    select_chest_name,
    select_pole_name,
    verify_production_rates,
)
from factorio_companion.capabilities.site_support import (
    area_for_previews as _area_for_previews,
)
from factorio_companion.capabilities.site_support import (
    distance_squared as _distance_squared,
)
from factorio_companion.capabilities.site_support import (
    mission_zone_boundary_tiles as _mission_zone_boundary_tiles,
)
from factorio_companion.capabilities.site_support import (
    position_in_zone as _position_in_zone,
)
from factorio_companion.capabilities.site_support import (
    position_tile as _position_tile,
)
from factorio_companion.capabilities.site_support import (
    preview_area as _preview_area,
)
from factorio_companion.capabilities.site_support import (
    site_water_tiles as _site_water_tiles,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.enums import (
    RiskLevel,
)
from factorio_companion.contracts.models.world import (
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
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
    PlanAction,
    PlanRevision,
    VerificationSpec,
    VerificationTarget,
)
from factorio_companion.geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
)
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.planning.packages import (
    make_work_packages as _make_work_packages,
)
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
            *self._output_rates(),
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
            sizing = self._electronics_sizing()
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
        context = self.snapshot.site_context or {}
        zone = approved_surface_zone(self.mission, "nauvis")
        if not any(
            _position_in_zone(Position.from_dict(value.get("position")), zone)
            for value in context.get("power_poles", [])
        ):
            reasons.append("sulfuric electronics has no in-zone power anchor")
        if not any(
            _position_in_zone(Position.from_dict(value.get("position")), zone)
            for value in context.get("offshore_pump_placements", [])
        ):
            reasons.append("bounded mission zone has no offshore-pump placement")
        wells = [
            value
            for value in context.get("resource_samples_by_name", {}).get(
                "crude-oil",
                [],
            )
            if _position_in_zone(Position.from_dict(value.get("position")), zone)
        ]
        if len(wells) < sizing["pumpjack_count"]:
            reasons.append(
                f"bounded survey has {len(wells)} crude-oil wells; "
                f"the quote needs {sizing['pumpjack_count']}"
            )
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
            score=790.0 - len(plan.actions) / 1000.0,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def _electronics_sizing(self) -> dict[str, Any]:
        outputs = self._output_rates()
        unsupported = sorted(set(outputs) - {"processing-unit", "battery"})
        if unsupported:
            raise MissionStrategyRequired(
                "sulfuric electronics cannot produce " + ", ".join(unsupported)
            )
        if not outputs:
            raise MissionStrategyRequired(
                "sulfuric electronics has no requested outputs"
            )
        machine_counts: dict[str, int] = {}
        item_inputs: Counter[str] = Counter()
        process_acid_rate = 0.0
        power_kw = 0.0
        for output_item, output_rate in sorted(outputs.items()):
            recipe = self.catalog.recipes.get(output_item)
            if recipe is None or not recipe.enabled:
                raise MissionStrategyRequired(
                    f"recipe {output_item} is not currently available"
                )
            output = next(
                (
                    value
                    for value in recipe.products
                    if value.name == output_item
                    and value.type == "item"
                    and value.probability == 1
                ),
                None,
            )
            if output is None or output.amount <= 0:
                raise MissionStrategyRequired(
                    f"{output_item} has no deterministic item output"
                )
            machine = self.catalog.machine_for_category(
                recipe.category,
                "nauvis",
            )
            crafts = output_rate / output.amount
            capacity = machine.crafting_speed * 60 / recipe.energy
            machine_counts[output_item] = math.ceil(crafts / capacity)
            power_kw += machine_counts[output_item] * machine.energy_usage_kw
            for ingredient in recipe.ingredients:
                demand = crafts * ingredient.amount
                if ingredient.type == "fluid":
                    if ingredient.name != "sulfuric-acid":
                        raise MissionStrategyRequired(
                            f"{output_item} requires unsupported fluid "
                            f"{ingredient.name}"
                        )
                    process_acid_rate += demand
                else:
                    item_inputs[ingredient.name] += demand

        acid_output_rate = max(
            0.0,
            float(
                (self.stage.verification.get("fluid_output_rates") or {}).get(
                    "sulfuric-acid",
                    0,
                )
            ),
        )
        acid_rate = process_acid_rate + acid_output_rate

        acid_recipe = self.catalog.recipes.get("sulfuric-acid")
        sulfur_recipe = self.catalog.recipes.get("sulfur")
        if acid_recipe is None or sulfur_recipe is None:
            raise MissionStrategyRequired(
                "sulfur and sulfuric-acid recipes are required"
            )
        acid_output = next(
            value for value in acid_recipe.products if value.name == "sulfuric-acid"
        )
        acid_crafts = acid_rate / acid_output.amount
        acid_machine = self.infrastructure.machine("chemical-plant")
        acid_count = max(
            1,
            math.ceil(
                acid_crafts / (acid_machine.crafting_speed * 60 / acid_recipe.energy)
            ),
        )
        sulfur_demand = acid_crafts * next(
            value.amount for value in acid_recipe.ingredients if value.name == "sulfur"
        )
        item_inputs["iron-plate"] += acid_crafts * next(
            value.amount
            for value in acid_recipe.ingredients
            if value.name == "iron-plate"
        )
        sulfur_output = next(
            value for value in sulfur_recipe.products if value.name == "sulfur"
        )
        sulfur_crafts = sulfur_demand / sulfur_output.amount
        sulfur_count = max(
            1,
            math.ceil(
                sulfur_crafts
                / (acid_machine.crafting_speed * 60 / sulfur_recipe.energy)
            ),
        )
        petroleum_rate = sulfur_crafts * next(
            value.amount
            for value in sulfur_recipe.ingredients
            if value.name == "petroleum-gas"
        )
        water_rate = sulfur_crafts * next(
            value.amount for value in sulfur_recipe.ingredients if value.name == "water"
        ) + acid_crafts * next(
            value.amount for value in acid_recipe.ingredients if value.name == "water"
        )
        refinery_recipe = self.catalog.recipes.get("basic-oil-processing")
        refinery = self.infrastructure.machine("oil-refinery")
        if refinery_recipe is None:
            raise MissionStrategyRequired("basic-oil-processing is required")
        petroleum_output = next(
            value for value in refinery_recipe.products if value.name == "petroleum-gas"
        )
        petroleum_capacity = (
            petroleum_output.amount
            * refinery.crafting_speed
            * 60
            / refinery_recipe.energy
        )
        refinery_count = max(1, math.ceil(petroleum_rate / petroleum_capacity))
        crude_rate = petroleum_rate * (
            next(
                value.amount
                for value in refinery_recipe.ingredients
                if value.name == "crude-oil"
            )
            / petroleum_output.amount
        )
        return {
            "outputs": outputs,
            "machine_counts": machine_counts,
            "acid_count": acid_count,
            "sulfur_count": sulfur_count,
            "refinery_count": refinery_count,
            "pumpjack_count": max(
                1,
                math.ceil(crude_rate / self.conservative_crude_per_pumpjack),
            ),
            "crude_rate": crude_rate,
            "petroleum_rate": petroleum_rate,
            "water_rate": water_rate,
            "acid_rate": acid_rate,
            "process_acid_rate": process_acid_rate,
            "acid_output_rate": acid_output_rate,
            "sulfur_rate": sulfur_demand,
            "item_inputs": dict(item_inputs),
            "estimated_power_kw": power_kw
            + (acid_count + sulfur_count) * acid_machine.energy_usage_kw
            + refinery_count * refinery.energy_usage_kw,
        }

    def _output_rates(self) -> dict[str, float]:
        configured = self.stage.verification.get("output_rates") or {}
        return {
            str(item): float(rate)
            for item, rate in sorted(
                (
                    configured
                    or {
                        "processing-unit": 10.0,
                        "battery": 4.0,
                    }
                ).items()
            )
            if float(rate) > 0
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        sizing = self._electronics_sizing()
        allocations = ProceduralPlanner.allocate_inputs(
            self.infrastructure.endpoints(),
            sizing["item_inputs"],
        )
        context = self.snapshot.site_context or {}
        zone = approved_surface_zone(self.mission, "nauvis")
        chest_name = select_chest_name(capabilities)
        pole_name = select_pole_name(capabilities)
        inserter_name = (
            "fast-inserter" if "fast-inserter" in capabilities.entities else "inserter"
        )
        if not chest_name or not pole_name:
            raise MissionStrategyRequired(
                "sulfuric electronics requires a chest and electric pole"
            )
        blocked_world = {
            _position_tile(Position.from_dict(value.get("position")))
            for value in context.get("blockers", [])
        }
        blocked_world.update(
            _position_tile(Position.from_dict(value.get("position")))
            for value in context.get("power_poles", [])
        )
        endpoint_tiles = {
            _position_tile(endpoint.position)
            for endpoint in self.infrastructure.endpoints()
        }
        water_tiles = _site_water_tiles(context)
        crude_points = [
            Position.from_dict(value.get("position"))
            for value in context.get("resource_samples_by_name", {}).get(
                "crude-oil",
                [],
            )
            if _position_in_zone(Position.from_dict(value.get("position")), zone)
        ]
        resource_tiles = {_position_tile(value) for value in crude_points}
        leased_endpoints = [
            endpoint
            for endpoint in self.infrastructure.endpoints()
            if any(
                allocation.endpoint_id == endpoint.id
                and allocation.allocated_rate_per_minute > 0
                for allocation in allocations
            )
        ]
        preferred_anchor = None
        if leased_endpoints:
            preferred_anchor = Position(
                (
                    sum(endpoint.position.x for endpoint in leased_endpoints)
                    / len(leased_endpoints)
                    + 64
                ),
                sum(endpoint.position.y for endpoint in leased_endpoints)
                / len(leased_endpoints),
            )
        anchor = self.infrastructure.component_anchor(
            blocked_world | endpoint_tiles | water_tiles | resource_tiles,
            width=112,
            height=72,
            preferred=preferred_anchor,
        )
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        output_contracts: list[dict[str, Any]] = []

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            recipe: str = "",
            depends_on: tuple[str, ...] = (),
        ) -> str:
            normalized = Position(
                math.floor(position.x) + 0.5,
                math.floor(position.y) + 0.5,
            )
            tile = _position_tile(normalized)
            existing = entity_at.get(tile)
            if existing is not None:
                if existing[0] != entity:
                    raise MissionStrategyRequired(
                        f"sulfuric electronics collision at {tile[0]},{tile[1]}"
                    )
                return existing[1]
            if tile in blocked_world or tile in occupied:
                raise MissionStrategyRequired(
                    f"existing structure blocks sulfuric electronics at "
                    f"{tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            payload: dict[str, Any] = {
                "entity": entity,
                "item": entity,
                "position": normalized.to_dict(),
                "direction": int(direction),
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
            }
            if recipe:
                payload["recipe"] = recipe
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    depends_on=depends_on,
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": normalized.to_dict(),
                    "direction": int(direction),
                    "role": role,
                    "block_id": block_id,
                }
            )
            required[entity] += 1
            entity_at[tile] = (entity, action_id)
            if entity == "transport-belt":
                belt_tiles.add(tile)
            else:
                occupied.add(tile)
            return action_id

        def reserve_machine(position: Position, radius: int) -> None:
            tile_x, tile_y = _position_tile(position)
            occupied.update(
                (x, y)
                for x in range(tile_x - radius, tile_x + radius + 1)
                for y in range(tile_y - radius, tile_y + radius + 1)
            )

        refinery_machine = self.infrastructure.machine("oil-refinery")
        chemical_machine = self.infrastructure.machine("chemical-plant")
        refinery_recipe = self.catalog.recipes["basic-oil-processing"]
        refinery_positions: list[Position] = []
        refinery_actions: list[str] = []
        refinery_input_ports: list[Position] = []
        refinery_input_directions: list[int] = []
        refinery_output_ports: list[Position] = []
        refinery_output_directions: list[int] = []
        for index in range(sizing["refinery_count"]):
            position = anchor.offset(0, index * 10)
            action_id = add_build(
                "oil-refinery",
                position,
                Direction.NORTH,
                "basic-oil-processing",
                f"oil-refining-{index + 1:02d}",
                recipe="basic-oil-processing",
            )
            reserve_machine(position, 2)
            refinery_positions.append(position)
            refinery_actions.append(action_id)
            port, direction = self.infrastructure.recipe_fluid_connection(
                refinery_machine,
                refinery_recipe,
                "crude-oil",
                position,
                production_type="input",
                prefer="west",
            )
            refinery_input_ports.append(port)
            refinery_input_directions.append(direction)
            port, direction = self.infrastructure.recipe_fluid_connection(
                refinery_machine,
                refinery_recipe,
                "petroleum-gas",
                position,
                production_type="output",
                prefer="east",
            )
            refinery_output_ports.append(port)
            refinery_output_directions.append(direction)

        sulfur_recipe = self.catalog.recipes["sulfur"]
        acid_recipe = self.catalog.recipes["sulfuric-acid"]
        sulfur_positions: list[Position] = []
        sulfur_actions: list[str] = []
        sulfur_ports: dict[str, list[tuple[Position, int]]] = {
            "water": [],
            "petroleum-gas": [],
        }
        for index in range(sizing["sulfur_count"]):
            position = anchor.offset(16, index * 8)
            action_id = add_build(
                "chemical-plant",
                position,
                Direction.EAST,
                "sulfur",
                f"sulfur-{index + 1:02d}",
                recipe="sulfur",
            )
            reserve_machine(position, 1)
            sulfur_positions.append(position)
            sulfur_actions.append(action_id)
            for fluid in ("water", "petroleum-gas"):
                sulfur_ports[fluid].append(
                    self.infrastructure.recipe_fluid_connection(
                        chemical_machine,
                        sulfur_recipe,
                        fluid,
                        position,
                        production_type="input",
                        prefer="north" if fluid == "petroleum-gas" else "south",
                        direction=Direction.EAST,
                    )
                )

        acid_positions: list[Position] = []
        acid_actions: list[str] = []
        acid_water_ports: list[tuple[Position, int]] = []
        acid_output_ports: list[tuple[Position, int]] = []
        for index in range(sizing["acid_count"]):
            position = anchor.offset(32, index * 8)
            acid_machine_direction = Direction.WEST
            action_id = add_build(
                "chemical-plant",
                position,
                acid_machine_direction,
                "sulfuric-acid",
                f"sulfuric-acid-{index + 1:02d}",
                recipe="sulfuric-acid",
            )
            reserve_machine(position, 1)
            acid_positions.append(position)
            acid_actions.append(action_id)
            acid_water_ports.append(
                self.infrastructure.recipe_fluid_connection(
                    chemical_machine,
                    acid_recipe,
                    "water",
                    position,
                    production_type="input",
                    prefer="south",
                    direction=acid_machine_direction,
                )
            )
            acid_output_ports.append(
                self.infrastructure.recipe_fluid_connection(
                    chemical_machine,
                    acid_recipe,
                    "sulfuric-acid",
                    position,
                    production_type="output",
                    prefer="east",
                    direction=acid_machine_direction,
                )
            )

        process_positions: dict[str, list[Position]] = {}
        process_actions: dict[str, list[str]] = {}
        process_acid_ports: list[tuple[Position, int, str]] = []
        row_y = {
            "battery": anchor.y,
            "processing-unit": anchor.y + 24,
        }
        for output_item in sorted(sizing["outputs"]):
            recipe = self.catalog.recipes[output_item]
            machine = self.catalog.machine_for_category(
                recipe.category,
                "nauvis",
            )
            positions: list[Position] = []
            machine_actions: list[str] = []
            for index in range(sizing["machine_counts"][output_item]):
                position = Position(
                    anchor.x + 48 + index * 8,
                    row_y[output_item],
                )
                block_id = f"{output_item}-{index + 1:02d}"
                machine_direction = (
                    Direction.WEST if output_item == "battery" else Direction.NORTH
                )
                action_id = add_build(
                    machine.name,
                    position,
                    machine_direction,
                    output_item,
                    block_id,
                    recipe=recipe.name,
                )
                reserve_machine(position, 1)
                positions.append(position)
                machine_actions.append(action_id)
                process_acid_ports.append(
                    (
                        *self.infrastructure.recipe_fluid_connection(
                            machine,
                            recipe,
                            "sulfuric-acid",
                            position,
                            production_type="input",
                            prefer="south",
                            direction=machine_direction,
                        ),
                        action_id,
                    )
                )
                output_inserter = add_build(
                    inserter_name,
                    position.offset(2, 0),
                    Direction.WEST,
                    f"output:{output_item}",
                    block_id,
                    depends_on=(action_id,),
                )
                chest_position = position.offset(3, 0)
                output_chest = add_build(
                    chest_name,
                    chest_position,
                    Direction.NORTH,
                    f"buffer:{output_item}",
                    block_id,
                    depends_on=(output_inserter,),
                )
                endpoint_id = (
                    f"fc-mission-input-{self.mission.spec.id}-"
                    f"{self.stage.id}-{output_item}-{index + 1:02d}"
                )
                register_id = f"register-{output_item}-{index + 1:02d}"
                per_machine_rate = (
                    sizing["outputs"][output_item]
                    / sizing["machine_counts"][output_item]
                )
                actions.append(
                    PlanAction(
                        register_id,
                        "register_input",
                        f"Register {output_item} output.",
                        {
                            "endpoint_id": endpoint_id,
                            "entity": chest_name,
                            "item": output_item,
                            "rate_per_minute": per_machine_rate,
                            "position": chest_position.to_dict(),
                            "owner_player": self.mission.spec.owner_player,
                            "block_id": block_id,
                        },
                        depends_on=(output_chest,),
                        idempotency_key=(
                            f"{self.mission.spec.id}:{self.stage.id}:{register_id}"
                        ),
                    )
                )
                output_contracts.append(
                    {
                        "endpoint_id": endpoint_id,
                        "item": output_item,
                        "rate_per_minute": per_machine_rate,
                        "position": chest_position.to_dict(),
                    }
                )
            process_positions[output_item] = positions
            process_actions[output_item] = machine_actions

        item_trunks: dict[str, list[Position]] = {}

        def horizontal_trunk(
            item: str,
            centers: list[Position],
            belt_y: float,
            *,
            long_handed: bool = False,
            side: str = "north",
        ) -> None:
            if not centers:
                return
            left = math.floor(min(value.x for value in centers)) - 8
            right = max(
                math.floor(max(value.x for value in centers)) + 3,
                math.floor(anchor.x) + 104,
            )
            trunk_positions: list[Position] = []
            for tile_x in range(left, right + 1):
                belt_position = Position(tile_x + 0.5, belt_y)
                add_build(
                    "transport-belt",
                    belt_position,
                    Direction.EAST,
                    f"input:{item}",
                    f"input-{item}",
                )
                trunk_positions.append(belt_position)
            item_trunks[item] = trunk_positions
            for center in centers:
                machine_action = next(
                    action.id
                    for action in actions
                    if action.type == "build"
                    and action.payload.get("recipe")
                    and _position_tile(
                        Position.from_dict(action.payload.get("position"))
                    )
                    == _position_tile(center)
                )
                inserter_x = center.x + (1 if long_handed else 0)
                inserter_y = center.y - 2 if side == "north" else center.y + 2
                add_build(
                    "long-handed-inserter" if long_handed else inserter_name,
                    Position(inserter_x, inserter_y),
                    Direction.NORTH if side == "north" else Direction.SOUTH,
                    f"feed:{item}",
                    f"input-{item}",
                    depends_on=(machine_action,),
                )

        if acid_positions:
            iron_centers = [
                *acid_positions,
                *process_positions.get("battery", []),
            ]
            horizontal_trunk(
                "iron-plate",
                iron_centers,
                anchor.y - 3,
            )
        horizontal_trunk(
            "copper-plate",
            process_positions.get("battery", []),
            anchor.y + 3,
            side="south",
        )
        horizontal_trunk(
            "electronic-circuit",
            process_positions.get("processing-unit", []),
            anchor.y + 27,
            side="south",
        )
        horizontal_trunk(
            "advanced-circuit",
            process_positions.get("processing-unit", []),
            anchor.y + 28,
            long_handed=True,
            side="south",
        )

        sulfur_source = sulfur_positions[0]
        acid_target = acid_positions[0]
        sulfur_output = add_build(
            inserter_name,
            sulfur_source.offset(2, 0),
            Direction.WEST,
            "output:sulfur",
            "sulfur-transfer",
            depends_on=(sulfur_actions[0],),
        )
        previous = sulfur_output
        for tile_x in range(
            math.floor(sulfur_source.x) + 3,
            math.floor(acid_target.x) - 2,
        ):
            previous = add_build(
                "transport-belt",
                Position(tile_x + 0.5, sulfur_source.y),
                Direction.EAST,
                "route:sulfur",
                "sulfur-transfer",
                depends_on=(previous,),
            )
        add_build(
            inserter_name,
            acid_target.offset(-2, 0),
            Direction.WEST,
            "feed:sulfur",
            "sulfur-transfer",
            depends_on=(acid_actions[0], previous),
        )

        used_inputs: list[InputEndpoint] = []

        pumpjack_positions = self.infrastructure.select_crude_wells(
            crude_points,
            sizing["pumpjack_count"],
            blocked_world | occupied | belt_tiles,
            reference=anchor,
        )
        pumpjack_spec = self.catalog.entities["pumpjack"]
        pumpjack_ports: list[tuple[Position, int, str]] = []
        for index, position in enumerate(pumpjack_positions, start=1):
            action_id = add_build(
                "pumpjack",
                position,
                Direction.NORTH,
                "extract:crude-oil",
                f"crude-oil-{index:02d}",
            )
            reserve_machine(position, 1)
            port, direction = self.infrastructure.entity_fluid_connection(
                pumpjack_spec,
                position,
                Direction.NORTH,
                "output",
                "north",
            )
            pumpjack_ports.append((port, direction, action_id))

        offshore_spec = self.catalog.entities["offshore-pump"]
        offshore_placement = min(
            (
                value
                for value in context.get("offshore_pump_placements", [])
                if _position_in_zone(
                    Position.from_dict(value.get("position")),
                    zone,
                )
            ),
            key=lambda value: (
                _distance_squared(
                    Position.from_dict(value.get("position")),
                    acid_positions[0],
                ),
                float(value.get("position", {}).get("y", 0)),
                float(value.get("position", {}).get("x", 0)),
                int(value.get("direction", 0)),
            ),
        )
        offshore_position = Position.from_dict(offshore_placement.get("position"))
        offshore_direction = int(offshore_placement.get("direction", Direction.NORTH))
        offshore_action = add_build(
            "offshore-pump",
            offshore_position,
            offshore_direction,
            "extract:water",
            "water-intake",
        )
        water_port, water_direction = self.infrastructure.entity_fluid_connection(
            offshore_spec,
            offshore_position,
            offshore_direction,
            "output",
            "nearest",
        )

        fluid_requests: list[FluidRouteRequest] = []
        for index, (port, direction, action_id) in enumerate(
            pumpjack_ports,
            start=1,
        ):
            refinery_index = min(
                range(len(refinery_input_ports)),
                key=lambda value: (
                    _distance_squared(port, refinery_input_ports[value]),
                    value,
                ),
            )
            fluid_requests.append(
                FluidRouteRequest(
                    f"crude-source-{index:02d}",
                    "crude-oil",
                    port,
                    refinery_input_ports[refinery_index],
                    source_dependency=action_id,
                    target_dependency=refinery_actions[refinery_index],
                    block_id="crude-trunk",
                    source_clearance=self.infrastructure.port_clearance(
                        port, direction
                    ),
                    target_clearance=self.infrastructure.port_clearance(
                        refinery_input_ports[refinery_index],
                        refinery_input_directions[refinery_index],
                    ),
                )
            )
        petroleum_hub = refinery_output_ports[0]
        for index in range(1, len(refinery_output_ports)):
            fluid_requests.append(
                FluidRouteRequest(
                    f"petroleum-source-{index + 1:02d}",
                    "petroleum-gas",
                    refinery_output_ports[index],
                    petroleum_hub,
                    source_dependency=refinery_actions[index],
                    target_dependency=refinery_actions[0],
                    block_id="petroleum-trunk",
                    source_clearance=self.infrastructure.port_clearance(
                        refinery_output_ports[index],
                        refinery_output_directions[index],
                    ),
                    target_clearance=self.infrastructure.port_clearance(
                        petroleum_hub,
                        refinery_output_directions[0],
                    ),
                )
            )
        for index, ((port, direction), action_id) in enumerate(
            zip(sulfur_ports["petroleum-gas"], sulfur_actions, strict=False),
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    f"petroleum-consumer-{index:02d}",
                    "petroleum-gas",
                    petroleum_hub,
                    port,
                    source_dependency=refinery_actions[0],
                    target_dependency=action_id,
                    block_id="petroleum-trunk",
                    source_clearance=self.infrastructure.port_clearance(
                        petroleum_hub,
                        refinery_output_directions[0],
                    ),
                    target_clearance=self.infrastructure.port_clearance(
                        port, direction
                    ),
                )
            )
        water_consumers = [
            *(
                (port, direction, action_id)
                for (port, direction), action_id in zip(
                    sulfur_ports["water"],
                    sulfur_actions,
                    strict=False,
                )
            ),
            *(
                (port, direction, action_id)
                for (port, direction), action_id in zip(
                    acid_water_ports,
                    acid_actions,
                    strict=False,
                )
            ),
        ]
        for index, (port, direction, action_id) in enumerate(
            water_consumers,
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    f"water-consumer-{index:02d}",
                    "water",
                    water_port,
                    port,
                    source_dependency=offshore_action,
                    target_dependency=action_id,
                    block_id="water-trunk",
                    source_clearance=self.infrastructure.port_clearance(
                        water_port,
                        water_direction,
                    ),
                    target_clearance=self.infrastructure.port_clearance(
                        port, direction
                    ),
                )
            )
        acid_hub, acid_direction = acid_output_ports[0]
        for index, (port, direction, action_id) in enumerate(
            process_acid_ports,
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    f"acid-consumer-{index:02d}",
                    "sulfuric-acid",
                    acid_hub,
                    port,
                    source_dependency=acid_actions[0],
                    target_dependency=action_id,
                    block_id="sulfuric-acid-trunk",
                    source_clearance=self.infrastructure.port_clearance(
                        acid_hub,
                        acid_direction,
                    ),
                    target_clearance=self.infrastructure.port_clearance(
                        port, direction
                    ),
                )
            )

        def append_pipe_actions(
            compiled_actions: Iterable[PlanAction],
        ) -> None:
            for action in compiled_actions:
                actions.append(action)
                position = Position.from_dict(action.payload["position"])
                occupied.add(_position_tile(position))
                entity_name = str(action.payload["entity"])
                required[entity_name] += 1
                previews.append(
                    {
                        "name": entity_name,
                        "position": position.to_dict(),
                        "direction": int(action.payload["direction"]),
                        "role": f"fluid:{action.payload['fluid']}",
                        "block_id": str(action.payload.get("block_id", "")),
                    }
                )

        fluid_leg_tiles = {
            _position_tile(position)
            for request in fluid_requests
            for position in (
                request.source,
                request.target,
                *request.source_clearance,
                *request.target_clearance,
            )
        }
        local_fluid_collisions = sorted(fluid_leg_tiles & belt_tiles)
        if local_fluid_collisions:
            raise MissionStrategyRequired(
                "local ingredient belts overlap fluidbox clearance at "
                + ", ".join(f"{x},{y}" for x, y in local_fluid_collisions)
            )
        fluid_escape_tiles = set(fluid_leg_tiles)
        for request in fluid_requests:
            for position in (
                request.source_clearance[-1]
                if request.source_clearance
                else request.source,
                request.target_clearance[-1]
                if request.target_clearance
                else request.target,
            ):
                tile_x, tile_y = _position_tile(position)
                fluid_escape_tiles.update(
                    {
                        (tile_x + 1, tile_y),
                        (tile_x - 1, tile_y),
                        (tile_x, tile_y + 1),
                        (tile_x, tile_y - 1),
                    }
                )

        used_inputs = self.infrastructure.route_registered_items(
            sizing["item_inputs"],
            allocations,
            item_trunks,
            blocked_world | water_tiles | fluid_escape_tiles,
            occupied,
            belt_tiles,
            add_build,
            inserter_name,
        )

        water_escape = {
            (
                _position_tile(water_port)[0] + offset_x,
                _position_tile(water_port)[1] + offset_y,
            )
            for offset_x, offset_y in (
                (0, 0),
                (1, 0),
                (-1, 0),
                (0, 1),
                (0, -1),
            )
        }
        pipe_candidates = []
        errors: list[str] = []
        fluids = tuple(sorted({request.fluid for request in fluid_requests}))
        for priority in ((), *permutations(fluids)):
            try:
                pipe_actions, route_ids = compile_fluid_pipe_routes(
                    fluid_requests,
                    blocked_tiles=(
                        blocked_world
                        | occupied
                        | belt_tiles
                        | (water_tiles - water_escape)
                        | _mission_zone_boundary_tiles(zone)
                    ),
                    underground_crossing_tiles=(
                        belt_tiles if "pipe-to-ground" in capabilities.entities else ()
                    ),
                    owner_player=self.mission.spec.owner_player,
                    idempotency_prefix=(f"{self.mission.spec.id}:{self.stage.id}"),
                    fluid_priority=priority,
                    compact_straight_runs=(
                        "pipe-to-ground" in capabilities.entities
                    ),
                )
                pipe_candidates.append(
                    (len(pipe_actions), priority, pipe_actions, route_ids)
                )
            except ValueError as exc:
                errors.append(f"{','.join(priority)}: {exc}")
        if not pipe_candidates:
            raise MissionStrategyRequired(
                "all sulfuric-electronics pipe orders failed: "
                + " | ".join(errors[:8])
                + (
                    f" | {len(errors) - 8} additional orders failed"
                    if len(errors) > 8
                    else ""
                )
            )
        _, _, pipe_actions, route_action_ids = min(
            pipe_candidates,
            key=lambda value: (value[0], value[1]),
        )
        append_pipe_actions(pipe_actions)
        fluid_output_contracts = _append_managed_fluid_outputs(
            actions,
            {"sulfuric-acid": sizing["acid_output_rate"]},
            self.mission,
            self.stage,
        )

        power_targets = [
            *((position, 2.0) for position in refinery_positions),
            *((position, 1.0) for position in sulfur_positions),
            *((position, 1.0) for position in acid_positions),
            *(
                (position, 1.0)
                for positions in process_positions.values()
                for position in positions
            ),
            *((position, 1.0) for position in pumpjack_positions),
            (offshore_position, 0.5),
            *(
                (
                    Position.from_dict(action.payload["position"]),
                    0.0,
                )
                for action in actions
                if action.type == "build"
                and str(action.payload.get("entity", "")).endswith("inserter")
            ),
        ]
        power_anchor = min(
            (
                Position.from_dict(value.get("position"))
                for value in context.get("power_poles", [])
                if _position_in_zone(
                    Position.from_dict(value.get("position")),
                    zone,
                )
            ),
            key=lambda value: (
                min(_distance_squared(value, target) for target, _ in power_targets),
                value.y,
                value.x,
            ),
        )
        self.infrastructure.add_power_network(
            power_targets,
            power_anchor,
            pole_name,
            blocked_world | water_tiles,
            occupied,
            belt_tiles,
            add_build,
        )

        outside = [
            action
            for action in actions
            if action.payload.get("position")
            and not _position_in_zone(
                Position.from_dict(action.payload["position"]),
                zone,
            )
        ]
        if outside:
            position = Position.from_dict(outside[0].payload["position"])
            raise MissionStrategyRequired(
                "sulfuric-electronics geometry leaves the approved zone at "
                f"{position.x:g},{position.y:g} ({outside[0].id})"
            )

        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        targets = tuple(
            VerificationTarget(item, rate, rate * 0.9, "final")
            for item, rate in sorted(sizing["outputs"].items())
        )
        verification = VerificationSpec(
            targets[0].item,
            targets[0].target_rate_per_minute,
            targets[0].minimum_rate_per_minute,
            targets=targets,
            domain="sulfuric-electronics-outputs",
            contracts={
                "endpoints": output_contracts,
                "fluid_endpoints": fluid_output_contracts,
                "fluid_routes": [
                    {
                        "id": request.id,
                        "fluid": request.fluid,
                        "action_ids": list(route_action_ids.get(request.id, ())),
                    }
                    for request in sorted(
                        fluid_requests,
                        key=lambda value: value.id,
                    )
                ],
            },
        )
        quote = {
            "materials": dict(required),
            "power_kw": sizing["estimated_power_kw"],
            "area_tiles": _area_for_previews(previews),
        }
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Basic oil, sulfur, and sulfuric-acid cells feeding measured "
                "electronics outputs from leased solid-item contracts."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Crude oil and water feed dedicated verified fluid networks.",
                "Sulfuric acid reaches every approved electronics machine.",
                "Processing-unit and battery buffers remain registered.",
                "Measured outputs reach at least 90 percent of their quotes.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            expected_metrics={
                **sizing["outputs"],
                "sulfuric-acid": sizing["acid_output_rate"],
                "estimated_power_kw": sizing["estimated_power_kw"],
            },
            planner_version=self.id,
            input_endpoints=tuple(used_inputs),
            input_allocations=allocations,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=6,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan
