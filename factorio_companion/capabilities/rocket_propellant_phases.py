from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from factorio_companion.capabilities.fluid_building import FluidBuildWorkspace
from factorio_companion.capabilities.production_infrastructure import (
    ProductionInfrastructure,
)
from factorio_companion.capabilities.site_support import (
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
    PlanAction,
    PlanRevision,
    VerificationSpec,
    VerificationTarget,
)
from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.contracts.models.topology import PlanSketch
from factorio_companion.contracts.models.world import GoalSpec, RiskAssessment
from factorio_companion.geometry.fluid_isolation import (
    compile_isolated_fluid_routes,
)
from factorio_companion.geometry.fluid_routing import FluidRouteRequest
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.packages import make_work_packages


@dataclass
class RocketPropellantContext:
    mission: MissionState
    stage: MissionStage
    snapshot: WorldSnapshot
    catalog: PrototypeCatalog
    infrastructure: ProductionInfrastructure
    recipes: dict[str, Any]
    refinery_machine: Any
    chemical_machine: Any
    rocket_recipe: Any
    rocket_machine: Any
    rocket_product: Any
    target_rate: float
    rocket_count: int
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
class PropellantMachinery:
    refinery_positions: tuple[Position, ...]
    refinery_actions: tuple[str, ...]
    refinery_ports: dict[str, tuple[tuple[Position, int], ...]]
    process_specs: tuple[tuple[str, Any, Position, str], ...]
    process_actions: dict[str, str]
    process_ports: dict[str, tuple[Position, int]]
    rocket_positions: tuple[tuple[Position, str], ...]


@dataclass(frozen=True)
class PropellantSources:
    pumpjack_positions: tuple[Position, ...]
    offshore_position: Position
    water_source: tuple[Position, int]
    fluid_requests: tuple[FluidRouteRequest, ...]


@dataclass(frozen=True)
class PropellantRouting:
    route_action_ids: dict[str, tuple[str, ...]]
    fluid_requests: tuple[FluidRouteRequest, ...]


