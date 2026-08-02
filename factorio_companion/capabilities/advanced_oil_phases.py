from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from factorio_companion.capabilities.fluid_building import FluidBuildWorkspace
from factorio_companion.capabilities.production_infrastructure import (
    ProductionInfrastructure,
)
from factorio_companion.capabilities.site_support import (
    append_managed_fluid_outputs,
    approved_surface_zone,
    area_for_previews,
    distance_squared,
    fanout_clearance,
    mission_zone_boundary_tiles,
    position_in_zone,
    position_tile,
    select_chest_name,
    select_pole_name,
    site_water_tiles,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.enums import RiskLevel
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.planning import (
    InputAllocation,
    PlanAction,
    PlanRevision,
    VerificationSpec,
    VerificationTarget,
)
from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.contracts.models.topology import PlanSketch
from factorio_companion.contracts.models.world import (
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
)
from factorio_companion.geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
)
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.planning.packages import make_work_packages


@dataclass
class AdvancedOilContext:
    mission: MissionState
    stage: MissionStage
    snapshot: WorldSnapshot
    catalog: PrototypeCatalog
    infrastructure: ProductionInfrastructure
    recipes: dict[str, Any]
    refinery_machine: Any
    chemical_machine: Any
    engine_recipe: Any
    engine_machine: Any
    engine_product: Any
    requested_outputs: dict[str, float]
    engine_rate: float
    engine_count: int
    item_requirements: dict[str, float]
    allocations: tuple[InputAllocation, ...]
    site_context: dict[str, Any]
    zone: dict[str, Any]
    chest_name: str
    pole_name: str
    inserter_name: str
    blocked_world: set[tuple[int, int]]
    endpoint_tiles: set[tuple[int, int]]
    crude_points: list[Position]
    water_tiles: set[tuple[int, int]]
    anchor: Position
    workspace: FluidBuildWorkspace
    output_contracts: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class AdvancedOilMachinery:
    refinery_position: Position
    refinery_action: str
    refinery_ports: dict[str, tuple[Position, int]]
    process_specs: tuple[tuple[str, Any, Position, str], ...]
    process_actions: dict[str, str]
    process_ports: dict[tuple[str, str], tuple[Position, int]]
    engine_positions: tuple[tuple[Position, str], ...]
    engine_fluid_ports: tuple[tuple[Position, int, tuple[Position, ...]], ...]
    solid_targets: dict[str, list[Position]]


@dataclass(frozen=True)
class AdvancedProcesses:
    refinery_position: Position
    refinery_action: str
    refinery_ports: dict[str, tuple[Position, int]]
    process_specs: tuple[tuple[str, Any, Position, str], ...]
    process_actions: dict[str, str]
    process_ports: dict[tuple[str, str], tuple[Position, int]]
    solid_outputs: tuple[tuple[str, Position, str], ...]


@dataclass(frozen=True)
class AdvancedOilSources:
    pumpjack_positions: tuple[Position, ...]
    pumpjack_actions: tuple[str, ...]
    offshore_position: Position
    offshore_action: str
    water_source: tuple[Position, int]
    fluid_requests: tuple[FluidRouteRequest, ...]


@dataclass(frozen=True)
class AdvancedOilRouting:
    used_inputs: tuple[InputEndpoint, ...]
    route_action_ids: dict[str, tuple[str, ...]]
    fluid_output_contracts: tuple[dict[str, Any], ...]
    fluid_requests: tuple[FluidRouteRequest, ...]


