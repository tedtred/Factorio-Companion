from __future__ import annotations

import math
from collections import Counter
from itertools import permutations
from typing import Any

from factorio_companion.capabilities.production_infrastructure import (
    ProductionInfrastructure,
)
from factorio_companion.capabilities.site_support import (
    append_managed_fluid_outputs as _append_managed_fluid_outputs,
)
from factorio_companion.capabilities.site_support import (
    area_for_previews as _area_for_previews,
)
from factorio_companion.capabilities.site_support import (
    distance_squared as _distance_squared,
)
from factorio_companion.capabilities.site_support import (
    position_tile as _position_tile,
)
from factorio_companion.capabilities.site_support import (
    preview_area as _preview_area,
)
from factorio_companion.capabilities.site_support import (
    select_chest_name,
    select_pole_name,
)
from factorio_companion.capabilities.site_support import (
    site_blocked_tiles as _site_blocked_tiles,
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
    InputAllocation,
    PlanAction,
    PlanRevision,
    VerificationSpec,
    VerificationTarget,
)
from factorio_companion.geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
)
from factorio_companion.geometry.routing import (
    BeltRouteStep,
    emit_belt_route_steps,
)
from factorio_companion.geometry.routing import (
    bounded_path as _bounded_path,
)
from factorio_companion.geometry.routing import (
    bounded_path_with_underground as _bounded_path_with_underground,
)
from factorio_companion.geometry.routing import (
    direction_between as _direction_between,
)
from factorio_companion.geometry.routing import (
    maximum_route_tiles as _maximum_route_tiles,
)
from factorio_companion.geometry.routing import (
    underground_tunnel_occupancy as _underground_tunnel_occupancy,
)
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.planning.packages import (
    make_work_packages as _make_work_packages,
)
from factorio_companion.planning.types import MissingInputError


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
        if domain != "fluids-chemistry":
            reasons.append(f"domain {domain or 'unspecified'} is not fluid chemistry")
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
        for entity in (
            "pumpjack",
            "oil-refinery",
            "chemical-plant",
            "offshore-pump",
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
        if not context.get("offshore_pump_placements"):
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
                f"bounded survey has {len(crude_samples)} crude-oil wells; "
                f"the conservative quote needs {sizing['pumpjack_count']}"
            )
        available_coal = sum(
            endpoint.available_rate
            for endpoint in self.infrastructure.endpoints("coal")
        )
        if available_coal + 1e-6 < sizing["item_inputs"].get("coal", 0):
            reasons.append(
                f"registered coal provides {available_coal:g}/min; "
                f"fluid chemistry requires "
                f"{sizing['item_inputs'].get('coal', 0):g}/min"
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
        sizing = self._sizing()
        allocations = ProceduralPlanner.allocate_inputs(
            self.infrastructure.endpoints(),
            sizing["item_inputs"],
        )
        context = self.snapshot.site_context or {}
        chest_name = select_chest_name(capabilities)
        pole_name = select_pole_name(capabilities)
        inserter_name = (
            "fast-inserter" if "fast-inserter" in capabilities.entities else "inserter"
        )
        if not chest_name or not pole_name:
            raise MissionStrategyRequired(
                "fluid chemistry requires a currently placeable chest and pole"
            )

        blocked_world = _site_blocked_tiles(context)
        water_blocked = _site_water_tiles(context)
        water_anchor_blocked = set(water_blocked)
        if "water_rows" not in context:
            water_step = max(1, int(context.get("water_sample_step", 4)))
            water_margin = max(1, math.ceil(water_step / 2))
            for value in context.get("water_samples", []):
                tile_x = math.floor(float(value.get("x", 0)))
                tile_y = math.floor(float(value.get("y", 0)))
                water_anchor_blocked.update(
                    (x, y)
                    for x in range(
                        tile_x - water_margin,
                        tile_x + water_margin + 1,
                    )
                    for y in range(
                        tile_y - water_margin,
                        tile_y + water_margin + 1,
                    )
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
        ]
        resource_tiles = {_position_tile(position) for position in crude_points}
        preferred_points = [
            *crude_points,
            *(endpoint.position for endpoint in self.infrastructure.endpoints("coal")),
            *(
                Position.from_dict(value.get("position"))
                for value in context.get("offshore_pump_placements", [])
            ),
        ]
        preferred_anchor = (
            Position(
                sum(value.x for value in preferred_points) / len(preferred_points),
                sum(value.y for value in preferred_points) / len(preferred_points),
            )
            if preferred_points
            else None
        )
        anchor = self.infrastructure.select_anchor(
            sizing,
            blocked_world | endpoint_tiles | water_anchor_blocked | resource_tiles,
            preferred_anchor,
        )
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        belt_tiles: set[tuple[int, int]] = set()
        entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        underground_types: dict[tuple[int, int], str] = {}
        underground_tunnels = {
            (tile[0], tile[1], axis)
            for value in context.get("blockers", [])
            if str(value.get("name", "")) == "underground-belt"
            for tile in (_position_tile(Position.from_dict(value.get("position"))),)
            for axis in (0, 1)
        }
        output_contracts: list[dict[str, Any]] = []

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            recipe: str = "",
            defer_recipe: bool = False,
            depends_on: tuple[str, ...] = (),
            belt_to_ground_type: str = "",
        ) -> str:
            tile = _position_tile(position)
            existing = entity_at.get(tile)
            if existing is not None:
                if existing[0] != entity:
                    raise MissionStrategyRequired(
                        f"fluid layout collision at {tile[0]},{tile[1]}: "
                        f"{existing[0]} from {existing[1]} conflicts with "
                        f"{entity} for {role}"
                    )
                if (
                    entity == "underground-belt"
                    and underground_types.get(tile, belt_to_ground_type)
                    != belt_to_ground_type
                ):
                    raise MissionStrategyRequired(
                        "fluid layout tried to reuse an underground belt "
                        f"with another endpoint type at {tile[0]},{tile[1]}"
                    )
                return existing[1]
            if tile in blocked_world or tile in occupied:
                raise MissionStrategyRequired(
                    f"existing structure blocks fluid layout at {tile[0]},{tile[1]}"
                )
            action_id = f"build-{len(actions):04d}-{entity}"
            payload: dict[str, Any] = {
                "entity": entity,
                "item": entity,
                "position": position.to_dict(),
                "direction": int(direction),
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
            }
            if recipe:
                payload["recipe"] = recipe
                if defer_recipe:
                    payload["defer_recipe"] = True
            if belt_to_ground_type:
                payload["belt_to_ground_type"] = belt_to_ground_type
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    f"Build {entity} for {role}.",
                    payload,
                    depends_on=depends_on,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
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
            required[entity] += 1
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

        refinery_machine = self.infrastructure.machine("oil-refinery")
        chemical_machine = self.infrastructure.machine("chemical-plant")
        refinery_recipe = self.catalog.recipes["basic-oil-processing"]
        refinery_positions: list[Position] = []
        refinery_actions: list[str] = []
        refinery_input_ports: list[Position] = []
        refinery_input_directions: list[int] = []
        refinery_output_ports: list[Position] = []
        refinery_output_directions: list[int] = []
        chemical_machine_count = sum(sizing["machine_counts"].values())
        crude_center = Position(
            sum(position.x for position in crude_points) / len(crude_points),
            sum(position.y for position in crude_points) / len(crude_points),
        )
        layout_center = anchor.offset(24, 20)
        source_vector = Position(
            crude_center.x - layout_center.x,
            crude_center.y - layout_center.y,
        )
        refinery_direction = self.infrastructure.refinery_direction(
            refinery_machine,
            refinery_recipe,
            source_vector,
        )
        horizontal_flow = abs(source_vector.x) >= abs(source_vector.y)
        if horizontal_flow:
            source_is_west = source_vector.x <= 0
            refinery_origin = Position(
                anchor.x if source_is_west else anchor.x + 24,
                anchor.y,
            )
            refinery_step = (0, 10)
            chemical_origin = Position(
                refinery_origin.x + (12 if source_is_west else -12),
                anchor.y + 4,
            )
            chemical_step = (0, 8)
            input_preference = "west" if source_is_west else "east"
            output_preference = "east" if source_is_west else "west"
        else:
            source_is_north = source_vector.y <= 0
            refinery_origin = Position(
                anchor.x,
                (
                    anchor.y
                    if source_is_north
                    else anchor.y + chemical_machine_count * 8 + 10
                ),
            )
            refinery_step = (10, 0)
            chemical_origin = Position(
                anchor.x + 4,
                anchor.y + (12 if source_is_north else 0),
            )
            chemical_step = (0, 8)
            input_preference = "north" if source_is_north else "south"
            output_preference = "south" if source_is_north else "north"
        for index in range(sizing["refinery_count"]):
            position = refinery_origin.offset(
                refinery_step[0] * index,
                refinery_step[1] * index,
            )
            block_id = f"oil-refining-{index + 1:02d}"
            action_id = add_build(
                "oil-refinery",
                position,
                refinery_direction,
                "basic-oil-processing",
                block_id,
                recipe="basic-oil-processing",
                defer_recipe=True,
            )
            reserve_footprint(position, 2)
            refinery_positions.append(position)
            refinery_actions.append(action_id)
            input_port, input_direction = self.infrastructure.recipe_fluid_connection(
                refinery_machine,
                refinery_recipe,
                "crude-oil",
                position,
                production_type="input",
                prefer=input_preference,
                direction=refinery_direction,
            )
            refinery_input_ports.append(input_port)
            refinery_input_directions.append(input_direction)
            output_port, output_direction = self.infrastructure.recipe_fluid_connection(
                refinery_machine,
                refinery_recipe,
                "petroleum-gas",
                position,
                production_type="output",
                prefer=output_preference,
                direction=refinery_direction,
            )
            refinery_output_ports.append(output_port)
            refinery_output_directions.append(output_direction)

        chemical_positions: dict[str, list[Position]] = {}
        chemical_actions: dict[str, list[str]] = {}
        chemical_recipes: dict[str, str] = {}
        chemical_input_ports: dict[tuple[str, str], list[Position]] = {}
        chemical_input_directions: dict[tuple[str, str], list[int]] = {}
        chemical_index = 0
        for output_item in sorted(sizing["outputs"]):
            recipe = self._recipe_for_output(output_item)
            if recipe is None:
                raise MissionStrategyRequired(
                    f"no enabled deterministic recipe produces {output_item}"
                )
            chemical_recipes[output_item] = recipe.name
            machine_count = sizing["machine_counts"][output_item]
            chemical_positions[output_item] = []
            chemical_actions[output_item] = []
            for index in range(machine_count):
                position = chemical_origin.offset(
                    chemical_step[0] * chemical_index,
                    chemical_step[1] * chemical_index,
                )
                chemical_index += 1
                block_id = f"chemistry-{output_item}-{index + 1:02d}"
                machine_action = add_build(
                    "chemical-plant",
                    position,
                    Direction.NORTH,
                    f"recipe:{recipe.name}",
                    block_id,
                    recipe=recipe.name,
                    defer_recipe=True,
                )
                reserve_footprint(position, 1)
                chemical_positions[output_item].append(position)
                chemical_actions[output_item].append(machine_action)
                for ingredient in recipe.ingredients:
                    if ingredient.type != "fluid":
                        continue
                    preference = "south" if ingredient.name == "water" else "north"
                    port, port_direction = self.infrastructure.recipe_fluid_connection(
                        chemical_machine,
                        recipe,
                        ingredient.name,
                        position,
                        production_type="input",
                        prefer=preference,
                    )
                    chemical_input_ports.setdefault(
                        (output_item, ingredient.name),
                        [],
                    ).append(port)
                    chemical_input_directions.setdefault(
                        (output_item, ingredient.name),
                        [],
                    ).append(port_direction)

                output_inserter = add_build(
                    inserter_name,
                    position.offset(2, 0),
                    Direction.WEST,
                    f"output:{output_item}",
                    block_id,
                    depends_on=(machine_action,),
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
                egress_inserter_position = chest_position.offset(1, 0)
                egress_belt_position = chest_position.offset(2, 0)
                egress_tiles = {
                    _position_tile(chest_position.offset(distance, 0))
                    for distance in range(1, 7)
                }
                if egress_tiles & (
                    blocked_world | water_blocked | occupied | belt_tiles
                ):
                    raise MissionStrategyRequired(
                        f"fluid output {output_item} has no clear extraction "
                        f"corridor at {chest_position.x},{chest_position.y}"
                    )
                occupied.update(egress_tiles)
                endpoint_id = (
                    f"fc-mission-input-{self.mission.spec.id}-"
                    f"{self.stage.id}-{output_item}-{index + 1:02d}"
                )
                register_id = f"register-{output_item}-{index + 1:02d}"
                per_machine_rate = sizing["outputs"][output_item] / machine_count
                actions.append(
                    PlanAction(
                        register_id,
                        "register_input",
                        f"Register {output_item} chemistry output.",
                        {
                            "endpoint_id": endpoint_id,
                            "entity": chest_name,
                            "item": output_item,
                            "rate_per_minute": per_machine_rate,
                            "position": chest_position.to_dict(),
                            "owner_player": self.mission.spec.owner_player,
                            "block_id": block_id,
                            "egress_direction": Direction.EAST,
                            "egress_inserter_position": (
                                egress_inserter_position.to_dict()
                            ),
                            "egress_belt_position": (egress_belt_position.to_dict()),
                        },
                        depends_on=(output_inserter, output_chest),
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
                        "egress_direction": Direction.EAST,
                        "egress_inserter_position": (
                            egress_inserter_position.to_dict()
                        ),
                        "egress_belt_position": egress_belt_position.to_dict(),
                    }
                )

        self._route_solid_inputs(
            sizing["item_inputs"],
            chemical_positions,
            chemical_actions,
            blocked_world | water_blocked,
            occupied,
            belt_tiles,
            add_build,
            inserter_name,
            route_sources=False,
        )

        pumpjack_positions = self.infrastructure.select_crude_wells(
            crude_points,
            sizing["pumpjack_count"],
            blocked_world | occupied | belt_tiles,
            reference=anchor,
        )
        pumpjack_spec = self.catalog.entities["pumpjack"]
        pumpjack_ports: list[Position] = []
        pumpjack_port_directions: list[int] = []
        pumpjack_actions: list[str] = []
        for index, position in enumerate(pumpjack_positions, start=1):
            block_id = f"crude-oil-{index:02d}"
            action_id = add_build(
                "pumpjack",
                position,
                Direction.NORTH,
                "extract:crude-oil",
                block_id,
            )
            reserve_footprint(position, 1)
            pumpjack_actions.append(action_id)
            port, port_direction = self.infrastructure.entity_fluid_connection(
                pumpjack_spec,
                position,
                Direction.NORTH,
                "output",
                "north",
            )
            pumpjack_ports.append(port)
            pumpjack_port_directions.append(port_direction)

        offshore_spec = self.catalog.entities["offshore-pump"]
        water_destinations = [
            port
            for (output_item, fluid), ports in sorted(chemical_input_ports.items())
            if fluid == "water"
            for port in ports
        ]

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
                min(_distance_squared(port, target) for target in water_destinations),
                position.y,
                position.x,
                direction,
            )

        placement = min(
            context.get("offshore_pump_placements", []),
            key=offshore_score,
        )
        offshore_position = Position.from_dict(placement.get("position"))
        offshore_direction = int(placement.get("direction", Direction.NORTH))
        offshore_action = add_build(
            "offshore-pump",
            offshore_position,
            offshore_direction,
            "extract:water",
            "water-intake",
        )
        water_source_port, water_source_direction = (
            self.infrastructure.entity_fluid_connection(
                offshore_spec,
                offshore_position,
                offshore_direction,
                "output",
                "nearest",
            )
        )

        fluid_requests: list[FluidRouteRequest] = []
        for index, (port, action_id) in enumerate(
            zip(pumpjack_ports, pumpjack_actions, strict=False),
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
                    block_id=f"crude-oil-{index:02d}",
                    source_clearance=self.infrastructure.port_clearance(
                        port,
                        pumpjack_port_directions[index - 1],
                    ),
                    target_clearance=self.infrastructure.port_clearance(
                        refinery_input_ports[refinery_index],
                        refinery_input_directions[refinery_index],
                    ),
                )
            )
        for index in range(1, len(refinery_input_ports)):
            fluid_requests.append(
                FluidRouteRequest(
                    f"crude-trunk-{index:02d}",
                    "crude-oil",
                    refinery_input_ports[index - 1],
                    refinery_input_ports[index],
                    source_dependency=refinery_actions[index - 1],
                    target_dependency=refinery_actions[index],
                    block_id="crude-trunk",
                    source_clearance=self.infrastructure.port_clearance(
                        refinery_input_ports[index - 1],
                        refinery_input_directions[index - 1],
                    ),
                    target_clearance=self.infrastructure.port_clearance(
                        refinery_input_ports[index],
                        refinery_input_directions[index],
                    ),
                )
            )

        petroleum_targets = [
            port
            for (output_item, fluid), ports in sorted(chemical_input_ports.items())
            if fluid == "petroleum-gas"
            for port in ports
        ]
        petroleum_target_actions = [
            action_id
            for output_item in sorted(chemical_actions)
            if (
                output_item,
                "petroleum-gas",
            )
            in chemical_input_ports
            for action_id in chemical_actions[output_item]
        ]
        petroleum_target_directions = [
            direction
            for output_item in sorted(chemical_actions)
            if (
                output_item,
                "petroleum-gas",
            )
            in chemical_input_directions
            for direction in chemical_input_directions[(output_item, "petroleum-gas")]
        ]
        petroleum_target_centers = [
            position
            for output_item in sorted(chemical_positions)
            if (
                output_item,
                "petroleum-gas",
            )
            in chemical_input_ports
            for position in chemical_positions[output_item]
        ]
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
        for index, (
            port,
            target_action,
            _target_center,
            target_direction,
        ) in enumerate(
            zip(
                petroleum_targets,
                petroleum_target_actions,
                petroleum_target_centers,
                petroleum_target_directions,
                strict=False,
            ),
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    f"petroleum-consumer-{index:02d}",
                    "petroleum-gas",
                    petroleum_hub,
                    port,
                    source_dependency=refinery_actions[0],
                    target_dependency=target_action,
                    block_id="petroleum-trunk",
                    source_clearance=self.infrastructure.port_clearance(
                        petroleum_hub,
                        refinery_output_directions[0],
                    ),
                    target_clearance=self.infrastructure.port_clearance(
                        port,
                        target_direction,
                    ),
                )
            )

        water_targets = [
            port
            for (output_item, fluid), ports in sorted(chemical_input_ports.items())
            if fluid == "water"
            for port in ports
        ]
        water_target_actions = [
            action_id
            for output_item in sorted(chemical_actions)
            if (output_item, "water") in chemical_input_ports
            for action_id in chemical_actions[output_item]
        ]
        water_target_directions = [
            direction
            for output_item in sorted(chemical_actions)
            if (output_item, "water") in chemical_input_directions
            for direction in chemical_input_directions[(output_item, "water")]
        ]
        water_target_centers = [
            position
            for output_item in sorted(chemical_positions)
            if (output_item, "water") in chemical_input_ports
            for position in chemical_positions[output_item]
        ]
        for index, (
            port,
            target_action,
            _target_center,
            target_direction,
        ) in enumerate(
            zip(
                water_targets,
                water_target_actions,
                water_target_centers,
                water_target_directions,
                strict=False,
            ),
            start=1,
        ):
            fluid_requests.append(
                FluidRouteRequest(
                    f"water-consumer-{index:02d}",
                    "water",
                    water_source_port,
                    port,
                    source_dependency=offshore_action,
                    target_dependency=target_action,
                    block_id="water-trunk",
                    source_clearance=self.infrastructure.port_clearance(
                        water_source_port,
                        water_source_direction,
                    ),
                    target_clearance=self.infrastructure.port_clearance(
                        port,
                        target_direction,
                    ),
                )
            )

        reserved_manifold_tiles: set[tuple[int, int]] = set()
        for request in fluid_requests:
            reserved_manifold_tiles.update(
                _position_tile(position)
                for position in (
                    request.source,
                    request.target,
                    *request.source_clearance,
                    *request.target_clearance,
                )
            )
            if not (
                request.id.startswith("crude-trunk-")
                or request.id.startswith("petroleum-source-")
            ):
                continue
            start = _position_tile(
                request.source_clearance[-1]
                if request.source_clearance
                else request.source
            )
            target = _position_tile(
                request.target_clearance[-1]
                if request.target_clearance
                else request.target
            )
            if start[0] == target[0]:
                reserved_manifold_tiles.update(
                    (start[0], y)
                    for y in range(
                        min(start[1], target[1]),
                        max(start[1], target[1]) + 1,
                    )
                )
            elif start[1] == target[1]:
                reserved_manifold_tiles.update(
                    (x, start[1])
                    for x in range(
                        min(start[0], target[0]),
                        max(start[0], target[0]) + 1,
                    )
                )

        used_inputs = self._route_solid_inputs(
            sizing["item_inputs"],
            chemical_positions,
            chemical_actions,
            blocked_world | water_blocked,
            occupied | reserved_manifold_tiles,
            belt_tiles,
            add_build,
            inserter_name,
            route_sources=True,
            input_allocations=allocations,
            underground_tunnels=underground_tunnels,
        )

        inserter_power_targets = [
            Position.from_dict(action.payload["position"])
            for action in actions
            if action.type == "build"
            and str(action.payload.get("entity", "")).endswith("inserter")
        ]
        power_target_by_tile: dict[
            tuple[int, int],
            tuple[Position, float],
        ] = {}
        for position, footprint_allowance in (
            *((position, 2.0) for position in refinery_positions),
            *(
                (position, 1.0)
                for positions in chemical_positions.values()
                for position in positions
            ),
            *((position, 1.0) for position in pumpjack_positions),
            (offshore_position, 0.5),
            *((position, 0.0) for position in inserter_power_targets),
        ):
            tile = _position_tile(position)
            previous = power_target_by_tile.get(tile)
            if previous is None or footprint_allowance > previous[1]:
                power_target_by_tile[tile] = (
                    position,
                    footprint_allowance,
                )
        power_targets = list(power_target_by_tile.values())
        power_anchor = min(
            (
                Position.from_dict(value.get("position"))
                for value in context.get("power_poles", [])
            ),
            key=lambda value: (
                min(_distance_squared(value, target) for target, _ in power_targets),
                value.y,
                value.x,
            ),
        )
        water_escape = {
            (
                _position_tile(water_source_port)[0] + offset_x,
                _position_tile(water_source_port)[1] + offset_y,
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
        pipe_errors: list[str] = []
        fluids = tuple(sorted({request.fluid for request in fluid_requests}))
        for fluid_priority in ((), *permutations(fluids)):
            try:
                candidate_actions, candidate_routes = compile_fluid_pipe_routes(
                    fluid_requests,
                    blocked_tiles=(
                        blocked_world
                        | occupied
                        | belt_tiles
                        | (water_blocked - water_escape)
                    ),
                    underground_crossing_tiles=(
                        (blocked_world | belt_tiles)
                        if "pipe-to-ground" in capabilities.entities
                        else ()
                    ),
                    owner_player=self.mission.spec.owner_player,
                    idempotency_prefix=(f"{self.mission.spec.id}:{self.stage.id}"),
                    fluid_priority=fluid_priority,
                    compact_straight_runs=("pipe-to-ground" in capabilities.entities),
                )
                pipe_candidates.append(
                    (
                        len(candidate_actions),
                        fluid_priority,
                        candidate_actions,
                        candidate_routes,
                    )
                )
            except ValueError as exc:
                pipe_errors.append(f"{','.join(fluid_priority)}: {exc}")
        if not pipe_candidates:
            request_summary = [
                (
                    request.id,
                    request.fluid,
                    _position_tile(request.source),
                    _position_tile(request.target),
                )
                for request in fluid_requests
            ]
            raise MissionStrategyRequired(
                "all bounded fluid route orders failed: "
                + " | ".join(pipe_errors)
                + f"; requests={request_summary}"
            )
        _, _, pipe_actions, route_action_ids = min(
            pipe_candidates,
            key=lambda value: (value[0], value[1]),
        )
        actions.extend(pipe_actions)
        for action in pipe_actions:
            position = Position.from_dict(action.payload["position"])
            tile = _position_tile(position)
            occupied.add(tile)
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
        fluid_output_contracts = _append_managed_fluid_outputs(
            actions,
            {
                "crude-oil": 500.0,
                "petroleum-gas": 500.0,
                "water": 500.0,
            },
            self.mission,
            self.stage,
        )

        self.infrastructure.add_power_network(
            power_targets,
            power_anchor,
            pole_name,
            blocked_world | water_blocked,
            occupied,
            belt_tiles,
            add_build,
        )

        infrastructure_ids = {action.id for action in actions}
        dependency_ids = {
            dependency for action in actions for dependency in action.depends_on
        }
        commissioning_dependencies = tuple(sorted(infrastructure_ids - dependency_ids))
        commissioning_specs = [
            (
                action_id,
                position,
                "oil-refinery",
                "basic-oil-processing",
                f"oil-refining-{index + 1:02d}",
            )
            for index, (action_id, position) in enumerate(
                zip(refinery_actions, refinery_positions, strict=False)
            )
        ]
        commissioning_specs.extend(
            (
                chemical_actions[output_item][index],
                position,
                "chemical-plant",
                chemical_recipes[output_item],
                f"chemistry-{output_item}-{index + 1:02d}",
            )
            for output_item in sorted(chemical_positions)
            for index, position in enumerate(chemical_positions[output_item])
        )
        for machine_action, position, entity, recipe, block_id in commissioning_specs:
            action_id = f"commission-{machine_action}"
            actions.append(
                PlanAction(
                    action_id,
                    "set_recipe",
                    f"Commission {entity} with {recipe}.",
                    {
                        "entity": entity,
                        "position": position.to_dict(),
                        "recipe": recipe,
                        "owner_player": self.mission.spec.owner_player,
                        "block_id": block_id,
                    },
                    depends_on=commissioning_dependencies,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                    ),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )

        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        outputs = sizing["outputs"]
        targets = tuple(
            VerificationTarget(
                item,
                rate,
                rate * 0.9,
                "final",
            )
            for item, rate in sorted(outputs.items())
        )
        fluid_contracts = [
            {
                "id": request.id,
                "fluid": request.fluid,
                "action_ids": list(route_action_ids.get(request.id, ())),
            }
            for request in sorted(fluid_requests, key=lambda value: value.id)
        ]
        verification = VerificationSpec(
            target_item=targets[0].item,
            target_rate_per_minute=targets[0].target_rate_per_minute,
            minimum_rate_per_minute=targets[0].minimum_rate_per_minute,
            targets=targets,
            domain="fluid-chemistry-outputs",
            contracts={
                "endpoints": output_contracts,
                "fluid_endpoints": fluid_output_contracts,
                "fluid_routes": fluid_contracts,
            },
        )
        power_kw = (
            sizing["refinery_count"] * refinery_machine.energy_usage_kw
            + sum(sizing["machine_counts"].values()) * chemical_machine.energy_usage_kw
            + sizing["pumpjack_count"] * 90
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
            surface=sketch.surfaces[0],
        )
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Deterministic basic-oil and chemical production with dedicated "
                "crude, petroleum, and water networks."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every fluid route remains dedicated to one approved fluid.",
                "Basic-oil refineries and chemical plants use live unlocked recipes.",
                "Plastic and sulfur buffers remain registered for later stages.",
                "Measured output reaches at least 90 percent of the approved rates.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            expected_metrics={
                **outputs,
                "petroleum-gas": sizing["fluid_inputs"]["petroleum-gas"],
                "crude-oil": sizing["crude_rate"],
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

    def _sizing(self) -> dict[str, Any]:
        outputs = self._output_rates()
        if not outputs:
            raise MissionStrategyRequired(
                "fluid chemistry stage has no requested output rates"
            )
        machine_counts: dict[str, int] = {}
        fluid_inputs: Counter[str] = Counter()
        item_inputs: Counter[str] = Counter()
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
                else:
                    item_inputs[ingredient.name] += demand

        petroleum_rate = fluid_inputs.get("petroleum-gas", 0.0)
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

    def _route_solid_inputs(
        self,
        requirements: dict[str, float],
        chemical_positions: dict[str, list[Position]],
        chemical_actions: dict[str, list[str]],
        blocked_world: set[tuple[int, int]],
        occupied: set[tuple[int, int]],
        belt_tiles: set[tuple[int, int]],
        add_build,
        inserter_name: str,
        *,
        route_sources: bool = True,
        input_allocations: tuple[InputAllocation, ...] = (),
        underground_tunnels: set[tuple[int, int, int]] | None = None,
    ) -> list[InputEndpoint]:
        used: list[InputEndpoint] = []
        for item, required_rate in sorted(requirements.items()):
            consumers: list[tuple[Position, str, str]] = []
            for output_item, positions in sorted(chemical_positions.items()):
                recipe = self._recipe_for_output(output_item)
                if recipe is None or not any(
                    ingredient.name == item and ingredient.type == "item"
                    for ingredient in recipe.ingredients
                ):
                    continue
                for index, position in enumerate(positions):
                    consumers.append(
                        (
                            position,
                            chemical_actions[output_item][index],
                            output_item,
                        )
                    )
            if not consumers:
                continue
            belt_x = math.floor(consumers[0][0].x) - 3
            minimum_y = math.floor(min(value[0].y for value in consumers))
            maximum_y = math.floor(max(value[0].y for value in consumers))
            endpoints = self.infrastructure.endpoints(item)
            north_end = Position(belt_x + 0.5, minimum_y + 0.5)
            south_end = Position(belt_x + 0.5, maximum_y + 0.5)
            upstream = min(
                (north_end, south_end),
                key=lambda candidate: (
                    min(
                        (
                            _distance_squared(endpoint.position, candidate)
                            for endpoint in endpoints
                        ),
                        default=math.inf,
                    ),
                    candidate.y,
                    candidate.x,
                ),
            )
            belt_direction = (
                Direction.SOUTH if upstream == north_end else Direction.NORTH
            )
            local_belt_actions: dict[tuple[int, int], str] = {}
            for y in range(minimum_y, maximum_y + 1):
                position = Position(belt_x + 0.5, y + 0.5)
                local_belt_actions[(belt_x, y)] = add_build(
                    "transport-belt",
                    position,
                    belt_direction,
                    f"input:{item}",
                    f"chemistry-input-{item}",
                )
            for position, machine_action, output_item in consumers:
                y = math.floor(position.y)
                add_build(
                    inserter_name,
                    Position(belt_x + 1.5, y + 0.5),
                    Direction.WEST,
                    f"feed:{item}",
                    f"chemistry-{output_item}",
                    depends_on=(
                        machine_action,
                        local_belt_actions[(belt_x, y)],
                    ),
                )

            if not route_sources:
                continue
            allocated_rate_by_endpoint = {
                allocation.endpoint_id: allocation.allocated_rate_per_minute
                for allocation in input_allocations
                if allocation.item == item
                and allocation.allocated_rate_per_minute > 1e-6
            }
            if allocated_rate_by_endpoint:
                selected = [
                    endpoint
                    for endpoint in endpoints
                    if endpoint.id in allocated_rate_by_endpoint
                ]
                supplied = sum(
                    allocated_rate_by_endpoint[endpoint.id] for endpoint in selected
                )
            else:
                selected = []
                supplied = 0.0
                for endpoint in sorted(
                    endpoints,
                    key=lambda value: (
                        -value.available_rate,
                        value.position.y,
                        value.position.x,
                        value.id,
                    ),
                ):
                    if endpoint.available_rate <= 1e-6:
                        continue
                    selected.append(endpoint)
                    supplied += endpoint.available_rate
                    if supplied + 1e-6 >= required_rate:
                        break
            if supplied + 1e-6 < required_rate:
                raise MissingInputError(
                    {item: required_rate},
                    {
                        item: {
                            "required": required_rate,
                            "declared": sum(
                                endpoint.rate_per_minute
                                for endpoint in self.infrastructure.endpoints(item)
                            ),
                            "usable": sum(
                                min(120.0, endpoint.rate_per_minute)
                                for endpoint in self.infrastructure.endpoints(item)
                            ),
                            "missing": required_rate - supplied,
                        }
                    },
                )

            network_targets = [upstream]
            for endpoint in selected:
                selected_route = None
                if (
                    endpoint.egress_inserter_position is not None
                    and endpoint.egress_belt_position is not None
                ):
                    source_choices = (
                        (
                            endpoint.egress_inserter_position,
                            endpoint.egress_belt_position,
                            _direction_between(
                                _position_tile(endpoint.egress_inserter_position),
                                _position_tile(endpoint.position),
                            ),
                        ),
                    )
                else:
                    source_choices = (
                        (
                            endpoint.position.offset(1, 0),
                            endpoint.position.offset(2, 0),
                            Direction.WEST,
                        ),
                        (
                            endpoint.position.offset(0, 1),
                            endpoint.position.offset(0, 2),
                            Direction.NORTH,
                        ),
                        (
                            endpoint.position.offset(0, -1),
                            endpoint.position.offset(0, -2),
                            Direction.SOUTH,
                        ),
                        (
                            endpoint.position.offset(-1, 0),
                            endpoint.position.offset(-2, 0),
                            Direction.EAST,
                        ),
                    )
                for inserter_position, start, direction in source_choices:
                    if (
                        _position_tile(inserter_position)
                        in blocked_world | occupied | belt_tiles
                        or _position_tile(start)
                        in blocked_world | occupied | belt_tiles
                    ):
                        continue
                    for target in sorted(
                        network_targets,
                        key=lambda value: (
                            _distance_squared(start, value),
                            value.y,
                            value.x,
                        ),
                    ):
                        route_blocked = (blocked_world | occupied | belt_tiles) - {
                            _position_tile(target)
                        }
                        route_blocked.add(_position_tile(inserter_position))
                        route_limit = _maximum_route_tiles(
                            start,
                            target,
                        )
                        path = _bounded_path(
                            start,
                            target,
                            route_blocked,
                            route_limit,
                        )
                        if path and len(path) <= route_limit:
                            selected_route = (
                                inserter_position,
                                direction,
                                tuple(BeltRouteStep(point) for point in path),
                            )
                            break
                        underground_entity = self.catalog.entities.get(
                            "underground-belt"
                        )
                        underground_route = None
                        if (
                            underground_entity is not None
                            and underground_entity.available
                            and "underground-belt" in self.catalog.items
                        ):
                            underground_route = _bounded_path_with_underground(
                                start,
                                target,
                                route_blocked,
                                route_limit,
                                tunnel_occupancy=(underground_tunnels or set()),
                            )
                        if underground_route is not None and any(
                            _position_tile(step.position) in (blocked_world | occupied)
                            or (
                                _position_tile(step.position) in belt_tiles
                                and _position_tile(step.position)
                                != _position_tile(target)
                            )
                            for step in underground_route.steps
                        ):
                            underground_route = None
                        if underground_route is not None:
                            selected_route = (
                                inserter_position,
                                direction,
                                underground_route.steps,
                            )
                            break
                    if selected_route is not None:
                        break
                if selected_route is None:
                    raise MissionStrategyRequired(
                        f"no crossing-free {item} route connects endpoint {endpoint.id}"
                    )
                inserter_position, direction, route_steps = selected_route
                previous = add_build(
                    inserter_name,
                    inserter_position,
                    direction,
                    f"source:{item}",
                    f"source-{endpoint.id}",
                )

                def emit_route_step(
                    step: BeltRouteStep,
                    belt_direction: int,
                    dependencies: tuple[str, ...],
                    route_item: str = item,
                    route_endpoint_id: str = endpoint.id,
                ) -> str:
                    return add_build(
                        step.entity,
                        Position(
                            math.floor(step.position.x) + 0.5,
                            math.floor(step.position.y) + 0.5,
                        ),
                        belt_direction,
                        f"route:{route_item}",
                        f"route-{route_endpoint_id}",
                        depends_on=dependencies,
                        belt_to_ground_type=(step.belt_to_ground_type),
                    )

                emit_belt_route_steps(
                    route_steps,
                    emit_route_step,
                    initial_dependency=previous,
                )
                if underground_tunnels is not None:
                    underground_tunnels.update(
                        _underground_tunnel_occupancy(route_steps)
                    )
                added_points = [
                    Position(
                        math.floor(step.position.x) + 0.5,
                        math.floor(step.position.y) + 0.5,
                    )
                    for step in route_steps
                    if step.entity == "transport-belt"
                ]
                network_targets.extend(added_points)
                used.append(endpoint)
        return used
