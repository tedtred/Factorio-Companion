from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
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
from factorio_companion.contracts.models.mission import (
    MissionStage,
    MissionState,
)
from factorio_companion.contracts.models.planning import (
    PlanAction,
    PlanRevision,
    VerificationSpec,
    VerificationTarget,
)
from factorio_companion.contracts.models.technology import (
    CapabilitySnapshot,
)
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.contracts.models.world import (
    GoalSpec,
    RiskAssessment,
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


class WaterFedAssemblyCapabilityPlanner:
    id = "nauvis-water-fed-assembly-v1"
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
        if domain != "water-fed-assembly":
            reasons.append(
                f"domain {domain or 'unspecified'} is not water-fed assembly"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the water-fed assembly compiler supports Nauvis only")
        try:
            sizing = self._water_sizing()
            ProceduralPlanner.allocate_inputs(
                self.infrastructure.endpoints(),
                sizing["item_inputs"],
            )
        except (MissionStrategyRequired, MissingInputError, ValueError) as exc:
            reasons.append(str(exc))
            return False, tuple(dict.fromkeys(reasons))
        for recipe_name in sizing["recipes"]:
            if recipe_name not in capabilities.recipes:
                reasons.append(f"recipe {recipe_name} is not currently unlocked")
        for entity in (
            sizing["machine"].name,
            "offshore-pump",
            "pipe",
            "pipe-to-ground",
            "transport-belt",
        ):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if not any(
            name in capabilities.entities for name in ("fast-inserter", "inserter")
        ):
            reasons.append("no currently placeable inserter is available")
        if (
            any(
                len(
                    [
                        ingredient
                        for ingredient in recipe.ingredients
                        if ingredient.type == "item"
                    ]
                )
                == 2
                for recipe in sizing["recipes"].values()
            )
            and "long-handed-inserter" not in capabilities.entities
        ):
            reasons.append("two-solid water-fed recipes require long-handed-inserters")
        if not select_chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not select_pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        context = self.snapshot.site_context or {}
        zone = approved_surface_zone(self.mission, "nauvis")
        if not any(
            _position_in_zone(Position.from_dict(value.get("position")), zone)
            for value in context.get("offshore_pump_placements", [])
        ):
            reasons.append("bounded mission zone has no offshore-pump placement")
        if not any(
            _position_in_zone(Position.from_dict(value.get("position")), zone)
            for value in context.get("power_poles", [])
        ):
            reasons.append("water-fed assembly has no in-zone power anchor")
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
            throughput_headroom=1,
            risk=plan.risk,
            score=860 - len(plan.actions) / 1000,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def _output_rates(self) -> dict[str, float]:
        return {
            str(item): float(rate)
            for item, rate in sorted(
                (
                    self.stage.verification.get("output_rates") or {"concrete": 60.0}
                ).items()
            )
            if float(rate) > 0
        }

    def _water_sizing(self) -> dict[str, Any]:
        outputs = self._output_rates()
        if not outputs:
            raise MissionStrategyRequired("water-fed assembly has no requested outputs")
        recipes: dict[str, Any] = {}
        item_inputs: Counter[str] = Counter()
        water_rate = 0.0
        machine_counts: dict[str, int] = {}
        selected_machine = None
        power_kw = 0.0
        for output_item, output_rate in outputs.items():
            recipe = self.catalog.recipe_for_product(output_item)
            if recipe is None or not recipe.enabled:
                raise MissionStrategyRequired(
                    f"no enabled deterministic recipe produces {output_item}"
                )
            products = [
                value
                for value in recipe.products
                if value.name == output_item
                and value.type == "item"
                and value.probability == 1
            ]
            fluids = [value for value in recipe.ingredients if value.type == "fluid"]
            solids = [value for value in recipe.ingredients if value.type == "item"]
            if (
                len(products) != 1
                or products[0].amount <= 0
                or len(fluids) != 1
                or fluids[0].name != "water"
                or len(solids) == 0
                or len(solids) > 2
            ):
                raise MissionStrategyRequired(
                    f"{recipe.name} is not a supported one-water, "
                    "one-or-two-solid recipe"
                )
            machine = self.catalog.machine_for_category(
                recipe.category,
                "nauvis",
            )
            if selected_machine is not None and machine.name != selected_machine.name:
                raise MissionStrategyRequired(
                    "water-fed assembly outputs require different machine types"
                )
            selected_machine = machine
            crafts = output_rate / products[0].amount
            count = max(
                1,
                math.ceil(crafts / (machine.crafting_speed * 60 / recipe.energy)),
            )
            machine_counts[output_item] = count
            power_kw += count * machine.energy_usage_kw
            water_rate += crafts * fluids[0].amount
            for ingredient in solids:
                item_inputs[ingredient.name] += crafts * ingredient.amount
            recipes[output_item] = recipe
        if selected_machine is None:
            raise MissionStrategyRequired(
                "water-fed assembly found no crafting machine"
            )
        return {
            "outputs": outputs,
            "recipes": recipes,
            "item_inputs": dict(item_inputs),
            "water_rate": water_rate,
            "machine_counts": machine_counts,
            "machine": selected_machine,
            "estimated_power_kw": power_kw,
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        sizing = self._water_sizing()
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
                "water-fed assembly requires a chest and electric pole"
            )
        blocked_world: set[tuple[int, int]] = set()
        wide_types = {
            "assembling-machine",
            "furnace",
            "lab",
            "mining-drill",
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
        preferred = (
            Position(
                sum(value.position.x for value in leased) / len(leased) + 48,
                sum(value.position.y for value in leased) / len(leased),
            )
            if leased
            else None
        )
        machine_total = sum(sizing["machine_counts"].values())
        anchor = self.infrastructure.component_anchor(
            blocked_world | endpoint_tiles | water_tiles,
            width=max(88, machine_total * 8 + 40),
            height=56,
            preferred=preferred,
        )
        workspace = WaterBuildWorkspace(
            self.catalog,
            self.mission.spec.owner_player,
            self.mission.spec.id,
            self.stage.id,
            blocked_world,
        )
        actions = workspace.actions
        previews = workspace.previews
        required = workspace.required
        occupied = workspace.occupied
        belt_tiles = workspace.belt_tiles
        add_build = workspace.add_build
        machine_positions, output_contracts, solid_targets = emit_water_assembly_cells(
            workspace,
            sizing,
            anchor,
            chest_name,
            inserter_name,
        )
        machine_water_ports: dict[
            str,
            tuple[Position, int, tuple[Position, ...]],
        ] = {}
        for output_item, position, machine_action in machine_positions:
            recipe = sizing["recipes"][output_item]
            port, port_direction = self.infrastructure.recipe_fluid_connection(
                sizing["machine"],
                recipe,
                "water",
                position,
                production_type="input",
                prefer="east",
                direction=Direction.EAST,
            )
            machine_water_ports[machine_action] = (
                port,
                port_direction,
                self.infrastructure.port_clearance(
                    port,
                    port_direction,
                ),
            )
        used_inputs = self.infrastructure.route_registered_items(
            sizing["item_inputs"],
            allocations,
            solid_targets,
            blocked_world
            | endpoint_tiles
            | {
                _position_tile(position)
                for port, _direction, clearance in machine_water_ports.values()
                for position in (port, *clearance)
            },
            occupied,
            belt_tiles,
            add_build,
            inserter_name,
        )

        offshore_position, fluid_requests, route_action_ids = route_water_pipes(
            workspace,
            sizing,
            machine_positions,
            machine_water_ports,
            context,
            zone,
            anchor,
            self.infrastructure,
            water_tiles,
        )
        power_anchor = connect_water_assembly_power(
            workspace,
            machine_positions,
            offshore_position,
            context,
            zone,
            pole_name,
            self.infrastructure,
            water_tiles,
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
            domain="water-fed-assembly-outputs",
            contracts={
                "endpoints": output_contracts,
                "fluid_routes": [
                    {
                        "id": request.id,
                        "fluid": request.fluid,
                        "action_ids": list(route_action_ids.get(request.id, ())),
                    }
                    for request in fluid_requests
                ],
            },
        )
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        quote = {
            "materials": dict(required),
            "power_kw": sizing["estimated_power_kw"],
            "area_tiles": _area_for_previews(previews),
        }
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Water-routed assembling cells with leased solid inputs and "
                "registered measured output buffers."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every assembler uses an enabled live recipe.",
                "The approved water network reaches every machine fluid port.",
                "Solid inputs are leased from registered endpoint contracts.",
                "Measured outputs reach at least 90 percent of their quote.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=anchor,
            expected_metrics={
                **sizing["outputs"],
                "water": sizing["water_rate"],
                "estimated_power_kw": sizing["estimated_power_kw"],
            },
            planner_version=self.id,
            input_endpoints=tuple(used_inputs),
            input_allocations=allocations,
            work_packages=tuple(
                _make_work_packages(
                    actions,
                    self.catalog,
                    power_anchor,
                    package_count=2,
                )
            ),
            verification=verification,
            revision_schema=6,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan


@dataclass
class WaterBuildWorkspace:
    catalog: PrototypeCatalog
    owner_player: int
    mission_id: str
    stage_id: str
    blocked_world: set[tuple[int, int]]
    actions: list[PlanAction] = field(default_factory=list)
    previews: list[dict[str, Any]] = field(default_factory=list)
    required: Counter[str] = field(default_factory=Counter)
    occupied: set[tuple[int, int]] = field(default_factory=set)
    belt_tiles: set[tuple[int, int]] = field(default_factory=set)
    entity_at: dict[tuple[int, int], tuple[str, str]] = field(default_factory=dict)

    def add_build(
        self,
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
        existing = self.entity_at.get(tile)
        if existing is not None:
            if existing[0] != entity:
                raise MissionStrategyRequired(
                    f"water-fed assembly collision at {tile[0]},{tile[1]}"
                )
            return existing[1]
        if tile in self.blocked_world or tile in self.occupied:
            raise MissionStrategyRequired(
                f"existing structure blocks water-fed assembly at {tile[0]},{tile[1]}"
            )
        action_id = f"build-{len(self.actions):04d}-{entity}"
        entity_spec = self.catalog.entities.get(entity)
        item = entity_spec.item if entity_spec is not None else entity
        payload: dict[str, Any] = {
            "entity": entity,
            "item": item,
            "position": normalized.to_dict(),
            "direction": int(direction),
            "owner_player": self.owner_player,
            "block_id": block_id,
            "role": role,
        }
        if recipe:
            payload["recipe"] = recipe
        self.actions.append(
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
                idempotency_key=f"{self.mission_id}:{self.stage_id}:{action_id}",
            )
        )
        self.previews.append(
            {
                "name": entity,
                "position": normalized.to_dict(),
                "direction": int(direction),
                "role": role,
                "block_id": block_id,
            }
        )
        self.required[item] += 1
        self.entity_at[tile] = (entity, action_id)
        if entity == "transport-belt":
            self.belt_tiles.add(tile)
        else:
            self.occupied.add(tile)
        return action_id

    def reserve_machine(self, position: Position) -> None:
        tile_x, tile_y = _position_tile(position)
        self.occupied.update(
            (x, y)
            for x in range(tile_x - 1, tile_x + 2)
            for y in range(tile_y - 1, tile_y + 2)
        )


def emit_water_assembly_cells(
    workspace: WaterBuildWorkspace,
    sizing: dict[str, Any],
    anchor: Position,
    chest_name: str,
    inserter_name: str,
) -> tuple[
    list[tuple[str, Position, str]],
    list[dict[str, Any]],
    dict[str, list[Position]],
]:
    machine_positions: list[tuple[str, Position, str]] = []
    output_contracts: list[dict[str, Any]] = []
    output_index = 0
    for output_item, recipe in sizing["recipes"].items():
        per_machine_rate = (
            sizing["outputs"][output_item] / sizing["machine_counts"][output_item]
        )
        for index in range(sizing["machine_counts"][output_item]):
            position = anchor.offset(16 + output_index * 8, 0)
            output_index += 1
            block_id = f"water-{output_item}-{index + 1:02d}"
            machine_action = workspace.add_build(
                sizing["machine"].name,
                position,
                Direction.EAST,
                f"recipe:{recipe.name}",
                block_id,
                recipe=recipe.name,
            )
            workspace.reserve_machine(position)
            machine_positions.append((output_item, position, machine_action))
            output_inserter = workspace.add_build(
                inserter_name,
                position.offset(0, 2),
                Direction.NORTH,
                f"output:{output_item}",
                block_id,
                depends_on=(machine_action,),
            )
            chest_position = position.offset(0, 3)
            chest_action = workspace.add_build(
                chest_name,
                chest_position,
                Direction.NORTH,
                f"buffer:{output_item}",
                block_id,
                depends_on=(output_inserter,),
            )
            endpoint_id = (
                f"fc-mission-input-{workspace.mission_id}-"
                f"{workspace.stage_id}-{output_item}-{index + 1:02d}"
            )
            register_id = f"register-{output_item}-{index + 1:02d}"
            workspace.actions.append(
                PlanAction(
                    register_id,
                    "register_input",
                    f"Register {output_item} production output.",
                    {
                        "endpoint_id": endpoint_id,
                        "entity": chest_name,
                        "item": output_item,
                        "rate_per_minute": per_machine_rate,
                        "position": chest_position.to_dict(),
                        "owner_player": workspace.owner_player,
                        "block_id": block_id,
                    },
                    depends_on=(chest_action,),
                    idempotency_key=(
                        f"{workspace.mission_id}:{workspace.stage_id}:{register_id}"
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
    solid_targets = emit_water_solid_lanes(
        workspace,
        sizing,
        machine_positions,
        inserter_name,
    )
    return machine_positions, output_contracts, solid_targets


def emit_water_solid_lanes(
    workspace: WaterBuildWorkspace,
    sizing: dict[str, Any],
    machine_positions: list[tuple[str, Position, str]],
    inserter_name: str,
) -> dict[str, list[Position]]:
    targets: dict[str, list[Position]] = {item: [] for item in sizing["item_inputs"]}
    for item_index, item in enumerate(sorted(sizing["item_inputs"])):
        centers = [position for _, position, _ in machine_positions]
        belt_y = math.floor(centers[0].y) - (3 + item_index)
        minimum_x = min(math.floor(value.x) for value in centers) - 12
        maximum_x = max(math.floor(value.x) for value in centers) + 3
        local_actions: dict[int, str] = {}
        for x in range(minimum_x, maximum_x + 1):
            belt_position = Position(x + 0.5, belt_y + 0.5)
            local_actions[x] = workspace.add_build(
                "transport-belt",
                belt_position,
                Direction.EAST,
                f"input:{item}",
                f"water-input-{item}",
            )
            targets[item].append(belt_position)
        for output_item, position, machine_action in machine_positions:
            recipe = sizing["recipes"][output_item]
            if not any(
                ingredient.type == "item" and ingredient.name == item
                for ingredient in recipe.ingredients
            ):
                continue
            x = math.floor(position.x) + (-1 if item_index == 0 else 1)
            workspace.add_build(
                inserter_name if item_index == 0 else "long-handed-inserter",
                Position(x + 0.5, math.floor(position.y) - 1.5),
                Direction.NORTH,
                f"feed:{item}",
                f"water-input-{item}",
                depends_on=(machine_action, local_actions[x]),
            )
    return targets


def route_water_pipes(
    workspace: WaterBuildWorkspace,
    sizing: dict[str, Any],
    machine_positions: list[tuple[str, Position, str]],
    machine_water_ports: dict[
        str,
        tuple[Position, int, tuple[Position, ...]],
    ],
    context: dict[str, Any],
    zone: dict[str, Any],
    anchor: Position,
    infrastructure: ProductionInfrastructure,
    water_tiles: set[tuple[int, int]],
) -> tuple[
    Position,
    list[FluidRouteRequest],
    dict[str, tuple[str, ...]],
]:
    offshore_spec = min(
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
                anchor,
            ),
            float(value.get("position", {}).get("y", 0)),
            float(value.get("position", {}).get("x", 0)),
            int(value.get("direction", 0)),
        ),
    )
    offshore_position = Position.from_dict(offshore_spec.get("position"))
    offshore_direction = int(offshore_spec.get("direction", Direction.NORTH))
    offshore_action = workspace.add_build(
        "offshore-pump",
        offshore_position,
        offshore_direction,
        "water-source",
        "water-source",
    )
    offshore_entity = workspace.catalog.entities.get("offshore-pump")
    if offshore_entity is None:
        raise MissionStrategyRequired("the live catalog has no offshore-pump metadata")
    water_source, water_source_direction = infrastructure.entity_fluid_connection(
        offshore_entity,
        offshore_position,
        offshore_direction,
        "output",
        "nearest",
    )
    requests: list[FluidRouteRequest] = []
    for index, (output_item, _position, machine_action) in enumerate(
        machine_positions,
        start=1,
    ):
        port, _port_direction, target_clearance = machine_water_ports[machine_action]
        requests.append(
            FluidRouteRequest(
                id=f"water-{output_item}-{index:02d}",
                fluid="water",
                source=water_source,
                target=port,
                source_dependency=offshore_action,
                target_dependency=machine_action,
                block_id=f"water-{output_item}-{index:02d}",
                source_clearance=infrastructure.port_clearance(
                    water_source,
                    water_source_direction,
                ),
                target_clearance=target_clearance,
            )
        )
    water_escape = {
        _position_tile(position)
        for position in (
            water_source,
            *infrastructure.port_clearance(
                water_source,
                water_source_direction,
            ),
        )
    }
    try:
        pipe_actions, route_action_ids = compile_fluid_pipe_routes(
            requests,
            blocked_tiles=(
                workspace.blocked_world
                | workspace.occupied
                | workspace.belt_tiles
                | (water_tiles - water_escape)
                | _mission_zone_boundary_tiles(zone)
            ),
            underground_crossing_tiles=workspace.belt_tiles,
            owner_player=workspace.owner_player,
            idempotency_prefix=(f"{workspace.mission_id}:{workspace.stage_id}"),
            action_id_prefix="water-pipe",
            fluid_priority=("water",),
            compact_straight_runs=True,
        )
    except ValueError as exc:
        raise MissionStrategyRequired(str(exc)) from exc
    append_water_pipe_actions(workspace, pipe_actions, requests)
    return offshore_position, requests, route_action_ids


def append_water_pipe_actions(
    workspace: WaterBuildWorkspace,
    pipe_actions: tuple[PlanAction, ...],
    requests: list[FluidRouteRequest],
) -> None:
    for action in pipe_actions:
        position = Position.from_dict(action.payload.get("position"))
        tile = _position_tile(position)
        if tile in workspace.entity_at:
            existing_entity, existing_action = workspace.entity_at[tile]
            raise MissionStrategyRequired(
                f"water pipe {action.id} "
                f"({action.payload.get('entity')}) collides with "
                f"{existing_entity} {existing_action} at "
                f"{tile[0]},{tile[1]}; ports="
                + ",".join(
                    f"{request.id}:{_position_tile(request.source)}"
                    f"->{_position_tile(request.target)}"
                    for request in requests
                )
            )
        workspace.actions.append(action)
        entity = str(action.payload.get("entity", "pipe"))
        entity_spec = workspace.catalog.entities.get(entity)
        workspace.required[entity_spec.item if entity_spec is not None else entity] += 1
        workspace.previews.append(
            {
                "name": entity,
                "position": position.to_dict(),
                "direction": int(action.payload.get("direction", Direction.NORTH)),
                "role": "water-route",
                "block_id": str(action.payload.get("block_id", "")),
            }
        )
        workspace.entity_at[tile] = (entity, action.id)
        workspace.occupied.add(tile)


def connect_water_assembly_power(
    workspace: WaterBuildWorkspace,
    machine_positions: list[tuple[str, Position, str]],
    offshore_position: Position,
    context: dict[str, Any],
    zone: dict[str, Any],
    pole_name: str,
    infrastructure: ProductionInfrastructure,
    water_tiles: set[tuple[int, int]],
) -> Position:
    power_targets = [
        *((position, 1.0) for _, position, _ in machine_positions),
        (offshore_position, 0.5),
        *(
            (Position.from_dict(action.payload["position"]), 0.0)
            for action in workspace.actions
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
    infrastructure.add_power_network(
        power_targets,
        power_anchor,
        pole_name,
        workspace.blocked_world | water_tiles,
        workspace.occupied,
        workspace.belt_tiles,
        workspace.add_build,
    )
    outside = [
        action
        for action in workspace.actions
        if action.payload.get("position")
        and not _position_in_zone(
            Position.from_dict(action.payload["position"]),
            zone,
        )
    ]
    if outside:
        position = Position.from_dict(outside[0].payload["position"])
        raise MissionStrategyRequired(
            "water-fed assembly geometry leaves the approved zone at "
            f"{position.x:g},{position.y:g} ({outside[0].id})"
        )
    return power_anchor