def prepare_advanced_oil_context(
    mission: MissionState,
    stage: MissionStage,
    snapshot: WorldSnapshot,
    catalog: PrototypeCatalog,
    infrastructure: ProductionInfrastructure,
    recipe_names: tuple[str, ...],
    requested_outputs: dict[str, float],
    capabilities: CapabilitySnapshot,
) -> AdvancedOilContext:
    recipes = {name: catalog.recipes[name] for name in recipe_names}
    refinery_machine = infrastructure.machine("oil-refinery")
    chemical_machine = infrastructure.machine("chemical-plant")
    engine_recipe = recipes["electric-engine-unit"]
    engine_machine = catalog.machine_for_category(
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
    engine_rate = requested_outputs["electric-engine-unit"]
    engine_capacity = (
        engine_product.amount
        * engine_machine.crafting_speed
        * 60
        / engine_recipe.energy
    )
    engine_count = max(1, math.ceil(engine_rate / engine_capacity))
    item_requirements = {
        ingredient.name: (engine_rate * ingredient.amount / engine_product.amount)
        for ingredient in engine_recipe.ingredients
        if ingredient.type == "item"
    }
    allocations = ProceduralPlanner.allocate_inputs(
        infrastructure.endpoints(),
        item_requirements,
    )
    context = snapshot.site_context or {}
    zone = approved_surface_zone(mission, "nauvis")
    chest_name = select_chest_name(capabilities)
    pole_name = select_pole_name(capabilities)
    inserter_name = (
        "fast-inserter" if "fast-inserter" in capabilities.entities else "inserter"
    )
    if not chest_name or not pole_name:
        raise MissionStrategyRequired(
            "advanced oil requires a currently placeable chest and pole"
        )
    blocked_world = _advanced_blocked_tiles(context)
    endpoint_tiles = {
        position_tile(endpoint.position) for endpoint in infrastructure.endpoints()
    }
    crude_points = [
        Position.from_dict(value.get("position"))
        for value in context.get("resource_samples_by_name", {}).get(
            "crude-oil",
            [],
        )
        if position_in_zone(Position.from_dict(value.get("position")), zone)
    ]
    resource_tiles = {position_tile(position) for position in crude_points}
    water_tiles = site_water_tiles(context)
    leased = [
        endpoint
        for endpoint in infrastructure.endpoints()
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
            if position_in_zone(
                Position.from_dict(value.get("position")),
                zone,
            )
        ),
    ]
    preferred = Position(
        sum(value.x for value in preferred_points) / len(preferred_points),
        sum(value.y for value in preferred_points) / len(preferred_points),
    )
    anchor = infrastructure.component_anchor(
        blocked_world | endpoint_tiles | resource_tiles | water_tiles,
        width=max(112, engine_count * 8 + 72),
        height=104,
        preferred=preferred,
    )
    workspace = FluidBuildWorkspace(
        mission.spec.owner_player,
        mission.spec.id,
        stage.id,
        blocked_world,
        catalog=catalog,
        normalize_positions=True,
        include_role=True,
        collision_label="advanced-oil",
        underground_label="advanced-oil layout",
        blocked_label="existing structure blocks advanced oil",
    )
    return AdvancedOilContext(
        mission,
        stage,
        snapshot,
        catalog,
        infrastructure,
        recipes,
        refinery_machine,
        chemical_machine,
        engine_recipe,
        engine_machine,
        engine_product,
        requested_outputs,
        engine_rate,
        engine_count,
        item_requirements,
        allocations,
        context,
        zone,
        chest_name,
        pole_name,
        inserter_name,
        blocked_world,
        endpoint_tiles,
        crude_points,
        water_tiles,
        anchor,
        workspace,
    )


def _advanced_blocked_tiles(context: dict[str, Any]) -> set[tuple[int, int]]:
    blocked: set[tuple[int, int]] = set()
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
        tile_x, tile_y = position_tile(Position.from_dict(value.get("position")))
        radius = 2 if str(value.get("type", "")) in wide_types else 0
        blocked.update(
            (x, y)
            for x in range(tile_x - radius, tile_x + radius + 1)
            for y in range(tile_y - radius, tile_y + radius + 1)
        )
    blocked.update(
        position_tile(Position.from_dict(value.get("position")))
        for value in context.get("power_poles", [])
    )
    return blocked


def emit_advanced_oil_machinery(
    ctx: AdvancedOilContext,
) -> AdvancedOilMachinery:
    processes = emit_advanced_processes(ctx)
    return emit_electric_engine_bank(ctx, processes)


