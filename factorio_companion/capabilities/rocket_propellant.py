from __future__ import annotations

import math
from collections import Counter
from typing import Any

from factorio_companion.capabilities.production_infrastructure import (
    ProductionInfrastructure,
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
from factorio_companion.planning.packages import (
    make_work_packages as _make_work_packages,
)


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
        rocket_recipe = self.catalog.recipes.get("rocket-fuel")
        assembler = None
        if rocket_recipe is not None:
            try:
                assembler = self.catalog.machine_for_category(
                    rocket_recipe.category,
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
            assembler.name if assembler is not None else "",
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
        context = self.snapshot.site_context or {}
        zone = approved_surface_zone(self.mission, "nauvis")
        if not any(
            _position_in_zone(Position.from_dict(value.get("position")), zone)
            for value in context.get("power_poles", [])
        ):
            reasons.append("rocket propellant has no in-zone power anchor")
        if not any(
            _position_in_zone(Position.from_dict(value.get("position")), zone)
            for value in context.get("offshore_pump_placements", [])
        ):
            reasons.append("bounded mission zone has no offshore-pump placement")
        crude_samples = [
            value
            for value in context.get("resource_samples_by_name", {}).get(
                "crude-oil",
                [],
            )
            if _position_in_zone(Position.from_dict(value.get("position")), zone)
        ]
        if len(crude_samples) < 4:
            reasons.append("rocket propellant requires four surveyed crude-oil wells")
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
            area_tiles=_preview_area(plan),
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
        recipes = {
            name: self.catalog.recipes[name] for name in self._propellant_recipes
        }
        refinery_machine = self.infrastructure.machine("oil-refinery")
        chemical_machine = self.infrastructure.machine("chemical-plant")
        rocket_recipe = recipes["rocket-fuel"]
        rocket_machine = self.catalog.machine_for_category(
            rocket_recipe.category,
            "nauvis",
        )
        rocket_product = next(
            product
            for product in rocket_recipe.products
            if product.name == "rocket-fuel"
            and product.type == "item"
            and product.probability == 1
        )
        target_rate = float(
            (self.stage.verification.get("output_rates") or {"rocket-fuel": 10.0}).get(
                "rocket-fuel", 10.0
            )
        )
        rocket_capacity = (
            rocket_product.amount
            * rocket_machine.crafting_speed
            * 60
            / rocket_recipe.energy
        )
        rocket_count = max(1, math.ceil(target_rate / rocket_capacity))
        context = self.snapshot.site_context or {}
        zone = approved_surface_zone(self.mission, "nauvis")
        chest_name = select_chest_name(capabilities)
        pole_name = select_pole_name(capabilities)
        inserter_name = (
            "fast-inserter" if "fast-inserter" in capabilities.entities else "inserter"
        )
        if not chest_name or not pole_name:
            raise MissionStrategyRequired(
                "rocket propellant requires a currently placeable chest and pole"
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
        preferred_points = [
            *crude_points,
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
            width=max(176, rocket_count * 8 + 136),
            height=176,
            preferred=preferred,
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
                        f"rocket-propellant collision at {tile[0]},{tile[1]}"
                    )
                return existing[1]
            if tile in blocked_world or tile in occupied:
                raise MissionStrategyRequired(
                    f"existing structure blocks rocket propellant at "
                    f"{tile[0]},{tile[1]}"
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
            required[item] += 1
            entity_at[tile] = (entity, action_id)
            if entity == "transport-belt":
                belt_tiles.add(tile)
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

        refinery_positions = [
            anchor.offset(8, -34),
            anchor.offset(8, 22),
        ]
        refinery_actions: list[str] = []
        refinery_ports: dict[str, list[tuple[Position, int]]] = {
            name: []
            for name in (
                "crude-oil",
                "water",
                "heavy-oil",
                "light-oil",
                "petroleum-gas",
            )
        }
        for index, position in enumerate(refinery_positions, start=1):
            action_id = add_build(
                "oil-refinery",
                position,
                Direction.EAST,
                "advanced-oil-processing",
                f"propellant-refinery-{index:02d}",
                recipe="advanced-oil-processing",
            )
            reserve_footprint(position, 2)
            refinery_actions.append(action_id)
            for fluid, production_type, preference in (
                ("crude-oil", "input", "west"),
                ("water", "input", "west"),
                ("heavy-oil", "output", "east"),
                ("light-oil", "output", "east"),
                ("petroleum-gas", "output", "east"),
            ):
                refinery_ports[fluid].append(
                    self.infrastructure.recipe_fluid_connection(
                        refinery_machine,
                        recipes["advanced-oil-processing"],
                        fluid,
                        position,
                        production_type=production_type,
                        prefer=preference,
                        direction=Direction.EAST,
                    )
                )

        process_specs = tuple(
            (
                f"propellant-{label}-solid-{refinery_index + 1:02d}",
                recipes[recipe_name],
                Position(
                    anchor.x + 72,
                    (refinery_ports[fluid][refinery_index][0].y + lateral_offset - 1),
                ),
                fluid,
            )
            for refinery_index in range(len(refinery_positions))
            for label, recipe_name, fluid, lateral_offset in (
                (
                    "heavy",
                    "solid-fuel-from-heavy-oil",
                    "heavy-oil",
                    -4,
                ),
                (
                    "light",
                    "solid-fuel-from-light-oil",
                    "light-oil",
                    0,
                ),
                (
                    "gas",
                    "solid-fuel-from-petroleum-gas",
                    "petroleum-gas",
                    4,
                ),
            )
        )
        process_actions: dict[str, str] = {}
        process_ports: dict[str, tuple[Position, int]] = {}
        for block_id, recipe, position, fluid in process_specs:
            machine_action = add_build(
                "chemical-plant",
                position,
                Direction.WEST,
                f"recipe:{recipe.name}",
                block_id,
                recipe=recipe.name,
            )
            reserve_footprint(position, 1)
            process_actions[block_id] = machine_action
            process_ports[block_id] = self.infrastructure.recipe_fluid_connection(
                chemical_machine,
                recipe,
                fluid,
                position,
                production_type="input",
                prefer="west",
                direction=Direction.WEST,
            )

        rocket_positions: list[tuple[Position, str]] = []
        for index in range(rocket_count):
            position = anchor.offset(100 + index * 8, 72)
            block_id = f"rocket-fuel-{index + 1:02d}"
            machine_action = add_build(
                rocket_machine.name,
                position,
                Direction.WEST,
                "recipe:rocket-fuel",
                block_id,
                recipe="rocket-fuel",
            )
            reserve_footprint(position, 1)
            rocket_positions.append((position, machine_action))
            output_inserter = add_build(
                inserter_name,
                position.offset(0, 2),
                Direction.NORTH,
                "output:rocket-fuel",
                block_id,
                depends_on=(machine_action,),
            )
            chest_position = position.offset(0, 3)
            chest_action = add_build(
                chest_name,
                chest_position,
                Direction.NORTH,
                "buffer:rocket-fuel",
                block_id,
                depends_on=(output_inserter,),
            )
            endpoint_id = (
                f"fc-mission-input-{self.mission.spec.id}-{self.stage.id}-"
                f"rocket-fuel-{index + 1:02d}"
            )
            register_id = f"register-rocket-fuel-{index + 1:02d}"
            declared_rate = target_rate / rocket_count
            actions.append(
                PlanAction(
                    register_id,
                    "register_input",
                    "Register rocket-fuel production output.",
                    {
                        "endpoint_id": endpoint_id,
                        "entity": chest_name,
                        "item": "rocket-fuel",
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
                    "item": "rocket-fuel",
                    "rate_per_minute": declared_rate,
                    "position": chest_position.to_dict(),
                }
            )

        vertical_x = max(math.floor(spec[2].x) + 3 for spec in process_specs)
        first_y = min(math.floor(spec[2].y) for spec in process_specs)
        belt_y = math.floor(rocket_positions[0][0].y) - 3
        last_x = max(math.floor(position.x) for position, _ in rocket_positions)
        belt_actions: dict[tuple[int, int], str] = {}
        for y in range(first_y, belt_y + 1):
            direction = Direction.EAST if y == belt_y else Direction.SOUTH
            belt_actions[(vertical_x, y)] = add_build(
                "transport-belt",
                Position(vertical_x + 0.5, y + 0.5),
                direction,
                "solid-fuel-trunk",
                "propellant-solid-trunk",
            )
        for x in range(vertical_x + 1, last_x + 6):
            belt_actions[(x, belt_y)] = add_build(
                "transport-belt",
                Position(x + 0.5, belt_y + 0.5),
                Direction.EAST,
                "solid-fuel-trunk",
                "propellant-solid-trunk",
            )
        for block_id, _, position, _ in process_specs:
            start_x = math.floor(position.x) + 3
            y = math.floor(position.y)
            for x in range(start_x, vertical_x):
                belt_actions[(x, y)] = add_build(
                    "transport-belt",
                    Position(x + 0.5, y + 0.5),
                    Direction.EAST,
                    "solid-fuel-merge",
                    block_id,
                )
            add_build(
                inserter_name,
                Position(start_x - 0.5, y + 0.5),
                Direction.WEST,
                "output:solid-fuel",
                block_id,
                depends_on=(
                    process_actions[block_id],
                    belt_actions[(start_x, y)],
                ),
            )
        for position, machine_action in rocket_positions:
            x = math.floor(position.x)
            add_build(
                inserter_name,
                Position(x + 0.5, belt_y + 1.5),
                Direction.NORTH,
                "feed:solid-fuel",
                "propellant-solid-trunk",
                depends_on=(machine_action, belt_actions[(x, belt_y)]),
            )
        sink_belt_x = last_x + 5
        sink_inserter = add_build(
            inserter_name,
            Position(sink_belt_x + 1.5, belt_y + 0.5),
            Direction.WEST,
            "buffer-overflow:solid-fuel",
            "propellant-solid-overflow",
            depends_on=(belt_actions[(sink_belt_x, belt_y)],),
        )
        add_build(
            chest_name,
            Position(sink_belt_x + 2.5, belt_y + 0.5),
            Direction.NORTH,
            "buffer-overflow:solid-fuel",
            "propellant-solid-overflow",
            depends_on=(sink_inserter,),
        )

        pumpjack_positions = self.infrastructure.select_crude_wells(
            crude_points,
            4,
            blocked_world | occupied | belt_tiles,
            reference=refinery_positions[0],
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
                f"propellant-crude-{index:02d}",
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
        water_targets = [port for port, _ in refinery_ports["water"]]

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
                min(_distance_squared(port, target) for target in water_targets),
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
            "propellant-water",
        )
        water_source = self.infrastructure.entity_fluid_connection(
            offshore_spec,
            offshore_position,
            offshore_direction,
            "output",
            "nearest",
        )

        fluid_requests: list[FluidRouteRequest] = []
        for index, ((source, source_direction), action_id) in enumerate(
            zip(pumpjack_ports, pumpjack_actions, strict=False),
            start=1,
        ):
            refinery_index = (index - 1) % len(refinery_positions)
            target, target_direction = refinery_ports["crude-oil"][refinery_index]
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"propellant-crude-{index:02d}",
                    fluid="crude-oil",
                    source=source,
                    target=target,
                    source_dependency=action_id,
                    target_dependency=refinery_actions[refinery_index],
                    block_id=f"propellant-crude-{index:02d}",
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
        for index, ((target, target_direction), target_action) in enumerate(
            zip(refinery_ports["water"], refinery_actions, strict=False),
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"propellant-water-{index:02d}",
                    fluid="water",
                    source=water_source[0],
                    target=target,
                    source_dependency=offshore_action,
                    target_dependency=target_action,
                    block_id="propellant-water",
                    source_clearance=self.infrastructure.port_clearance(
                        water_source[0],
                        water_source[1],
                    ),
                    target_clearance=_fanout_clearance(
                        target,
                        target_direction,
                        -3,
                        5,
                    ),
                )
            )
        process_labels = {
            "heavy-oil": "heavy",
            "light-oil": "light",
            "petroleum-gas": "gas",
        }
        for fluid, label in process_labels.items():
            for index, ((source, source_direction), source_action) in enumerate(
                zip(refinery_ports[fluid], refinery_actions, strict=False),
                start=1,
            ):
                block_id = f"propellant-{label}-solid-{index:02d}"
                target, target_direction = process_ports[block_id]
                fluid_requests.append(
                    FluidRouteRequest(
                        id=f"propellant-{fluid}-{index:02d}",
                        fluid=fluid,
                        source=source,
                        target=target,
                        source_dependency=source_action,
                        target_dependency=process_actions[block_id],
                        block_id=f"propellant-{fluid}",
                        source_clearance=_fanout_clearance(
                            source,
                            source_direction,
                            {
                                "heavy-oil": -4,
                                "light-oil": 0,
                                "petroleum-gas": 4,
                            }[fluid],
                        ),
                        target_clearance=self.infrastructure.port_clearance(
                            target,
                            target_direction,
                        ),
                    )
                )
        light_block_id = "propellant-light-solid-01"
        first_light_source = refinery_ports["light-oil"][0][0]
        first_light_target = process_ports[light_block_id][0]
        light_branch = Position(
            math.floor((first_light_source.x + first_light_target.x) / 2) + 0.5,
            first_light_source.y,
        )
        for index, (position, machine_action) in enumerate(
            rocket_positions,
            start=1,
        ):
            target, target_direction = self.infrastructure.recipe_fluid_connection(
                rocket_machine,
                rocket_recipe,
                "light-oil",
                position,
                production_type="input",
                prefer="west",
                direction=Direction.WEST,
            )
            fluid_requests.append(
                FluidRouteRequest(
                    id=f"propellant-rocket-light-{index:02d}",
                    fluid="light-oil",
                    source=light_branch,
                    target=target,
                    source_dependency=refinery_actions[0],
                    target_dependency=machine_action,
                    block_id="propellant-light-oil",
                    source_clearance=(
                        light_branch.offset(0, 1),
                        light_branch.offset(0, 2),
                    ),
                    target_clearance=self.infrastructure.port_clearance(
                        target,
                        target_direction,
                    ),
                )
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
                "light-oil",
                "heavy-oil",
                "petroleum-gas",
                "water",
                "crude-oil",
            ),
        )
        base_pipe_blocked = (
            blocked_world
            | occupied
            | belt_tiles
            | (water_tiles - water_escape)
            | _mission_zone_boundary_tiles(zone)
        )
        pipe_actions: tuple[PlanAction, ...] = ()
        route_action_ids: dict[str, tuple[str, ...]] = {}
        pipe_errors: list[str] = []
        for priority in priorities:
            candidate_actions: list[PlanAction] = []
            candidate_route_ids: dict[str, tuple[str, ...]] = {}
            pipe_fluid_by_tile: dict[tuple[int, int], str] = {}
            pipe_action_by_tile: dict[tuple[int, int], PlanAction] = {}
            failure = ""
            for fluid in priority:
                network_requests = tuple(
                    request for request in fluid_requests if request.fluid == fluid
                )
                retry_blocked: set[tuple[int, int]] = set()
                network_actions: tuple[PlanAction, ...] = ()
                network_route_ids: dict[str, tuple[str, ...]] = {}
                for _ in range(6):
                    try:
                        network_actions, network_route_ids = compile_fluid_pipe_routes(
                            network_requests,
                            blocked_tiles=(
                                base_pipe_blocked
                                | set(pipe_fluid_by_tile)
                                | retry_blocked
                            ),
                            underground_crossing_tiles=(
                                belt_tiles
                                | {
                                    tile
                                    for tile, action in pipe_action_by_tile.items()
                                    if str(action.payload.get("entity", "")) == "pipe"
                                }
                            ),
                            owner_player=self.mission.spec.owner_player,
                            idempotency_prefix=(
                                f"{self.mission.spec.id}:{self.stage.id}"
                            ),
                            action_id_prefix=(
                                f"propellant-{fluid.replace('-', '_')}-pipe"
                            ),
                            fluid_priority=(fluid,),
                            compact_straight_runs=True,
                        )
                    except ValueError as exc:
                        failure = f"{fluid}: {exc}"
                        break
                    network_action_by_tile = {
                        _position_tile(
                            Position.from_dict(action.payload["position"])
                        ): action
                        for action in network_actions
                    }

                    def closed_underground_side(
                        action: PlanAction,
                        tile: tuple[int, int],
                        other_tile: tuple[int, int],
                    ) -> bool:
                        if str(action.payload.get("entity", "")) != ("pipe-to-ground"):
                            return False
                        offset_x, offset_y = {
                            Direction.NORTH: (0, -1),
                            Direction.EAST: (1, 0),
                            Direction.SOUTH: (0, 1),
                            Direction.WEST: (-1, 0),
                        }.get(
                            int(
                                action.payload.get(
                                    "direction",
                                    Direction.NORTH,
                                )
                            ),
                            (0, 0),
                        )
                        return (
                            tile[0] + offset_x,
                            tile[1] + offset_y,
                        ) != other_tile

                    conflict = next(
                        (
                            (tile, other_tile, other_fluid)
                            for tile, action in sorted(network_action_by_tile.items())
                            for other_tile, other_fluid in sorted(
                                pipe_fluid_by_tile.items()
                            )
                            if (
                                abs(tile[0] - other_tile[0])
                                + abs(tile[1] - other_tile[1])
                                <= 1
                                and not (
                                    abs(tile[0] - other_tile[0])
                                    + abs(tile[1] - other_tile[1])
                                    == 1
                                    and (
                                        closed_underground_side(
                                            action,
                                            tile,
                                            other_tile,
                                        )
                                        or closed_underground_side(
                                            pipe_action_by_tile[other_tile],
                                            other_tile,
                                            tile,
                                        )
                                    )
                                )
                            )
                        ),
                        None,
                    )
                    if conflict is None:
                        break
                    conflict_tile, _, _ = conflict
                    if conflict_tile in retry_blocked:
                        break
                    retry_blocked.add(conflict_tile)
                if failure:
                    break
                if conflict is not None:
                    tile, other_tile, other_fluid = conflict
                    failure = (
                        f"{fluid}: pipe tile {tile} touches "
                        f"{other_fluid} pipe tile {other_tile}"
                    )
                    break
                candidate_actions.extend(network_actions)
                candidate_route_ids.update(network_route_ids)
                network_tiles = set(network_action_by_tile)
                pipe_fluid_by_tile.update((tile, fluid) for tile in network_tiles)
                pipe_action_by_tile.update(network_action_by_tile)
            if failure:
                pipe_errors.append(f"{','.join(priority)}: {failure}")
                continue
            pipe_actions = tuple(candidate_actions)
            route_action_ids = candidate_route_ids
            break
        if not pipe_actions:
            raise MissionStrategyRequired(
                "rocket-propellant fluid routing failed: "
                + " | ".join(pipe_errors[:12])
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

        power_targets = [
            *((position, 2.0) for position in refinery_positions),
            *((position, 1.0) for _, _, position, _ in process_specs),
            *((position, 1.0) for position, _ in rocket_positions),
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
                "rocket-propellant geometry leaves the approved zone at "
                f"{position.x:g},{position.y:g} ({outside[0].id})"
            )

        target = VerificationTarget(
            "rocket-fuel",
            target_rate,
            target_rate * 0.9,
            "final",
        )
        verification = VerificationSpec(
            target.item,
            target.target_rate_per_minute,
            target.minimum_rate_per_minute,
            targets=(target,),
            domain="rocket-propellant-outputs",
            contracts={
                "endpoints": output_contracts,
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
            2 * refinery_machine.energy_usage_kw
            + len(process_specs) * chemical_machine.energy_usage_kw
            + rocket_count * rocket_machine.energy_usage_kw
            + 4 * 90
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
                "Balanced advanced-oil propellant production with every oil "
                "fraction consumed and solid fuel merged on one dedicated belt."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every executable recipe is currently unlocked.",
                "Heavy oil, light oil, and petroleum gas have bounded consumers.",
                "Measured rocket-fuel output reaches the approved minimum.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            expected_metrics={
                "rocket-fuel": target_rate,
                "crude-oil": 2400.0,
                "water": 1200.0,
                "estimated_power_kw": power_kw,
            },
            planner_version=self.id,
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