def prepare_rocket_propellant_context(
    mission: MissionState,
    stage: MissionStage,
    snapshot: WorldSnapshot,
    catalog: PrototypeCatalog,
    infrastructure: ProductionInfrastructure,
    recipe_names: tuple[str, ...],
    capabilities: CapabilitySnapshot,
) -> RocketPropellantContext:
    recipes = {name: catalog.recipes[name] for name in recipe_names}
    refinery_machine = infrastructure.machine("oil-refinery")
    chemical_machine = infrastructure.machine("chemical-plant")
    rocket_recipe = recipes["rocket-fuel"]
    rocket_machine = catalog.machine_for_category(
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
        (stage.verification.get("output_rates") or {"rocket-fuel": 10.0}).get(
            "rocket-fuel",
            10.0,
        )
    )
    rocket_capacity = (
        rocket_product.amount
        * rocket_machine.crafting_speed
        * 60
        / rocket_recipe.energy
    )
    rocket_count = max(1, math.ceil(target_rate / rocket_capacity))
    site_context = snapshot.site_context or {}
    zone = approved_surface_zone(mission, "nauvis")
    chest_name = select_chest_name(capabilities)
    pole_name = select_pole_name(capabilities)
    inserter_name = (
        "fast-inserter" if "fast-inserter" in capabilities.entities else "inserter"
    )
    if not chest_name or not pole_name:
        raise MissionStrategyRequired(
            "rocket propellant requires a currently placeable chest and pole"
        )
    blocked_world = _propellant_blocked_tiles(site_context)
    endpoint_tiles = {
        position_tile(endpoint.position) for endpoint in infrastructure.endpoints()
    }
    crude_points = [
        Position.from_dict(value.get("position"))
        for value in site_context.get("resource_samples_by_name", {}).get(
            "crude-oil",
            [],
        )
        if position_in_zone(Position.from_dict(value.get("position")), zone)
    ]
    resource_tiles = {position_tile(position) for position in crude_points}
    water_tiles = site_water_tiles(site_context)
    preferred_points = [
        *crude_points,
        *(
            Position.from_dict(value.get("position"))
            for value in site_context.get("offshore_pump_placements", [])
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
        width=max(176, rocket_count * 8 + 136),
        height=176,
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
        collision_label="rocket-propellant",
        blocked_label="existing structure blocks rocket propellant",
    )
    return RocketPropellantContext(
        mission,
        stage,
        snapshot,
        catalog,
        infrastructure,
        recipes,
        refinery_machine,
        chemical_machine,
        rocket_recipe,
        rocket_machine,
        rocket_product,
        target_rate,
        rocket_count,
        site_context,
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


def _propellant_blocked_tiles(
    context: dict[str, Any],
) -> set[tuple[int, int]]:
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


def emit_propellant_machinery(
    ctx: RocketPropellantContext,
) -> PropellantMachinery:
    refinery_positions = (
        ctx.anchor.offset(8, -34),
        ctx.anchor.offset(8, 22),
    )
    refinery_actions, refinery_ports = _emit_propellant_refineries(
        ctx,
        refinery_positions,
    )
    process_specs, process_actions, process_ports = _emit_propellant_processes(
        ctx,
        refinery_positions,
        refinery_ports,
    )
    rocket_positions = _emit_rocket_fuel_bank(ctx)
    _emit_solid_fuel_collection(
        ctx,
        process_specs,
        process_actions,
        rocket_positions,
    )
    return PropellantMachinery(
        refinery_positions,
        refinery_actions,
        refinery_ports,
        process_specs,
        process_actions,
        process_ports,
        rocket_positions,
    )


def _emit_propellant_refineries(
    ctx: RocketPropellantContext,
    positions: tuple[Position, ...],
) -> tuple[
    tuple[str, ...],
    dict[str, tuple[tuple[Position, int], ...]],
]:
    actions: list[str] = []
    ports: dict[str, list[tuple[Position, int]]] = {
        name: []
        for name in (
            "crude-oil",
            "water",
            "heavy-oil",
            "light-oil",
            "petroleum-gas",
        )
    }
    for index, position in enumerate(positions, start=1):
        action_id = ctx.workspace.add_build(
            "oil-refinery",
            position,
            Direction.EAST,
            "advanced-oil-processing",
            f"propellant-refinery-{index:02d}",
            recipe="advanced-oil-processing",
        )
        ctx.workspace.reserve_footprint(position, 2)
        actions.append(action_id)
        for fluid, production_type, preference in (
            ("crude-oil", "input", "west"),
            ("water", "input", "west"),
            ("heavy-oil", "output", "east"),
            ("light-oil", "output", "east"),
            ("petroleum-gas", "output", "east"),
        ):
            ports[fluid].append(
                ctx.infrastructure.recipe_fluid_connection(
                    ctx.refinery_machine,
                    ctx.recipes["advanced-oil-processing"],
                    fluid,
                    position,
                    production_type=production_type,
                    prefer=preference,
                    direction=Direction.EAST,
                )
            )
    return tuple(actions), {fluid: tuple(values) for fluid, values in ports.items()}


def _emit_propellant_processes(
    ctx: RocketPropellantContext,
    refinery_positions: tuple[Position, ...],
    refinery_ports: dict[str, tuple[tuple[Position, int], ...]],
) -> tuple[
    tuple[tuple[str, Any, Position, str], ...],
    dict[str, str],
    dict[str, tuple[Position, int]],
]:
    specs = tuple(
        (
            f"propellant-{label}-solid-{refinery_index + 1:02d}",
            ctx.recipes[recipe_name],
            Position(
                ctx.anchor.x + 72,
                refinery_ports[fluid][refinery_index][0].y + lateral_offset - 1,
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
    actions: dict[str, str] = {}
    ports: dict[str, tuple[Position, int]] = {}
    for block_id, recipe, position, fluid in specs:
        machine_action = ctx.workspace.add_build(
            "chemical-plant",
            position,
            Direction.WEST,
            f"recipe:{recipe.name}",
            block_id,
            recipe=recipe.name,
        )
        ctx.workspace.reserve_footprint(position, 1)
        actions[block_id] = machine_action
        ports[block_id] = ctx.infrastructure.recipe_fluid_connection(
            ctx.chemical_machine,
            recipe,
            fluid,
            position,
            production_type="input",
            prefer="west",
            direction=Direction.WEST,
        )
    return specs, actions, ports


def _emit_rocket_fuel_bank(
    ctx: RocketPropellantContext,
) -> tuple[tuple[Position, str], ...]:
    positions: list[tuple[Position, str]] = []
    for index in range(ctx.rocket_count):
        position = ctx.anchor.offset(100 + index * 8, 72)
        block_id = f"rocket-fuel-{index + 1:02d}"
        machine_action = ctx.workspace.add_build(
            ctx.rocket_machine.name,
            position,
            Direction.WEST,
            "recipe:rocket-fuel",
            block_id,
            recipe="rocket-fuel",
        )
        ctx.workspace.reserve_footprint(position, 1)
        positions.append((position, machine_action))
        output_inserter = ctx.workspace.add_build(
            ctx.inserter_name,
            position.offset(0, 2),
            Direction.NORTH,
            "output:rocket-fuel",
            block_id,
            depends_on=(machine_action,),
        )
        chest_position = position.offset(0, 3)
        chest_action = ctx.workspace.add_build(
            ctx.chest_name,
            chest_position,
            Direction.NORTH,
            "buffer:rocket-fuel",
            block_id,
            depends_on=(output_inserter,),
        )
        _register_rocket_fuel_output(
            ctx,
            index + 1,
            chest_position,
            block_id,
            chest_action,
        )
    return tuple(positions)


def _register_rocket_fuel_output(
    ctx: RocketPropellantContext,
    index: int,
    position: Position,
    block_id: str,
    dependency: str,
) -> None:
    endpoint_id = (
        f"fc-mission-input-{ctx.mission.spec.id}-{ctx.stage.id}-rocket-fuel-{index:02d}"
    )
    register_id = f"register-rocket-fuel-{index:02d}"
    declared_rate = ctx.target_rate / ctx.rocket_count
    ctx.workspace.actions.append(
        PlanAction(
            register_id,
            "register_input",
            "Register rocket-fuel production output.",
            {
                "endpoint_id": endpoint_id,
                "entity": ctx.chest_name,
                "item": "rocket-fuel",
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
            "item": "rocket-fuel",
            "rate_per_minute": declared_rate,
            "position": position.to_dict(),
        }
    )


def _emit_solid_fuel_collection(
    ctx: RocketPropellantContext,
    process_specs: tuple[tuple[str, Any, Position, str], ...],
    process_actions: dict[str, str],
    rocket_positions: tuple[tuple[Position, str], ...],
) -> None:
    vertical_x = max(math.floor(spec[2].x) + 3 for spec in process_specs)
    first_y = min(math.floor(spec[2].y) for spec in process_specs)
    belt_y = math.floor(rocket_positions[0][0].y) - 3
    last_x = max(math.floor(position.x) for position, _ in rocket_positions)
    belt_actions: dict[tuple[int, int], str] = {}
    for y in range(first_y, belt_y + 1):
        direction = Direction.EAST if y == belt_y else Direction.SOUTH
        belt_actions[(vertical_x, y)] = ctx.workspace.add_build(
            "transport-belt",
            Position(vertical_x + 0.5, y + 0.5),
            direction,
            "solid-fuel-trunk",
            "propellant-solid-trunk",
        )
    for x in range(vertical_x + 1, last_x + 6):
        belt_actions[(x, belt_y)] = ctx.workspace.add_build(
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
            belt_actions[(x, y)] = ctx.workspace.add_build(
                "transport-belt",
                Position(x + 0.5, y + 0.5),
                Direction.EAST,
                "solid-fuel-merge",
                block_id,
            )
        ctx.workspace.add_build(
            ctx.inserter_name,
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
        ctx.workspace.add_build(
            ctx.inserter_name,
            Position(x + 0.5, belt_y + 1.5),
            Direction.NORTH,
            "feed:solid-fuel",
            "propellant-solid-trunk",
            depends_on=(machine_action, belt_actions[(x, belt_y)]),
        )
    sink_belt_x = last_x + 5
    sink_inserter = ctx.workspace.add_build(
        ctx.inserter_name,
        Position(sink_belt_x + 1.5, belt_y + 0.5),
        Direction.WEST,
        "buffer-overflow:solid-fuel",
        "propellant-solid-overflow",
        depends_on=(belt_actions[(sink_belt_x, belt_y)],),
    )
    ctx.workspace.add_build(
        ctx.chest_name,
        Position(sink_belt_x + 2.5, belt_y + 0.5),
        Direction.NORTH,
        "buffer-overflow:solid-fuel",
        "propellant-solid-overflow",
        depends_on=(sink_inserter,),
    )


def emit_propellant_sources(
    ctx: RocketPropellantContext,
    machinery: PropellantMachinery,
) -> PropellantSources:
    pumpjack_positions = ctx.infrastructure.select_crude_wells(
        ctx.crude_points,
        4,
        (ctx.blocked_world | ctx.workspace.occupied | ctx.workspace.belt_tiles),
        reference=machinery.refinery_positions[0],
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
            f"propellant-crude-{index:02d}",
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
    offshore_position, offshore_direction = _select_propellant_offshore(
        ctx,
        machinery,
    )
    offshore_action = ctx.workspace.add_build(
        "offshore-pump",
        offshore_position,
        offshore_direction,
        "extract:water",
        "propellant-water",
    )
    water_source = ctx.infrastructure.entity_fluid_connection(
        ctx.catalog.entities["offshore-pump"],
        offshore_position,
        offshore_direction,
        "output",
        "nearest",
    )
    requests = _propellant_fluid_requests(
        ctx,
        machinery,
        tuple(pumpjack_ports),
        tuple(pumpjack_actions),
        offshore_action,
        water_source,
    )
    return PropellantSources(
        tuple(pumpjack_positions),
        offshore_position,
        water_source,
        requests,
    )


def _select_propellant_offshore(
    ctx: RocketPropellantContext,
    machinery: PropellantMachinery,
) -> tuple[Position, int]:
    offshore_spec = ctx.catalog.entities["offshore-pump"]
    water_targets = [port for port, _ in machinery.refinery_ports["water"]]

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
            min(distance_squared(port, target) for target in water_targets),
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


def _propellant_fluid_requests(
    ctx: RocketPropellantContext,
    machinery: PropellantMachinery,
    pumpjack_ports: tuple[tuple[Position, int], ...],
    pumpjack_actions: tuple[str, ...],
    offshore_action: str,
    water_source: tuple[Position, int],
) -> tuple[FluidRouteRequest, ...]:
    requests: list[FluidRouteRequest] = []
    _append_crude_and_water_requests(
        ctx,
        machinery,
        pumpjack_ports,
        pumpjack_actions,
        offshore_action,
        water_source,
        requests,
    )
    _append_fraction_requests(ctx, machinery, requests)
    _append_rocket_light_oil_requests(ctx, machinery, requests)
    return tuple(requests)


def _append_crude_and_water_requests(
    ctx: RocketPropellantContext,
    machinery: PropellantMachinery,
    pumpjack_ports: tuple[tuple[Position, int], ...],
    pumpjack_actions: tuple[str, ...],
    offshore_action: str,
    water_source: tuple[Position, int],
    requests: list[FluidRouteRequest],
) -> None:
    for index, ((source, source_direction), action_id) in enumerate(
        zip(pumpjack_ports, pumpjack_actions, strict=False),
        start=1,
    ):
        refinery_index = (index - 1) % len(machinery.refinery_positions)
        target, target_direction = machinery.refinery_ports["crude-oil"][refinery_index]
        requests.append(
            FluidRouteRequest(
                id=f"propellant-crude-{index:02d}",
                fluid="crude-oil",
                source=source,
                target=target,
                source_dependency=action_id,
                target_dependency=machinery.refinery_actions[refinery_index],
                block_id=f"propellant-crude-{index:02d}",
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
    for index, ((target, target_direction), target_action) in enumerate(
        zip(
            machinery.refinery_ports["water"],
            machinery.refinery_actions,
            strict=False,
        ),
        start=1,
    ):
        requests.append(
            FluidRouteRequest(
                id=f"propellant-water-{index:02d}",
                fluid="water",
                source=water_source[0],
                target=target,
                source_dependency=offshore_action,
                target_dependency=target_action,
                block_id="propellant-water",
                source_clearance=ctx.infrastructure.port_clearance(
                    water_source[0],
                    water_source[1],
                ),
                target_clearance=fanout_clearance(
                    target,
                    target_direction,
                    -3,
                    5,
                ),
            )
        )


def _append_fraction_requests(
    ctx: RocketPropellantContext,
    machinery: PropellantMachinery,
    requests: list[FluidRouteRequest],
) -> None:
    process_labels = {
        "heavy-oil": "heavy",
        "light-oil": "light",
        "petroleum-gas": "gas",
    }
    for fluid, label in process_labels.items():
        for index, ((source, source_direction), source_action) in enumerate(
            zip(
                machinery.refinery_ports[fluid],
                machinery.refinery_actions,
                strict=False,
            ),
            start=1,
        ):
            block_id = f"propellant-{label}-solid-{index:02d}"
            target, target_direction = machinery.process_ports[block_id]
            requests.append(
                FluidRouteRequest(
                    id=f"propellant-{fluid}-{index:02d}",
                    fluid=fluid,
                    source=source,
                    target=target,
                    source_dependency=source_action,
                    target_dependency=machinery.process_actions[block_id],
                    block_id=f"propellant-{fluid}",
                    source_clearance=fanout_clearance(
                        source,
                        source_direction,
                        {
                            "heavy-oil": -4,
                            "light-oil": 0,
                            "petroleum-gas": 4,
                        }[fluid],
                    ),
                    target_clearance=ctx.infrastructure.port_clearance(
                        target,
                        target_direction,
                    ),
                )
            )


def _append_rocket_light_oil_requests(
    ctx: RocketPropellantContext,
    machinery: PropellantMachinery,
    requests: list[FluidRouteRequest],
) -> None:
    first_light_source = machinery.refinery_ports["light-oil"][0][0]
    first_light_target = machinery.process_ports["propellant-light-solid-01"][0]
    light_branch = Position(
        math.floor((first_light_source.x + first_light_target.x) / 2) + 0.5,
        first_light_source.y,
    )
    for index, (position, machine_action) in enumerate(
        machinery.rocket_positions,
        start=1,
    ):
        target, target_direction = ctx.infrastructure.recipe_fluid_connection(
            ctx.rocket_machine,
            ctx.rocket_recipe,
            "light-oil",
            position,
            production_type="input",
            prefer="west",
            direction=Direction.WEST,
        )
        requests.append(
            FluidRouteRequest(
                id=f"propellant-rocket-light-{index:02d}",
                fluid="light-oil",
                source=light_branch,
                target=target,
                source_dependency=machinery.refinery_actions[0],
                target_dependency=machine_action,
                block_id="propellant-light-oil",
                source_clearance=(
                    light_branch.offset(0, 1),
                    light_branch.offset(0, 2),
                ),
                target_clearance=ctx.infrastructure.port_clearance(
                    target,
                    target_direction,
                ),
            )
        )


def route_propellant_fluids(
    ctx: RocketPropellantContext,
    sources: PropellantSources,
) -> PropellantRouting:
    water_escape = _water_escape_tiles(sources.water_source[0])
    try:
        result = compile_isolated_fluid_routes(
            sources.fluid_requests,
            (
                (
                    "light-oil",
                    "heavy-oil",
                    "petroleum-gas",
                    "water",
                    "crude-oil",
                ),
            ),
            (
                ctx.blocked_world
                | ctx.workspace.occupied
                | ctx.workspace.belt_tiles
                | (ctx.water_tiles - water_escape)
                | mission_zone_boundary_tiles(ctx.zone)
            ),
            ctx.workspace.belt_tiles,
            ctx.mission.spec.owner_player,
            f"{ctx.mission.spec.id}:{ctx.stage.id}",
            "propellant",
        )
    except ValueError as exc:
        raise MissionStrategyRequired(
            f"rocket-propellant fluid routing failed: {exc}"
        ) from exc
    _append_propellant_pipe_actions(ctx, result.actions)
    return PropellantRouting(
        result.route_action_ids,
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


def _append_propellant_pipe_actions(
    ctx: RocketPropellantContext,
    actions: tuple[PlanAction, ...],
) -> None:
    for action in actions:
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


def power_and_validate_propellant(
    ctx: RocketPropellantContext,
    machinery: PropellantMachinery,
    sources: PropellantSources,
) -> Position:
    power_targets = [
        *((position, 2.0) for position in machinery.refinery_positions),
        *((position, 1.0) for _, _, position, _ in machinery.process_specs),
        *((position, 1.0) for position, _ in machinery.rocket_positions),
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
            "rocket-propellant geometry leaves the approved zone at "
            f"{position.x:g},{position.y:g} ({outside[0].id})"
        )
    return power_anchor


def assemble_rocket_propellant_plan(
    ctx: RocketPropellantContext,
    sketch: PlanSketch,
    planner_id: str,
    machinery: PropellantMachinery,
    routing: PropellantRouting,
    power_anchor: Position,
) -> PlanRevision:
    target = VerificationTarget(
        "rocket-fuel",
        ctx.target_rate,
        ctx.target_rate * 0.9,
        "final",
    )
    verification = VerificationSpec(
        target.item,
        target.target_rate_per_minute,
        target.minimum_rate_per_minute,
        targets=(target,),
        domain="rocket-propellant-outputs",
        contracts={
            "endpoints": ctx.output_contracts,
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
        2 * ctx.refinery_machine.energy_usage_kw
        + len(machinery.process_specs) * ctx.chemical_machine.energy_usage_kw
        + ctx.rocket_count * ctx.rocket_machine.energy_usage_kw
        + 4 * 90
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
            "Balanced advanced-oil propellant production with every oil "
            "fraction consumed and solid fuel merged on one dedicated belt."
        ),
        actions=tuple(ctx.workspace.actions),
        entity_previews=tuple(ctx.workspace.previews),
        required_items=dict(ctx.workspace.required),
        acceptance_criteria=(
            "Every executable recipe is currently unlocked.",
            "Heavy oil, light oil, and petroleum gas have bounded consumers.",
            "Measured rocket-fuel output reaches the approved minimum.",
        ),
        risk=RiskAssessment(RiskLevel.LOW),
        anchor=ctx.anchor,
        expected_metrics={
            "rocket-fuel": ctx.target_rate,
            "crude-oil": 2400.0,
            "water": 1200.0,
            "estimated_power_kw": power_kw,
        },
        planner_version=planner_id,
        work_packages=tuple(packages),
        verification=verification,
        revision_schema=6,
        mission_id=ctx.mission.spec.id,
        mission_stage_id=ctx.stage.id,
        mission_envelope_hash=ctx.mission.envelope.envelope_hash,
        mission_quote=quote,
    )