def emit_advanced_processes(ctx: AdvancedOilContext) -> AdvancedProcesses:
    refinery_position = ctx.anchor.offset(8, -18)
    crude_center = Position(
        sum(value.x for value in ctx.crude_points) / len(ctx.crude_points),
        sum(value.y for value in ctx.crude_points) / len(ctx.crude_points),
    )
    refinery_direction = ctx.infrastructure.refinery_direction(
        ctx.refinery_machine,
        ctx.recipes["advanced-oil-processing"],
        Position(
            crude_center.x - refinery_position.x,
            crude_center.y - refinery_position.y,
        ),
    )
    refinery_action = ctx.workspace.add_build(
        "oil-refinery",
        refinery_position,
        refinery_direction,
        "advanced-oil-processing",
        "advanced-refinery",
        recipe="advanced-oil-processing",
    )
    ctx.workspace.reserve_footprint(refinery_position, 2)
    refinery_ports = {
        fluid: ctx.infrastructure.recipe_fluid_connection(
            ctx.refinery_machine,
            ctx.recipes["advanced-oil-processing"],
            fluid,
            refinery_position,
            production_type=production_type,
            prefer=preference,
            direction=refinery_direction,
        )
        for fluid, production_type, preference in (
            ("crude-oil", "input", "west"),
            ("water", "input", "west"),
            ("heavy-oil", "output", "east"),
            ("light-oil", "output", "east"),
            ("petroleum-gas", "output", "east"),
        )
    }
    process_specs = (
        (
            "lubricant",
            ctx.recipes["lubricant"],
            ctx.anchor.offset(32, -30),
            "heavy-oil",
        ),
        (
            "solid-fuel-light",
            ctx.recipes["solid-fuel-from-light-oil"],
            ctx.anchor.offset(32, -8),
            "light-oil",
        ),
        (
            "solid-fuel-gas",
            ctx.recipes["solid-fuel-from-petroleum-gas"],
            ctx.anchor.offset(32, 14),
            "petroleum-gas",
        ),
    )
    process_actions: dict[str, str] = {}
    process_ports: dict[tuple[str, str], tuple[Position, int]] = {}
    solid_outputs: list[tuple[str, Position, str]] = []
    for block_id, recipe, position, input_fluid in process_specs:
        machine_action = ctx.workspace.add_build(
            "chemical-plant",
            position,
            Direction.NORTH,
            f"recipe:{recipe.name}",
            block_id,
            recipe=recipe.name,
        )
        ctx.workspace.reserve_footprint(position, 1)
        process_actions[block_id] = machine_action
        process_ports[(block_id, input_fluid)] = (
            ctx.infrastructure.recipe_fluid_connection(
                ctx.chemical_machine,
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
                ctx.infrastructure.recipe_fluid_connection(
                    ctx.chemical_machine,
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
            output_inserter = ctx.workspace.add_build(
                ctx.inserter_name,
                position.offset(0, 2),
                Direction.NORTH,
                "output:solid-fuel",
                block_id,
                depends_on=(machine_action,),
            )
            chest_position = position.offset(0, 3)
            chest_action = ctx.workspace.add_build(
                ctx.chest_name,
                chest_position,
                Direction.NORTH,
                "buffer:solid-fuel",
                block_id,
                depends_on=(output_inserter,),
            )
            solid_outputs.append((block_id, chest_position, chest_action))
    return AdvancedProcesses(
        refinery_position,
        refinery_action,
        refinery_ports,
        process_specs,
        process_actions,
        process_ports,
        tuple(solid_outputs),
    )


def emit_electric_engine_bank(
    ctx: AdvancedOilContext,
    processes: AdvancedProcesses,
) -> AdvancedOilMachinery:
    engine_positions: list[tuple[Position, str]] = []
    for index in range(ctx.engine_count):
        position = ctx.anchor.offset(58 + index * 8, 28)
        block_id = f"electric-engine-{index + 1:02d}"
        machine_action = ctx.workspace.add_build(
            ctx.engine_machine.name,
            position,
            Direction.EAST,
            "recipe:electric-engine-unit",
            block_id,
            recipe="electric-engine-unit",
        )
        ctx.workspace.reserve_footprint(position, 1)
        engine_positions.append((position, machine_action))
        output_inserter = ctx.workspace.add_build(
            ctx.inserter_name,
            position.offset(0, 2),
            Direction.NORTH,
            "output:electric-engine-unit",
            block_id,
            depends_on=(machine_action,),
        )
        chest_position = position.offset(0, 3)
        chest_action = ctx.workspace.add_build(
            ctx.chest_name,
            chest_position,
            Direction.NORTH,
            "buffer:electric-engine-unit",
            block_id,
            depends_on=(output_inserter,),
        )
        _register_advanced_output(
            ctx,
            "electric-engine-unit",
            index + 1,
            ctx.engine_rate / ctx.engine_count,
            chest_position,
            block_id,
            chest_action,
        )
    engine_fluid_ports = tuple(
        _engine_lubricant_port(ctx, position) for position, _ in engine_positions
    )
    for index, (block_id, position, chest_action) in enumerate(
        processes.solid_outputs,
        start=1,
    ):
        _register_advanced_output(
            ctx,
            "solid-fuel",
            index,
            ctx.requested_outputs["solid-fuel"] / len(processes.solid_outputs),
            position,
            block_id,
            chest_action,
        )
    solid_targets = emit_engine_solid_inputs(
        ctx,
        tuple(engine_positions),
        engine_fluid_ports,
    )
    return AdvancedOilMachinery(
        processes.refinery_position,
        processes.refinery_action,
        processes.refinery_ports,
        processes.process_specs,
        processes.process_actions,
        processes.process_ports,
        tuple(engine_positions),
        engine_fluid_ports,
        solid_targets,
    )


def _register_advanced_output(
    ctx: AdvancedOilContext,
    item: str,
    index: int,
    declared_rate: float,
    position: Position,
    block_id: str,
    dependency: str,
) -> None:
    endpoint_id = (
        f"fc-mission-input-{ctx.mission.spec.id}-{ctx.stage.id}-{item}-{index:02d}"
    )
    register_id = f"register-{item}-{index:02d}"
    description = (
        "Register electric-engine-unit production output."
        if item == "electric-engine-unit"
        else "Register solid-fuel production output."
    )
    ctx.workspace.actions.append(
        PlanAction(
            register_id,
            "register_input",
            description,
            {
                "endpoint_id": endpoint_id,
                "entity": ctx.chest_name,
                "item": item,
                "rate_per_minute": declared_rate,
                "position": position.to_dict(),
                "owner_player": ctx.mission.spec.owner_player,
                "block_id": block_id,
            },
            depends_on=(dependency,),
            idempotency_key=(f"{ctx.mission.spec.id}:{ctx.stage.id}:{register_id}"),
        )
    )
    ctx.output_contracts.append(
        {
            "endpoint_id": endpoint_id,
            "item": item,
            "rate_per_minute": declared_rate,
            "position": position.to_dict(),
        }
    )


def _engine_lubricant_port(
    ctx: AdvancedOilContext,
    position: Position,
) -> tuple[Position, int, tuple[Position, ...]]:
    port, direction = ctx.infrastructure.recipe_fluid_connection(
        ctx.engine_machine,
        ctx.engine_recipe,
        "lubricant",
        position,
        production_type="input",
        prefer="east",
        direction=Direction.EAST,
    )
    return port, direction, fanout_clearance(port, direction, -3)


def emit_engine_solid_inputs(
    ctx: AdvancedOilContext,
    engine_positions: tuple[tuple[Position, str], ...],
    engine_fluid_ports: tuple[tuple[Position, int, tuple[Position, ...]], ...],
) -> dict[str, list[Position]]:
    ordered_items = sorted(
        ctx.item_requirements,
        key=lambda item: (-ctx.item_requirements[item], item),
    )
    targets: dict[str, list[Position]] = {}
    first_x = min(math.floor(position.x) for position, _ in engine_positions)
    last_x = max(math.floor(position.x) for position, _ in engine_positions)
    for item_index, item in enumerate(ordered_items):
        belt_y = math.floor(engine_positions[0][0].y) - (3 + item_index)
        local_actions: dict[int, str] = {}
        targets[item] = []
        crossing_x = {
            tile_x
            for port, _, clearance in engine_fluid_ports
            for fluid_position in (port, *clearance)
            for tile_x, tile_y in (position_tile(fluid_position),)
            if tile_y == belt_y and first_x - 11 <= tile_x <= last_x + 2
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
            local_actions[x] = ctx.workspace.add_build(
                ("underground-belt" if belt_to_ground_type else "transport-belt"),
                belt_position,
                Direction.EAST,
                f"input:{item}",
                f"electric-engine-input-{item}",
                belt_to_ground_type=belt_to_ground_type,
            )
            if not belt_to_ground_type:
                targets[item].append(belt_position)
        for position, machine_action in engine_positions:
            offset = -1 if item_index == 0 else 1
            x = math.floor(position.x) + offset
            ctx.workspace.add_build(
                (ctx.inserter_name if item_index == 0 else "long-handed-inserter"),
                Position(x + 0.5, math.floor(position.y) - 1.5),
                Direction.NORTH,
                f"feed:{item}",
                f"electric-engine-input-{item}",
                depends_on=(machine_action, local_actions[x]),
            )
    return targets


def emit_advanced_oil_sources(
    ctx: AdvancedOilContext,
    machinery: AdvancedOilMachinery,
) -> AdvancedOilSources:
    pumpjack_positions = ctx.infrastructure.select_crude_wells(
        ctx.crude_points,
        2,
        (ctx.blocked_world | ctx.workspace.occupied | ctx.workspace.belt_tiles),
        reference=machinery.refinery_position,
    )
    pumpjack_spec = ctx.catalog.entities["pumpjack"]
    pumpjack_actions: list[str] = []
    pumpjack_ports: list[tuple[Position, int]] = []
    for index, position in enumerate(pumpjack_positions, start=1):
        action_id = ctx.workspace.add_build(
            "pumpjack",
            position,
            Direction.NORTH,
            "extract:crude-oil",
            f"advanced-crude-{index:02d}",
        )
        ctx.workspace.reserve_footprint(position, 1)
        pumpjack_actions.append(action_id)
        pumpjack_ports.append(
            ctx.infrastructure.entity_fluid_connection(
                pumpjack_spec,
                position,
                Direction.NORTH,
                "output",
                "nearest",
            )
        )
    offshore_position, offshore_direction = _select_offshore_source(
        ctx,
        machinery,
    )
    offshore_action = ctx.workspace.add_build(
        "offshore-pump",
        offshore_position,
        offshore_direction,
        "extract:water",
        "advanced-water",
    )
    water_source = ctx.infrastructure.entity_fluid_connection(
        ctx.catalog.entities["offshore-pump"],
        offshore_position,
        offshore_direction,
        "output",
        "nearest",
    )
    fluid_requests = _advanced_fluid_requests(
        ctx,
        machinery,
        tuple(pumpjack_ports),
        tuple(pumpjack_actions),
        offshore_action,
        water_source,
    )
    return AdvancedOilSources(
        tuple(pumpjack_positions),
        tuple(pumpjack_actions),
        offshore_position,
        offshore_action,
        water_source,
        fluid_requests,
    )


def _select_offshore_source(
    ctx: AdvancedOilContext,
    machinery: AdvancedOilMachinery,
) -> tuple[Position, int]:
    offshore_spec = ctx.catalog.entities["offshore-pump"]
    water_target = machinery.refinery_ports["water"][0]

    def offshore_score(value: dict[str, Any]) -> tuple[Any, ...]:
        position = Position.from_dict(value.get("position"))
        direction = int(value.get("direction", Direction.NORTH))
        port, _ = ctx.infrastructure.entity_fluid_connection(
            offshore_spec,
            position,
            direction,
            "output",
            "nearest",
        )
        return (
            distance_squared(port, water_target),
            position.y,
            position.x,
            direction,
        )

    placement = min(
        (
            value
            for value in ctx.site_context.get("offshore_pump_placements", [])
            if position_in_zone(
                Position.from_dict(value.get("position")),
                ctx.zone,
            )
        ),
        key=offshore_score,
    )
    return (
        Position.from_dict(placement.get("position")),
        int(placement.get("direction", Direction.NORTH)),
    )


def _advanced_fluid_requests(
    ctx: AdvancedOilContext,
    machinery: AdvancedOilMachinery,
    pumpjack_ports: tuple[tuple[Position, int], ...],
    pumpjack_actions: tuple[str, ...],
    offshore_action: str,
    water_source: tuple[Position, int],
) -> tuple[FluidRouteRequest, ...]:
    requests: list[FluidRouteRequest] = []
    crude_target, crude_target_direction = machinery.refinery_ports["crude-oil"]
    for index, ((port, port_direction), action_id) in enumerate(
        zip(pumpjack_ports, pumpjack_actions, strict=False),
        start=1,
    ):
        requests.append(
            FluidRouteRequest(
                id=f"advanced-crude-{index:02d}",
                fluid="crude-oil",
                source=port,
                target=crude_target,
                source_dependency=action_id,
                target_dependency=machinery.refinery_action,
                block_id=f"advanced-crude-{index:02d}",
                source_clearance=ctx.infrastructure.port_clearance(
                    port,
                    port_direction,
                ),
                target_clearance=ctx.infrastructure.port_clearance(
                    crude_target,
                    crude_target_direction,
                ),
            )
        )
    water_target, water_target_direction = machinery.refinery_ports["water"]
    requests.append(
        FluidRouteRequest(
            id="advanced-water-refinery",
            fluid="water",
            source=water_source[0],
            target=water_target,
            source_dependency=offshore_action,
            target_dependency=machinery.refinery_action,
            block_id="advanced-water",
            source_clearance=ctx.infrastructure.port_clearance(
                water_source[0],
                water_source[1],
            ),
            target_clearance=ctx.infrastructure.port_clearance(
                water_target,
                water_target_direction,
            ),
        )
    )
    for fluid, block_id in (
        ("heavy-oil", "lubricant"),
        ("light-oil", "solid-fuel-light"),
        ("petroleum-gas", "solid-fuel-gas"),
    ):
        source, source_direction = machinery.refinery_ports[fluid]
        target, target_direction = machinery.process_ports[(block_id, fluid)]
        requests.append(
            FluidRouteRequest(
                id=f"advanced-{fluid}",
                fluid=fluid,
                source=source,
                target=target,
                source_dependency=machinery.refinery_action,
                target_dependency=machinery.process_actions[block_id],
                block_id=f"advanced-{fluid}",
                source_clearance=ctx.infrastructure.port_clearance(
                    source,
                    source_direction,
                ),
                target_clearance=fanout_clearance(
                    target,
                    target_direction,
                    3,
                ),
            )
        )
    lubricant_source, lubricant_direction = machinery.process_ports[
        ("lubricant", "lubricant")
    ]
    for index, (
        (_, machine_action),
        (target, _target_direction, target_clearance),
    ) in enumerate(
        zip(
            machinery.engine_positions,
            machinery.engine_fluid_ports,
            strict=True,
        ),
        start=1,
    ):
        requests.append(
            FluidRouteRequest(
                id=f"lubricant-engine-{index:02d}",
                fluid="lubricant",
                source=lubricant_source,
                target=target,
                source_dependency=machinery.process_actions["lubricant"],
                target_dependency=machine_action,
                block_id="lubricant-engine-trunk",
                source_clearance=ctx.infrastructure.port_clearance(
                    lubricant_source,
                    lubricant_direction,
                ),
                target_clearance=target_clearance,
            )
        )
    return tuple(requests)


def route_advanced_oil_networks(
    ctx: AdvancedOilContext,
    machinery: AdvancedOilMachinery,
    sources: AdvancedOilSources,
) -> AdvancedOilRouting:
    fluid_reserved = {
        position_tile(position)
        for request in sources.fluid_requests
        for position in (
            request.source,
            request.target,
            *request.source_clearance,
            *request.target_clearance,
        )
    }
    used_inputs = ctx.infrastructure.route_registered_items(
        ctx.item_requirements,
        ctx.allocations,
        machinery.solid_targets,
        (ctx.blocked_world | ctx.endpoint_tiles | ctx.water_tiles | fluid_reserved),
        ctx.workspace.occupied,
        ctx.workspace.belt_tiles,
        ctx.workspace.add_build,
        ctx.inserter_name,
    )
    water_escape = _water_escape_tiles(sources.water_source[0])
    pipe_actions, route_action_ids = _select_advanced_pipe_routes(
        ctx,
        sources.fluid_requests,
        water_escape,
    )
    _append_advanced_pipe_actions(ctx, pipe_actions)
    fluid_output_contracts = append_managed_fluid_outputs(
        ctx.workspace.actions,
        _advanced_fluid_output_rates(ctx),
        ctx.mission,
        ctx.stage,
    )
    return AdvancedOilRouting(
        tuple(used_inputs),
        route_action_ids,
        tuple(fluid_output_contracts),
        sources.fluid_requests,
    )


def _water_escape_tiles(source: Position) -> set[tuple[int, int]]:
    tile_x, tile_y = position_tile(source)
    return {
        (tile_x + offset_x, tile_y + offset_y)
        for offset_x, offset_y in (
            (0, 0),
            (1, 0),
            (-1, 0),
            (0, 1),
            (0, -1),
        )
    }


def _select_advanced_pipe_routes(
    ctx: AdvancedOilContext,
    requests: tuple[FluidRouteRequest, ...],
    water_escape: set[tuple[int, int]],
) -> tuple[list[PlanAction], dict[str, tuple[str, ...]]]:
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
    candidates: list[
        tuple[int, tuple[str, ...], list[PlanAction], dict[str, tuple[str, ...]]]
    ] = []
    errors: list[str] = []
    zone_boundary = mission_zone_boundary_tiles(ctx.zone)
    for priority in priorities:
        try:
            pipe_actions, route_action_ids = compile_fluid_pipe_routes(
                requests,
                blocked_tiles=(
                    ctx.blocked_world
                    | ctx.workspace.occupied
                    | ctx.workspace.belt_tiles
                    | (ctx.water_tiles - water_escape)
                    | zone_boundary
                ),
                underground_crossing_tiles=ctx.workspace.belt_tiles,
                owner_player=ctx.mission.spec.owner_player,
                idempotency_prefix=(f"{ctx.mission.spec.id}:{ctx.stage.id}"),
                action_id_prefix="advanced-pipe",
                fluid_priority=priority,
                compact_straight_runs=True,
            )
            candidates.append(
                (
                    len(pipe_actions),
                    priority,
                    pipe_actions,
                    route_action_ids,
                )
            )
        except ValueError as exc:
            errors.append(f"{','.join(priority)}: {exc}")
    if not candidates:
        raise MissionStrategyRequired(
            "advanced-oil fluid routing failed: " + " | ".join(errors)
        )
    _, _, pipe_actions, route_action_ids = min(
        candidates,
        key=lambda value: (value[0], value[1]),
    )
    return pipe_actions, route_action_ids


def _append_advanced_pipe_actions(
    ctx: AdvancedOilContext,
    pipe_actions: list[PlanAction],
) -> None:
    for action in pipe_actions:
        ctx.workspace.actions.append(action)
        position = Position.from_dict(action.payload["position"])
        entity_name = str(action.payload["entity"])
        ctx.workspace.occupied.add(position_tile(position))
        entity_spec = ctx.catalog.entities.get(entity_name)
        item_name = entity_spec.item if entity_spec is not None else entity_name
        ctx.workspace.required[item_name] += 1
        ctx.workspace.previews.append(
            {
                "name": entity_name,
                "position": position.to_dict(),
                "direction": int(action.payload["direction"]),
                "role": f"fluid:{action.payload['fluid']}",
                "block_id": str(action.payload.get("block_id", "")),
            }
        )


def _advanced_fluid_output_rates(
    ctx: AdvancedOilContext,
) -> dict[str, float]:
    advanced_recipe = ctx.recipes["advanced-oil-processing"]
    lubricant_amount = next(
        ingredient.amount
        for ingredient in ctx.engine_recipe.ingredients
        if ingredient.name == "lubricant"
    )
    return {
        **{
            product.name: (
                product.amount
                * ctx.refinery_machine.crafting_speed
                * 60
                / advanced_recipe.energy
            )
            for product in advanced_recipe.products
            if product.type == "fluid"
            and product.name
            in {
                "heavy-oil",
                "light-oil",
                "petroleum-gas",
            }
        },
        "lubricant": (ctx.engine_rate * lubricant_amount / ctx.engine_product.amount),
    }


def power_and_validate_advanced_oil(
    ctx: AdvancedOilContext,
    machinery: AdvancedOilMachinery,
    sources: AdvancedOilSources,
) -> Position:
    power_targets = [
        (machinery.refinery_position, 2.0),
        *((position, 1.0) for _, _, position, _ in machinery.process_specs),
        *((position, 1.0) for position, _ in machinery.engine_positions),
        *((position, 1.0) for position in sources.pumpjack_positions),
        (sources.offshore_position, 0.5),
        *(
            (Position.from_dict(action.payload["position"]), 0.0)
            for action in ctx.workspace.actions
            if action.type == "build"
            and str(action.payload.get("entity", "")).endswith("inserter")
        ),
    ]
    power_anchor = min(
        (
            Position.from_dict(value.get("position"))
            for value in ctx.site_context.get("power_poles", [])
            if position_in_zone(
                Position.from_dict(value.get("position")),
                ctx.zone,
            )
        ),
        key=lambda value: (
            min(distance_squared(value, target) for target, _ in power_targets),
            value.y,
            value.x,
        ),
    )
    ctx.infrastructure.add_power_network(
        power_targets,
        power_anchor,
        ctx.pole_name,
        ctx.blocked_world | ctx.water_tiles,
        ctx.workspace.occupied,
        ctx.workspace.belt_tiles,
        ctx.workspace.add_build,
    )
    outside = [
        action
        for action in ctx.workspace.actions
        if action.payload.get("position")
        and not position_in_zone(
            Position.from_dict(action.payload["position"]),
            ctx.zone,
        )
    ]
    if outside:
        position = Position.from_dict(outside[0].payload["position"])
        raise MissionStrategyRequired(
            "advanced-oil geometry leaves the approved zone at "
            f"{position.x:g},{position.y:g} ({outside[0].id})"
        )
    return power_anchor


def assemble_advanced_oil_plan(
    ctx: AdvancedOilContext,
    sketch: PlanSketch,
    planner_id: str,
    machinery: AdvancedOilMachinery,
    routing: AdvancedOilRouting,
    power_anchor: Position,
) -> PlanRevision:
    targets = tuple(
        VerificationTarget(item, rate, rate * 0.9, "final")
        for item, rate in ctx.requested_outputs.items()
    )
    verification = VerificationSpec(
        targets[0].item,
        targets[0].target_rate_per_minute,
        targets[0].minimum_rate_per_minute,
        targets=targets,
        domain="advanced-oil-components-outputs",
        contracts={
            "endpoints": ctx.output_contracts,
            "fluid_endpoints": list(routing.fluid_output_contracts),
            "fluid_routes": [
                {
                    "id": request.id,
                    "fluid": request.fluid,
                    "action_ids": list(routing.route_action_ids.get(request.id, ())),
                }
                for request in sorted(
                    routing.fluid_requests,
                    key=lambda value: value.id,
                )
            ],
        },
    )
    packages = make_work_packages(
        ctx.workspace.actions,
        ctx.catalog,
        power_anchor,
        package_count=2,
    )
    power_kw = (
        ctx.refinery_machine.energy_usage_kw
        + len(machinery.process_specs) * ctx.chemical_machine.energy_usage_kw
        + ctx.engine_count * ctx.engine_machine.energy_usage_kw
        + 2 * 90
        + 30
    )
    quote = {
        "materials": dict(ctx.workspace.required),
        "power_kw": power_kw,
        "area_tiles": area_for_previews(ctx.workspace.previews),
    }
    goal = GoalSpec(
        id=f"{ctx.mission.spec.id}-{ctx.stage.id}-goal",
        text=ctx.stage.objective,
        title=ctx.stage.objective,
        player_index=ctx.mission.spec.owner_player,
        force=ctx.mission.spec.force,
        surface="nauvis",
    )
    return PlanRevision(
        plan_id=f"fc-plan-{ctx.mission.spec.id}-{ctx.stage.id}",
        revision=1,
        goal=goal,
        title=ctx.stage.objective,
        summary=(
            "Balanced advanced-oil processing with dedicated heavy, light, "
            "petroleum, lubricant, crude, and water networks."
        ),
        actions=tuple(ctx.workspace.actions),
        entity_previews=tuple(ctx.workspace.previews),
        required_items=dict(ctx.workspace.required),
        acceptance_criteria=(
            "Every executable recipe is currently unlocked.",
            "Refinery outputs are consumed by dedicated approved processes.",
            "Electric engines and solid fuel reach their measured minimums.",
        ),
        risk=RiskAssessment(RiskLevel.LOW),
        anchor=ctx.anchor,
        expected_metrics={
            **ctx.requested_outputs,
            "crude-oil": 1200.0,
            "water": 600.0,
            "estimated_power_kw": power_kw,
        },
        planner_version=planner_id,
        input_endpoints=routing.used_inputs,
        input_allocations=ctx.allocations,
        work_packages=tuple(packages),
        verification=verification,
        revision_schema=6,
        mission_id=ctx.mission.spec.id,
        mission_stage_id=ctx.stage.id,
        mission_envelope_hash=ctx.mission.envelope.envelope_hash,
        mission_quote=quote,
    )
