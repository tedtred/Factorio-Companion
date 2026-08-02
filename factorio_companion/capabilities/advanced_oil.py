from __future__ import annotations

import math
from collections import Counter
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
    fanout_clearance as _fanout_clearance,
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
        engine_recipe = self.catalog.recipes.get("electric-engine-unit")
        assembler = None
        if engine_recipe is not None:
            try:
                assembler = self.catalog.machine_for_category(
                    engine_recipe.category,
                    "nauvis",
                )
            except ValueError as exc:
                reasons.append(str(exc))
        for entity in (
            "pumpjack",
            "oil-refinery",
            "chemical-plant",
            "offshore-pump",
            "pipe",
            "pipe-to-ground",
            "transport-belt",
            "underground-belt",
            assembler.name if assembler is not None else "",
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
        context = self.snapshot.site_context or {}
        zone = approved_surface_zone(self.mission, "nauvis")
        power_poles = [
            value
            for value in context.get("power_poles", [])
            if _position_in_zone(Position.from_dict(value.get("position")), zone)
        ]
        if not power_poles:
            reasons.append("advanced oil has no in-zone power anchor")
        offshore_placements = [
            value
            for value in context.get("offshore_pump_placements", [])
            if _position_in_zone(Position.from_dict(value.get("position")), zone)
        ]
        if not offshore_placements:
            reasons.append("bounded mission zone has no offshore-pump placement")
        crude_samples = [
            value
            for value in context.get("resource_samples_by_name", {}).get(
                "crude-oil",
                [],
            )
            if _position_in_zone(Position.from_dict(value.get("position")), zone)
        ]
        if len(crude_samples) < 2:
            reasons.append(
                "advanced oil requires two surveyed in-zone crude-oil wells"
            )
        engine_rate = self._requested_outputs().get(
            "electric-engine-unit",
            12.0,
        )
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
                    engine_rate * ingredient.amount / engine_product.amount
                )
                for ingredient in engine_recipe.ingredients
                if ingredient.type == "item"
            }
            if engine_recipe is not None and engine_product is not None
            else {}
        )
        try:
            ProceduralPlanner.allocate_inputs(
                self.infrastructure.endpoints(), requirements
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
        recipes = {name: self.catalog.recipes[name] for name in self._recipe_names}
        refinery_machine = self.infrastructure.machine("oil-refinery")
        chemical_machine = self.infrastructure.machine("chemical-plant")
        engine_recipe = recipes["electric-engine-unit"]
        engine_machine = self.catalog.machine_for_category(
            engine_recipe.category,
            "nauvis",
        )
        engine_product = next(
            product
            for product in engine_recipe.products
            if product.name == "electric-engine-unit"
            and product.type == "item"
            and product.probability == 1
        )
        requested_outputs = self._requested_outputs()
        balanced_engine_rate = requested_outputs["electric-engine-unit"]
        engine_capacity = (
            engine_product.amount
            * engine_machine.crafting_speed
            * 60
            / engine_recipe.energy
        )
        engine_count = max(
            1,
            math.ceil(balanced_engine_rate / engine_capacity),
        )
        item_requirements = {
            ingredient.name: (
                balanced_engine_rate * ingredient.amount / engine_product.amount
            )
            for ingredient in engine_recipe.ingredients
            if ingredient.type == "item"
        }
        allocations = ProceduralPlanner.allocate_inputs(
            self.infrastructure.endpoints(),
            item_requirements,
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
                "advanced oil requires a currently placeable chest and pole"
            )

        blocked_world: set[tuple[int, int]] = set()
        wide_types = {
            "assembling-machine",
            "boiler",
            "electric-energy-interface",
            "furnace",
            "generator",
            "lab",
            "mining-drill",
            "oil-refinery",
            "rocket-silo",
        }
        for value in context.get("blockers", []):
            tile_x, tile_y = _position_tile(Position.from_dict(value.get("position")))
            radius = 2 if str(value.get("type", "")) in wide_types else 0
            blocked_world.update(
                (x, y)
                for x in range(tile_x - radius, tile_x + radius + 1)
                for y in range(tile_y - radius, tile_y + radius + 1)
            )
        blocked_world.update(
            _position_tile(Position.from_dict(value.get("position")))
            for value in context.get("power_poles", [])
        )
        endpoint_tiles = {
            _position_tile(endpoint.position)
            for endpoint in self.infrastructure.endpoints()
        }
        crude_points = [
            Position.from_dict(value.get("position"))
            for value in context.get("resource_samples_by_name", {}).get(
                "crude-oil",
                [],
            )
            if _position_in_zone(Position.from_dict(value.get("position")), zone)
        ]
        resource_tiles = {_position_tile(position) for position in crude_points}
        water_tiles = _site_water_tiles(context)
        leased = [
            endpoint
            for endpoint in self.infrastructure.endpoints()
            if any(
                allocation.endpoint_id == endpoint.id
                and allocation.allocated_rate_per_minute > 0
                for allocation in allocations
            )
        ]
        preferred_points = [
            *crude_points,
            *(endpoint.position for endpoint in leased),
            *(
                Position.from_dict(value.get("position"))
                for value in context.get("offshore_pump_placements", [])
                if _position_in_zone(
                    Position.from_dict(value.get("position")),
                    zone,
                )
            ),
        ]
        preferred = Position(
            sum(value.x for value in preferred_points) / len(preferred_points),
            sum(value.y for value in preferred_points) / len(preferred_points),
        )
        anchor = self.infrastructure.component_anchor(
            blocked_world | endpoint_tiles | resource_tiles | water_tiles,
            width=max(112, engine_count * 8 + 72),
            height=104,
            preferred=preferred,
        )
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        underground_types: dict[tuple[int, int], str] = {}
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
            belt_to_ground_type: str = "",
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
                        f"advanced-oil collision at {tile[0]},{tile[1]}"
                    )
                if (
                    entity == "underground-belt"
                    and underground_types.get(tile, belt_to_ground_type)
                    != belt_to_ground_type
                ):
                    raise MissionStrategyRequired(
                        "advanced-oil layout tried to reuse an underground "
                        f"belt with another endpoint type at {tile[0]},{tile[1]}"
                    )
                return existing[1]
            if tile in blocked_world or tile in occupied:
                raise MissionStrategyRequired(
                    f"existing structure blocks advanced oil at {tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            entity_spec = self.catalog.entities.get(entity)
            item = entity_spec.item if entity_spec is not None else entity
            payload: dict[str, Any] = {
                "entity": entity,
                "item": item,
                "position": normalized.to_dict(),
                "direction": int(direction),
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
                "role": role,
            }
            if recipe:
                payload["recipe"] = recipe
            if belt_to_ground_type:
                payload["belt_to_ground_type"] = belt_to_ground_type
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
                    **(
                        {"belt_to_ground_type": belt_to_ground_type}
                        if belt_to_ground_type
                        else {}
                    ),
                }
            )
            required[item] += 1
            entity_at[tile] = (entity, action_id)
            if entity in {"transport-belt", "underground-belt"}:
                belt_tiles.add(tile)
                if belt_to_ground_type:
                    underground_types[tile] = belt_to_ground_type
            else:
                occupied.add(tile)
            return action_id

        def reserve_footprint(position: Position, radius: int) -> None:
            tile_x, tile_y = _position_tile(position)
            occupied.update(
                (x, y)
                for x in range(tile_x - radius, tile_x + radius + 1)
                for y in range(tile_y - radius, tile_y + radius + 1)
            )

        refinery_position = anchor.offset(8, -18)
        crude_center = Position(
            sum(value.x for value in crude_points) / len(crude_points),
            sum(value.y for value in crude_points) / len(crude_points),
        )
        refinery_direction = self.infrastructure.refinery_direction(
            refinery_machine,
            recipes["advanced-oil-processing"],
            Position(
                crude_center.x - refinery_position.x,
                crude_center.y - refinery_position.y,
            ),
        )
        refinery_action = add_build(
            "oil-refinery",
            refinery_position,
            refinery_direction,
            "advanced-oil-processing",
            "advanced-refinery",
            recipe="advanced-oil-processing",
        )
        reserve_footprint(refinery_position, 2)

        refinery_ports: dict[str, tuple[Position, int]] = {}
        for fluid, production_type, preference in (
            ("crude-oil", "input", "west"),
            ("water", "input", "west"),
            ("heavy-oil", "output", "east"),
            ("light-oil", "output", "east"),
            ("petroleum-gas", "output", "east"),
        ):
            refinery_ports[fluid] = self.infrastructure.recipe_fluid_connection(
                refinery_machine,
                recipes["advanced-oil-processing"],
                fluid,
                refinery_position,
                production_type=production_type,
                prefer=preference,
                direction=refinery_direction,
            )

        process_specs = (
            (
                "lubricant",
                recipes["lubricant"],
                anchor.offset(32, -30),
                "heavy-oil",
            ),
            (
                "solid-fuel-light",
                recipes["solid-fuel-from-light-oil"],
                anchor.offset(32, -8),
                "light-oil",
            ),
            (
                "solid-fuel-gas",
                recipes["solid-fuel-from-petroleum-gas"],
                anchor.offset(32, 14),
                "petroleum-gas",
            ),
        )
        process_actions: dict[str, str] = {}
        process_ports: dict[tuple[str, str], tuple[Position, int]] = {}
        solid_output_actions: list[tuple[str, Position, str]] = []
        for block_id, recipe, position, input_fluid in process_specs:
            machine_action = add_build(
                "chemical-plant",
                position,
                Direction.NORTH,
                f"recipe:{recipe.name}",
                block_id,
                recipe=recipe.name,
            )
            reserve_footprint(position, 1)
            process_actions[block_id] = machine_action
            process_ports[(block_id, input_fluid)] = (
                self.infrastructure.recipe_fluid_connection(
                    chemical_machine,
                    recipe,
                    input_fluid,
                    position,
                    production_type="input",
                    prefer="west",
                )
            )
            for product in recipe.products:
                if product.type != "fluid":
                    continue
                process_ports[(block_id, product.name)] = (
                    self.infrastructure.recipe_fluid_connection(
                        chemical_machine,
                        recipe,
                        product.name,
                        position,
                        production_type="output",
                        prefer="east",
                    )
                )
            if any(
                product.name == "solid-fuel" and product.type == "item"
                for product in recipe.products
            ):
                output_inserter = add_build(
                    inserter_name,
                    position.offset(0, 2),
                    Direction.NORTH,
                    "output:solid-fuel",
                    block_id,
                    depends_on=(machine_action,),
                )
                chest_position = position.offset(0, 3)
                chest_action = add_build(
                    chest_name,
                    chest_position,
                    Direction.NORTH,
                    "buffer:solid-fuel",
                    block_id,
                    depends_on=(output_inserter,),
                )
                solid_output_actions.append((block_id, chest_position, chest_action))

        engine_positions: list[tuple[Position, str]] = []
        for index in range(engine_count):
            position = anchor.offset(58 + index * 8, 28)
            block_id = f"electric-engine-{index + 1:02d}"
            machine_action = add_build(
                engine_machine.name,
                position,
                Direction.EAST,
                "recipe:electric-engine-unit",
                block_id,
                recipe="electric-engine-unit",
            )
            reserve_footprint(position, 1)
            engine_positions.append((position, machine_action))
            output_inserter = add_build(
                inserter_name,
                position.offset(0, 2),
                Direction.NORTH,
                "output:electric-engine-unit",
                block_id,
                depends_on=(machine_action,),
            )
            chest_position = position.offset(0, 3)
            chest_action = add_build(
                chest_name,
                chest_position,
                Direction.NORTH,
                "buffer:electric-engine-unit",
                block_id,
                depends_on=(output_inserter,),
            )
            endpoint_id = (
                f"fc-mission-input-{self.mission.spec.id}-{self.stage.id}-"
                f"electric-engine-unit-{index + 1:02d}"
            )
            register_id = f"register-electric-engine-unit-{index + 1:02d}"
            declared_rate = balanced_engine_rate / engine_count
            actions.append(
                PlanAction(
                    register_id,
                    "register_input",
                    "Register electric-engine-unit production output.",
                    {
                        "endpoint_id": endpoint_id,
                        "entity": chest_name,
                        "item": "electric-engine-unit",
                        "rate_per_minute": declared_rate,
                        "position": chest_position.to_dict(),
                        "owner_player": self.mission.spec.owner_player,
                        "block_id": block_id,
                    },
                    depends_on=(chest_action,),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{register_id}"
                    ),
                )
            )
            output_contracts.append(
                {
                    "endpoint_id": endpoint_id,
                    "item": "electric-engine-unit",
                    "rate_per_minute": declared_rate,
                    "position": chest_position.to_dict(),
                }
            )

        engine_fluid_ports: list[
            tuple[Position, int, tuple[Position, ...]]
        ] = []
        for position, _ in engine_positions:
            port, port_direction = self.infrastructure.recipe_fluid_connection(
                engine_machine,
                engine_recipe,
                "lubricant",
                position,
                production_type="input",
                prefer="east",
                direction=Direction.EAST,
            )
            engine_fluid_ports.append(
                (
                    port,
                    port_direction,
                    _fanout_clearance(port, port_direction, -3),
                )
            )

        for index, (block_id, position, chest_action) in enumerate(
            solid_output_actions,
            start=1,
        ):
            endpoint_id = (
                f"fc-mission-input-{self.mission.spec.id}-{self.stage.id}-"
                f"solid-fuel-{index:02d}"
            )
            register_id = f"register-solid-fuel-{index:02d}"
            declared_rate = requested_outputs["solid-fuel"] / len(solid_output_actions)
            actions.append(
                PlanAction(
                    register_id,
                    "register_input",
                    "Register solid-fuel production output.",
                    {
                        "endpoint_id": endpoint_id,
                        "entity": chest_name,
                        "item": "solid-fuel",
                        "rate_per_minute": declared_rate,
                        "position": position.to_dict(),
                        "owner_player": self.mission.spec.owner_player,
                        "block_id": block_id,
                    },
                    depends_on=(chest_action,),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{register_id}"
                    ),
                )
            )
            output_contracts.append(
                {
                    "endpoint_id": endpoint_id,
                    "item": "solid-fuel",
                    "rate_per_minute": declared_rate,
                    "position": position.to_dict(),
                }
            )

        ordered_items = sorted(
            item_requirements,
            key=lambda item: (-item_requirements[item], item),
        )
        solid_targets: dict[str, list[Position]] = {}
        first_x = min(math.floor(position.x) for position, _ in engine_positions)
        last_x = max(math.floor(position.x) for position, _ in engine_positions)
        for item_index, item in enumerate(ordered_items):
            belt_y = math.floor(engine_positions[0][0].y) - (3 + item_index)
            local_actions: dict[int, str] = {}
            solid_targets[item] = []
            crossing_x = {
                tile_x
                for port, _, clearance in engine_fluid_ports
                for fluid_position in (port, *clearance)
                for tile_x, tile_y in (_position_tile(fluid_position),)
                if tile_y == belt_y
                and first_x - 11 <= tile_x <= last_x + 2
            }
            tunnel_type_by_x = {
                **{tile_x - 1: "input" for tile_x in crossing_x},
                **{tile_x + 1: "output" for tile_x in crossing_x},
            }
            for x in range(first_x - 12, last_x + 4):
                if x in crossing_x:
                    continue
                belt_position = Position(x + 0.5, belt_y + 0.5)
                belt_to_ground_type = tunnel_type_by_x.get(x, "")
                local_actions[x] = add_build(
                    (
                        "underground-belt"
                        if belt_to_ground_type
                        else "transport-belt"
                    ),
                    belt_position,
                    Direction.EAST,
                    f"input:{item}",
                    f"electric-engine-input-{item}",
                    belt_to_ground_type=belt_to_ground_type,
                )
                if not belt_to_ground_type:
                    solid_targets[item].append(belt_position)
            for position, machine_action in engine_positions:
                offset = -1 if item_index == 0 else 1
                x = math.floor(position.x) + offset
                add_build(
                    (inserter_name if item_index == 0 else "long-handed-inserter"),
                    Position(x + 0.5, math.floor(position.y) - 1.5),
                    Direction.NORTH,
                    f"feed:{item}",
                    f"electric-engine-input-{item}",
                    depends_on=(machine_action, local_actions[x]),
                )

        pumpjack_positions = self.infrastructure.select_crude_wells(
            crude_points,
            2,
            blocked_world | occupied | belt_tiles,
            reference=refinery_position,
        )
        pumpjack_spec = self.catalog.entities["pumpjack"]
        pumpjack_actions: list[str] = []
        pumpjack_ports: list[tuple[Position, int]] = []
        for index, position in enumerate(pumpjack_positions, start=1):
            action_id = add_build(
                "pumpjack",
                position,
                Direction.NORTH,
                "extract:crude-oil",
                f"advanced-crude-{index:02d}",
            )
            reserve_footprint(position, 1)
            pumpjack_actions.append(action_id)
            pumpjack_ports.append(
                self.infrastructure.entity_fluid_connection(
                    pumpjack_spec,
                    position,
                    Direction.NORTH,
                    "output",
                    "nearest",
                )
            )

        offshore_spec = self.catalog.entities["offshore-pump"]
        water_target = refinery_ports["water"][0]

        def offshore_score(value: dict[str, Any]) -> tuple[Any, ...]:
            position = Position.from_dict(value.get("position"))
            direction = int(value.get("direction", Direction.NORTH))
            port, _ = self.infrastructure.entity_fluid_connection(
                offshore_spec,
                position,
                direction,
                "output",
                "nearest",
            )
            return (
                _distance_squared(port, water_target),
                position.y,
                position.x,
                direction,
            )

        offshore_placement = min(
            (
                value
                for value in context.get("offshore_pump_placements", [])
                if _position_in_zone(
                    Position.from_dict(value.get("position")),
                    zone,
                )
            ),
            key=offshore_score,
        )
        offshore_position = Position.from_dict(offshore_placement.get("position"))
        offshore_direction = int(offshore_placement.get("direction", Direction.NORTH))
        offshore_action = add_build(
            "offshore-pump",
            offshore_position,
            offshore_direction,
            "extract:water",
            "advanced-water",
        )
        water_source = self.infrastructure.entity_fluid_connection(
            offshore_spec,
            offshore_position,
            offshore_direction,
            "output",
            "nearest",
        )

        fluid_requests: list[FluidRouteRequest] = []
        crude_target, crude_target_direction = refinery_ports["crude-oil"]
        for index, ((port, port_direction), action_id) in enumerate(
            zip(pumpjack_ports, pumpjack_actions, strict=False),
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"advanced-crude-{index:02d}",
                    fluid="crude-oil",
                    source=port,
                    target=crude_target,
                    source_dependency=action_id,
                    target_dependency=refinery_action,
                    block_id=f"advanced-crude-{index:02d}",
                    source_clearance=self.infrastructure.port_clearance(
                        port,
                        port_direction,
                    ),
                    target_clearance=self.infrastructure.port_clearance(
                        crude_target,
                        crude_target_direction,
                    ),
                )
            )
        fluid_requests.append(
            FluidRouteRequest(
                id="advanced-water-refinery",
                fluid="water",
                source=water_source[0],
                target=water_target,
                source_dependency=offshore_action,
                target_dependency=refinery_action,
                block_id="advanced-water",
                source_clearance=self.infrastructure.port_clearance(
                    water_source[0],
                    water_source[1],
                ),
                target_clearance=self.infrastructure.port_clearance(
                    water_target,
                    refinery_ports["water"][1],
                ),
            )
        )
        for fluid, block_id in (
            ("heavy-oil", "lubricant"),
            ("light-oil", "solid-fuel-light"),
            ("petroleum-gas", "solid-fuel-gas"),
        ):
            source, source_direction = refinery_ports[fluid]
            target, target_direction = process_ports[(block_id, fluid)]
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"advanced-{fluid}",
                    fluid=fluid,
                    source=source,
                    target=target,
                    source_dependency=refinery_action,
                    target_dependency=process_actions[block_id],
                    block_id=f"advanced-{fluid}",
                    source_clearance=self.infrastructure.port_clearance(
                        source,
                        source_direction,
                    ),
                    target_clearance=_fanout_clearance(
                        target,
                        target_direction,
                        3,
                    ),
                )
            )
        lubricant_source, lubricant_direction = process_ports[
            ("lubricant", "lubricant")
        ]
        for index, (
            (_, machine_action),
            (target, _target_direction, target_clearance),
        ) in enumerate(
            zip(engine_positions, engine_fluid_ports, strict=True),
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"lubricant-engine-{index:02d}",
                    fluid="lubricant",
                    source=lubricant_source,
                    target=target,
                    source_dependency=process_actions["lubricant"],
                    target_dependency=machine_action,
                    block_id="lubricant-engine-trunk",
                    source_clearance=self.infrastructure.port_clearance(
                        lubricant_source,
                        lubricant_direction,
                    ),
                    target_clearance=target_clearance,
                )
            )

        fluid_reserved = {
            _position_tile(position)
            for request in fluid_requests
            for position in (
                request.source,
                request.target,
                *request.source_clearance,
                *request.target_clearance,
            )
        }
        used_inputs = self.infrastructure.route_registered_items(
            item_requirements,
            allocations,
            solid_targets,
            blocked_world | endpoint_tiles | water_tiles | fluid_reserved,
            occupied,
            belt_tiles,
            add_build,
            inserter_name,
        )

        water_escape = {
            (
                _position_tile(water_source[0])[0] + offset_x,
                _position_tile(water_source[0])[1] + offset_y,
            )
            for offset_x, offset_y in (
                (0, 0),
                (1, 0),
                (-1, 0),
                (0, 1),
                (0, -1),
            )
        }
        priorities = (
            (
                "crude-oil",
                "water",
                "heavy-oil",
                "light-oil",
                "petroleum-gas",
                "lubricant",
            ),
            (
                "heavy-oil",
                "light-oil",
                "petroleum-gas",
                "lubricant",
                "crude-oil",
                "water",
            ),
            (
                "lubricant",
                "petroleum-gas",
                "light-oil",
                "heavy-oil",
                "water",
                "crude-oil",
            ),
        )
        pipe_candidates: list[
            tuple[int, tuple[str, ...], list[PlanAction], dict[str, tuple[str, ...]]]
        ] = []
        pipe_errors: list[str] = []
        zone_boundary = _mission_zone_boundary_tiles(zone)
        for priority in priorities:
            try:
                pipe_actions, route_action_ids = compile_fluid_pipe_routes(
                    fluid_requests,
                    blocked_tiles=(
                        blocked_world
                        | occupied
                        | belt_tiles
                        | (water_tiles - water_escape)
                        | zone_boundary
                    ),
                    underground_crossing_tiles=belt_tiles,
                    owner_player=self.mission.spec.owner_player,
                    idempotency_prefix=(f"{self.mission.spec.id}:{self.stage.id}"),
                    action_id_prefix="advanced-pipe",
                    fluid_priority=priority,
                    compact_straight_runs=True,
                )
                pipe_candidates.append(
                    (
                        len(pipe_actions),
                        priority,
                        pipe_actions,
                        route_action_ids,
                    )
                )
            except ValueError as exc:
                pipe_errors.append(f"{','.join(priority)}: {exc}")
        if not pipe_candidates:
            raise MissionStrategyRequired(
                "advanced-oil fluid routing failed: " + " | ".join(pipe_errors)
            )
        _, _, pipe_actions, route_action_ids = min(
            pipe_candidates,
            key=lambda value: (value[0], value[1]),
        )
        for action in pipe_actions:
            actions.append(action)
            position = Position.from_dict(action.payload["position"])
            entity_name = str(action.payload["entity"])
            occupied.add(_position_tile(position))
            entity_spec = self.catalog.entities.get(entity_name)
            required[entity_spec.item if entity_spec is not None else entity_name] += 1
            previews.append(
                {
                    "name": entity_name,
                    "position": position.to_dict(),
                    "direction": int(action.payload["direction"]),
                    "role": f"fluid:{action.payload['fluid']}",
                    "block_id": str(action.payload.get("block_id", "")),
                }
            )
        fluid_output_contracts = _append_managed_fluid_outputs(
            actions,
            {
                **{
                    product.name: (
                        product.amount
                        * refinery_machine.crafting_speed
                        * 60
                        / recipes["advanced-oil-processing"].energy
                    )
                    for product in recipes["advanced-oil-processing"].products
                    if product.type == "fluid"
                    and product.name
                    in {
                        "heavy-oil",
                        "light-oil",
                        "petroleum-gas",
                    }
                },
                "lubricant": (
                    balanced_engine_rate
                    * next(
                        ingredient.amount
                        for ingredient in engine_recipe.ingredients
                        if ingredient.name == "lubricant"
                    )
                    / engine_product.amount
                ),
            },
            self.mission,
            self.stage,
        )

        power_targets = [
            (refinery_position, 2.0),
            *((position, 1.0) for _, _, position, _ in process_specs),
            *((position, 1.0) for position, _ in engine_positions),
            *((position, 1.0) for position in pumpjack_positions),
            (offshore_position, 0.5),
            *(
                (Position.from_dict(action.payload["position"]), 0.0)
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
                "advanced-oil geometry leaves the approved zone at "
                f"{position.x:g},{position.y:g} ({outside[0].id})"
            )

        outputs = requested_outputs
        targets = tuple(
            VerificationTarget(item, rate, rate * 0.9, "final")
            for item, rate in outputs.items()
        )
        verification = VerificationSpec(
            targets[0].item,
            targets[0].target_rate_per_minute,
            targets[0].minimum_rate_per_minute,
            targets=targets,
            domain="advanced-oil-components-outputs",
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
        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        power_kw = (
            refinery_machine.energy_usage_kw
            + len(process_specs) * chemical_machine.energy_usage_kw
            + engine_count * engine_machine.energy_usage_kw
            + 2 * 90
            + 30
        )
        quote = {
            "materials": dict(required),
            "power_kw": power_kw,
            "area_tiles": _area_for_previews(previews),
        }
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface="nauvis",
        )
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Balanced advanced-oil processing with dedicated heavy, light, "
                "petroleum, lubricant, crude, and water networks."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every executable recipe is currently unlocked.",
                "Refinery outputs are consumed by dedicated approved processes.",
                "Electric engines and solid fuel reach their measured minimums.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            expected_metrics={
                **outputs,
                "crude-oil": 1200.0,
                "water": 600.0,
                "estimated_power_kw": power_kw,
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
