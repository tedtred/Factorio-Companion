from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import permutations
from typing import Any

from factorio_companion.capabilities.fluid_building import FluidBuildWorkspace
from factorio_companion.capabilities.fluid_solid_inputs import (
    FluidSolidInputRouter,
)
from factorio_companion.capabilities.production_infrastructure import (
    ProductionInfrastructure,
)
from factorio_companion.capabilities.site_support import (
    append_managed_fluid_outputs,
    area_for_previews,
    distance_squared,
    position_tile,
    select_chest_name,
    select_pole_name,
    site_blocked_tiles,
    site_water_tiles,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.topology import PlanSketch
from factorio_companion.domain.enums import RiskLevel
from factorio_companion.domain.gameplay import (
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
)
from factorio_companion.domain.mission import MissionStage, MissionState
from factorio_companion.domain.planning import (
    InputAllocation,
    PlanAction,
    PlanRevision,
    VerificationSpec,
    VerificationTarget,
)
from factorio_companion.domain.technology import CapabilitySnapshot
from factorio_companion.geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
)
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.planning.packages import make_work_packages

RecipeResolver = Callable[[str], Any | None]


@dataclass
class ChemistryPlanContext:
    mission: MissionState
    stage: MissionStage
    snapshot: WorldSnapshot
    catalog: PrototypeCatalog
    infrastructure: ProductionInfrastructure
    sizing: dict[str, Any]
    allocations: tuple[InputAllocation, ...]
    site_context: dict[str, Any]
    chest_name: str
    pole_name: str
    inserter_name: str
    blocked_world: set[tuple[int, int]]
    water_blocked: set[tuple[int, int]]
    crude_points: list[Position]
    anchor: Position
    workspace: FluidBuildWorkspace
    underground_tunnels: set[tuple[int, int, int]]
    output_contracts: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class RefineryLayout:
    machine: Any
    recipe: Any
    positions: tuple[Position, ...]
    actions: tuple[str, ...]
    input_ports: tuple[Position, ...]
    input_directions: tuple[int, ...]
    output_ports: tuple[Position, ...]
    output_directions: tuple[int, ...]
    chemical_origin: Position
    chemical_step: tuple[int, int]


@dataclass(frozen=True)
class ChemicalLayout:
    machine: Any
    positions: dict[str, list[Position]]
    actions: dict[str, list[str]]
    recipes: dict[str, str]
    input_ports: dict[tuple[str, str], list[Position]]
    input_directions: dict[tuple[str, str], list[int]]


@dataclass(frozen=True)
class ChemistrySources:
    pumpjack_positions: tuple[Position, ...]
    pumpjack_actions: tuple[str, ...]
    # None when no output recipe takes water, so no pump is built.
    offshore_position: Position | None
    offshore_action: str
    fluid_requests: tuple[FluidRouteRequest, ...]
    reserved_manifold_tiles: frozenset[tuple[int, int]]


@dataclass(frozen=True)
class PumpjackLayout:
    positions: tuple[Position, ...]
    actions: tuple[str, ...]
    ports: tuple[Position, ...]
    port_directions: tuple[int, ...]


@dataclass(frozen=True)
class WaterSource:
    position: Position
    action: str
    port: Position
    port_direction: int


@dataclass(frozen=True)
class ChemistryRouting:
    used_inputs: tuple[InputEndpoint, ...]
    power_targets: tuple[tuple[Position, float], ...]
    power_anchor: Position
    pipe_route_actions: dict[str, tuple[str, ...]]
    fluid_output_contracts: tuple[dict[str, Any], ...]


def prepare_chemistry_context(
    mission: MissionState,
    stage: MissionStage,
    snapshot: WorldSnapshot,
    catalog: PrototypeCatalog,
    infrastructure: ProductionInfrastructure,
    sizing: dict[str, Any],
    capabilities: CapabilitySnapshot,
) -> ChemistryPlanContext:
    allocations = ProceduralPlanner.allocate_inputs(
        infrastructure.endpoints(),
        sizing["item_inputs"],
    )
    context = snapshot.site_context or {}
    chest_name = select_chest_name(capabilities)
    pole_name = select_pole_name(capabilities)
    inserter_name = (
        "fast-inserter" if "fast-inserter" in capabilities.entities else "inserter"
    )
    if not chest_name or not pole_name:
        raise MissionStrategyRequired(
            "fluid chemistry requires a currently placeable chest and pole"
        )
    blocked_world = site_blocked_tiles(context)
    water_blocked = site_water_tiles(context)
    water_anchor_blocked = _expanded_water_samples(context, water_blocked)
    endpoint_tiles = {
        position_tile(endpoint.position) for endpoint in infrastructure.endpoints()
    }
    crude_points = [
        Position.from_dict(value.get("position"))
        for value in context.get("resource_samples_by_name", {}).get(
            "crude-oil",
            [],
        )
    ]
    resource_tiles = {position_tile(position) for position in crude_points}
    preferred_points = [
        *crude_points,
        *(endpoint.position for endpoint in infrastructure.endpoints("coal")),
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
    anchor = infrastructure.select_anchor(
        sizing,
        blocked_world | endpoint_tiles | water_anchor_blocked | resource_tiles,
        preferred_anchor,
    )
    workspace = FluidBuildWorkspace(
        mission.spec.owner_player,
        mission.spec.id,
        stage.id,
        blocked_world,
    )
    underground_tunnels = {
        (tile[0], tile[1], axis)
        for value in context.get("blockers", [])
        if str(value.get("name", "")) == "underground-belt"
        for tile in (position_tile(Position.from_dict(value.get("position"))),)
        for axis in (0, 1)
    }
    return ChemistryPlanContext(
        mission,
        stage,
        snapshot,
        catalog,
        infrastructure,
        sizing,
        allocations,
        context,
        chest_name,
        pole_name,
        inserter_name,
        blocked_world,
        water_blocked,
        crude_points,
        anchor,
        workspace,
        underground_tunnels,
    )


def _expanded_water_samples(
    context: dict[str, Any],
    water_blocked: set[tuple[int, int]],
) -> set[tuple[int, int]]:
    result = set(water_blocked)
    if "water_rows" in context:
        return result
    water_step = max(1, int(context.get("water_sample_step", 4)))
    water_margin = max(1, math.ceil(water_step / 2))
    for value in context.get("water_samples", []):
        tile_x = math.floor(float(value.get("x", 0)))
        tile_y = math.floor(float(value.get("y", 0)))
        result.update(
            (x, y)
            for x in range(tile_x - water_margin, tile_x + water_margin + 1)
            for y in range(tile_y - water_margin, tile_y + water_margin + 1)
        )
    return result


def emit_basic_refineries(ctx: ChemistryPlanContext) -> RefineryLayout:
    refinery_machine = ctx.infrastructure.machine("oil-refinery")
    refinery_recipe = ctx.catalog.recipes["basic-oil-processing"]
    chemical_count = sum(ctx.sizing["machine_counts"].values())
    crude_center = Position(
        sum(position.x for position in ctx.crude_points) / len(ctx.crude_points),
        sum(position.y for position in ctx.crude_points) / len(ctx.crude_points),
    )
    layout_center = ctx.anchor.offset(24, 20)
    source_vector = Position(
        crude_center.x - layout_center.x,
        crude_center.y - layout_center.y,
    )
    refinery_direction = ctx.infrastructure.refinery_direction(
        refinery_machine,
        refinery_recipe,
        source_vector,
    )
    if abs(source_vector.x) >= abs(source_vector.y):
        source_is_west = source_vector.x <= 0
        refinery_origin = Position(
            ctx.anchor.x if source_is_west else ctx.anchor.x + 24,
            ctx.anchor.y,
        )
        refinery_step = (0, 10)
        chemical_origin = Position(
            refinery_origin.x + (12 if source_is_west else -12),
            ctx.anchor.y + 4,
        )
        input_preference = "west" if source_is_west else "east"
        output_preference = "east" if source_is_west else "west"
    else:
        source_is_north = source_vector.y <= 0
        refinery_origin = Position(
            ctx.anchor.x,
            (
                ctx.anchor.y
                if source_is_north
                else ctx.anchor.y + chemical_count * 8 + 10
            ),
        )
        refinery_step = (10, 0)
        chemical_origin = Position(
            ctx.anchor.x + 4,
            ctx.anchor.y + (12 if source_is_north else 0),
        )
        input_preference = "north" if source_is_north else "south"
        output_preference = "south" if source_is_north else "north"
    positions: list[Position] = []
    actions: list[str] = []
    input_ports: list[Position] = []
    input_directions: list[int] = []
    output_ports: list[Position] = []
    output_directions: list[int] = []
    for index in range(ctx.sizing["refinery_count"]):
        position = refinery_origin.offset(
            refinery_step[0] * index,
            refinery_step[1] * index,
        )
        block_id = f"oil-refining-{index + 1:02d}"
        action_id = ctx.workspace.add_build(
            "oil-refinery",
            position,
            refinery_direction,
            "basic-oil-processing",
            block_id,
            recipe="basic-oil-processing",
            defer_recipe=True,
        )
        ctx.workspace.reserve_footprint(position, 2)
        positions.append(position)
        actions.append(action_id)
        input_port, input_direction = ctx.infrastructure.recipe_fluid_connection(
            refinery_machine,
            refinery_recipe,
            "crude-oil",
            position,
            production_type="input",
            prefer=input_preference,
            direction=refinery_direction,
        )
        output_port, output_direction = ctx.infrastructure.recipe_fluid_connection(
            refinery_machine,
            refinery_recipe,
            "petroleum-gas",
            position,
            production_type="output",
            prefer=output_preference,
            direction=refinery_direction,
        )
        input_ports.append(input_port)
        input_directions.append(input_direction)
        output_ports.append(output_port)
        output_directions.append(output_direction)
    return RefineryLayout(
        refinery_machine,
        refinery_recipe,
        tuple(positions),
        tuple(actions),
        tuple(input_ports),
        tuple(input_directions),
        tuple(output_ports),
        tuple(output_directions),
        chemical_origin,
        (0, 8),
    )


def emit_chemical_outputs(
    ctx: ChemistryPlanContext,
    refinery: RefineryLayout,
    recipe_for_output: RecipeResolver,
) -> ChemicalLayout:
    chemical_machine = ctx.infrastructure.machine("chemical-plant")
    positions_by_output: dict[str, list[Position]] = {}
    actions_by_output: dict[str, list[str]] = {}
    recipes: dict[str, str] = {}
    input_ports: dict[tuple[str, str], list[Position]] = {}
    input_directions: dict[tuple[str, str], list[int]] = {}
    chemical_index = 0
    for output_item in sorted(ctx.sizing["outputs"]):
        recipe = recipe_for_output(output_item)
        if recipe is None:
            raise MissionStrategyRequired(
                f"no enabled deterministic recipe produces {output_item}"
            )
        recipes[output_item] = recipe.name
        machine_count = ctx.sizing["machine_counts"][output_item]
        positions_by_output[output_item] = []
        actions_by_output[output_item] = []
        for index in range(machine_count):
            position = refinery.chemical_origin.offset(
                refinery.chemical_step[0] * chemical_index,
                refinery.chemical_step[1] * chemical_index,
            )
            chemical_index += 1
            block_id = f"chemistry-{output_item}-{index + 1:02d}"
            machine_action = ctx.workspace.add_build(
                "chemical-plant",
                position,
                Direction.NORTH,
                f"recipe:{recipe.name}",
                block_id,
                recipe=recipe.name,
                defer_recipe=True,
            )
            ctx.workspace.reserve_footprint(position, 1)
            positions_by_output[output_item].append(position)
            actions_by_output[output_item].append(machine_action)
            for ingredient in recipe.ingredients:
                if ingredient.type != "fluid":
                    continue
                preference = "south" if ingredient.name == "water" else "north"
                port, port_direction = ctx.infrastructure.recipe_fluid_connection(
                    chemical_machine,
                    recipe,
                    ingredient.name,
                    position,
                    production_type="input",
                    prefer=preference,
                )
                input_ports.setdefault(
                    (output_item, ingredient.name),
                    [],
                ).append(port)
                input_directions.setdefault(
                    (output_item, ingredient.name),
                    [],
                ).append(port_direction)
            _emit_chemical_output_buffer(
                ctx,
                output_item,
                index,
                machine_count,
                position,
                machine_action,
                block_id,
            )
    return ChemicalLayout(
        chemical_machine,
        positions_by_output,
        actions_by_output,
        recipes,
        input_ports,
        input_directions,
    )


def _emit_chemical_output_buffer(
    ctx: ChemistryPlanContext,
    output_item: str,
    index: int,
    machine_count: int,
    position: Position,
    machine_action: str,
    block_id: str,
) -> None:
    output_inserter = ctx.workspace.add_build(
        ctx.inserter_name,
        position.offset(2, 0),
        Direction.WEST,
        f"output:{output_item}",
        block_id,
        depends_on=(machine_action,),
    )
    chest_position = position.offset(3, 0)
    output_chest = ctx.workspace.add_build(
        ctx.chest_name,
        chest_position,
        Direction.NORTH,
        f"buffer:{output_item}",
        block_id,
        depends_on=(output_inserter,),
    )
    egress_inserter_position = chest_position.offset(1, 0)
    egress_belt_position = chest_position.offset(2, 0)
    egress_tiles = {
        position_tile(chest_position.offset(distance, 0)) for distance in range(1, 7)
    }
    if egress_tiles & (
        ctx.blocked_world
        | ctx.water_blocked
        | ctx.workspace.occupied
        | ctx.workspace.belt_tiles
    ):
        raise MissionStrategyRequired(
            f"fluid output {output_item} has no clear extraction corridor "
            f"at {chest_position.x},{chest_position.y}"
        )
    ctx.workspace.occupied.update(egress_tiles)
    endpoint_id = (
        f"fc-mission-input-{ctx.mission.spec.id}-{ctx.stage.id}-"
        f"{output_item}-{index + 1:02d}"
    )
    register_id = f"register-{output_item}-{index + 1:02d}"
    per_machine_rate = ctx.sizing["outputs"][output_item] / machine_count
    ctx.workspace.actions.append(
        PlanAction(
            register_id,
            "register_input",
            f"Register {output_item} chemistry output.",
            {
                "endpoint_id": endpoint_id,
                "entity": ctx.chest_name,
                "item": output_item,
                "rate_per_minute": per_machine_rate,
                "position": chest_position.to_dict(),
                "owner_player": ctx.mission.spec.owner_player,
                "block_id": block_id,
                "egress_direction": Direction.EAST,
                "egress_inserter_position": egress_inserter_position.to_dict(),
                "egress_belt_position": egress_belt_position.to_dict(),
            },
            depends_on=(output_inserter, output_chest),
            idempotency_key=(f"{ctx.mission.spec.id}:{ctx.stage.id}:{register_id}"),
        )
    )
    ctx.output_contracts.append(
        {
            "endpoint_id": endpoint_id,
            "item": output_item,
            "rate_per_minute": per_machine_rate,
            "position": chest_position.to_dict(),
            "egress_direction": Direction.EAST,
            "egress_inserter_position": egress_inserter_position.to_dict(),
            "egress_belt_position": egress_belt_position.to_dict(),
        }
    )


def emit_local_solid_inputs(
    ctx: ChemistryPlanContext,
    chemistry: ChemicalLayout,
    recipe_for_output: RecipeResolver,
) -> None:
    FluidSolidInputRouter(
        ctx.infrastructure,
        ctx.catalog,
        recipe_for_output,
        ctx.blocked_world | ctx.water_blocked,
        ctx.workspace.occupied,
        ctx.workspace.belt_tiles,
        ctx.workspace.add_build,
        ctx.inserter_name,
        (),
        None,
    ).route(
        ctx.sizing["item_inputs"],
        chemistry.positions,
        chemistry.actions,
        route_sources=False,
    )


def emit_chemistry_sources(
    ctx: ChemistryPlanContext,
    refinery: RefineryLayout,
    chemistry: ChemicalLayout,
) -> ChemistrySources:
    pumpjacks = emit_crude_pumpjacks(ctx)
    water = (
        emit_offshore_water_source(ctx, chemistry)
        if _chemical_fluid_values(chemistry.input_ports, "water")
        else None
    )
    requests = [
        *_crude_route_requests(ctx, refinery, pumpjacks),
        *_petroleum_route_requests(ctx, refinery, chemistry),
        *(_water_route_requests(ctx, chemistry, water) if water else ()),
    ]
    return ChemistrySources(
        pumpjacks.positions,
        pumpjacks.actions,
        water.position if water else None,
        water.action if water else "",
        tuple(requests),
        frozenset(reserved_fluid_manifold_tiles(requests)),
    )


def emit_crude_pumpjacks(ctx: ChemistryPlanContext) -> PumpjackLayout:
    positions = ctx.infrastructure.select_crude_wells(
        ctx.crude_points,
        ctx.sizing["pumpjack_count"],
        (ctx.blocked_world | ctx.workspace.occupied | ctx.workspace.belt_tiles),
        reference=ctx.anchor,
    )
    pumpjack_spec = ctx.catalog.entities["pumpjack"]
    ports: list[Position] = []
    port_directions: list[int] = []
    actions: list[str] = []
    for index, position in enumerate(positions, start=1):
        block_id = f"crude-oil-{index:02d}"
        action_id = ctx.workspace.add_build(
            "pumpjack",
            position,
            Direction.NORTH,
            "extract:crude-oil",
            block_id,
        )
        ctx.workspace.reserve_footprint(position, 1)
        actions.append(action_id)
        port, port_direction = ctx.infrastructure.entity_fluid_connection(
            pumpjack_spec,
            position,
            Direction.NORTH,
            "output",
            "north",
        )
        ports.append(port)
        port_directions.append(port_direction)
    return PumpjackLayout(
        tuple(positions),
        tuple(actions),
        tuple(ports),
        tuple(port_directions),
    )


def emit_offshore_water_source(
    ctx: ChemistryPlanContext,
    chemistry: ChemicalLayout,
) -> WaterSource:
    offshore_spec = ctx.catalog.entities["offshore-pump"]
    destinations = [
        port
        for (output_item, fluid), ports in sorted(chemistry.input_ports.items())
        if fluid == "water"
        for port in ports
    ]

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
            min(distance_squared(port, target) for target in destinations),
            position.y,
            position.x,
            direction,
        )

    placement = min(
        ctx.site_context.get("offshore_pump_placements", []),
        key=offshore_score,
    )
    position = Position.from_dict(placement.get("position"))
    direction = int(placement.get("direction", Direction.NORTH))
    action = ctx.workspace.add_build(
        "offshore-pump",
        position,
        direction,
        "extract:water",
        "water-intake",
    )
    port, port_direction = ctx.infrastructure.entity_fluid_connection(
        offshore_spec,
        position,
        direction,
        "output",
        "nearest",
    )
    return WaterSource(position, action, port, port_direction)


def _crude_route_requests(
    ctx: ChemistryPlanContext,
    refinery: RefineryLayout,
    pumpjacks: PumpjackLayout,
) -> list[FluidRouteRequest]:
    requests: list[FluidRouteRequest] = []
    for index, (port, action_id) in enumerate(
        zip(pumpjacks.ports, pumpjacks.actions, strict=False),
        start=1,
    ):
        refinery_index = min(
            range(len(refinery.input_ports)),
            key=lambda value: (
                distance_squared(port, refinery.input_ports[value]),
                value,
            ),
        )
        requests.append(
            FluidRouteRequest(
                f"crude-source-{index:02d}",
                "crude-oil",
                port,
                refinery.input_ports[refinery_index],
                source_dependency=action_id,
                target_dependency=refinery.actions[refinery_index],
                block_id=f"crude-oil-{index:02d}",
                source_clearance=ctx.infrastructure.port_clearance(
                    port,
                    pumpjacks.port_directions[index - 1],
                ),
                target_clearance=ctx.infrastructure.port_clearance(
                    refinery.input_ports[refinery_index],
                    refinery.input_directions[refinery_index],
                ),
            )
        )
    for index in range(1, len(refinery.input_ports)):
        requests.append(
            FluidRouteRequest(
                f"crude-trunk-{index:02d}",
                "crude-oil",
                refinery.input_ports[index - 1],
                refinery.input_ports[index],
                source_dependency=refinery.actions[index - 1],
                target_dependency=refinery.actions[index],
                block_id="crude-trunk",
                source_clearance=ctx.infrastructure.port_clearance(
                    refinery.input_ports[index - 1],
                    refinery.input_directions[index - 1],
                ),
                target_clearance=ctx.infrastructure.port_clearance(
                    refinery.input_ports[index],
                    refinery.input_directions[index],
                ),
            )
        )
    return requests


def _petroleum_route_requests(
    ctx: ChemistryPlanContext,
    refinery: RefineryLayout,
    chemistry: ChemicalLayout,
) -> list[FluidRouteRequest]:
    targets = _chemical_fluid_values(chemistry.input_ports, "petroleum-gas")
    target_actions = _chemical_fluid_values(
        chemistry.actions,
        "petroleum-gas",
        chemistry.input_ports,
    )
    target_directions = _chemical_fluid_values(
        chemistry.input_directions,
        "petroleum-gas",
    )
    target_centers = _chemical_fluid_values(
        chemistry.positions,
        "petroleum-gas",
        chemistry.input_ports,
    )
    hub = refinery.output_ports[0]
    requests = [
        FluidRouteRequest(
            f"petroleum-source-{index + 1:02d}",
            "petroleum-gas",
            refinery.output_ports[index],
            hub,
            source_dependency=refinery.actions[index],
            target_dependency=refinery.actions[0],
            block_id="petroleum-trunk",
            source_clearance=ctx.infrastructure.port_clearance(
                refinery.output_ports[index],
                refinery.output_directions[index],
            ),
            # Join at the first tile off the hub port. A consumer route may
            # dive underground from the end of the hub's clearance, and that
            # tile can then no longer take a pipe from the side.
            target_clearance=ctx.infrastructure.port_clearance(
                hub,
                refinery.output_directions[0],
            )[:1],
        )
        for index in range(1, len(refinery.output_ports))
    ]
    for index, (port, action, _center, direction) in enumerate(
        zip(
            targets,
            target_actions,
            target_centers,
            target_directions,
            strict=False,
        ),
        start=1,
    ):
        requests.append(
            FluidRouteRequest(
                f"petroleum-consumer-{index:02d}",
                "petroleum-gas",
                hub,
                port,
                source_dependency=refinery.actions[0],
                target_dependency=action,
                block_id="petroleum-trunk",
                source_clearance=ctx.infrastructure.port_clearance(
                    hub,
                    refinery.output_directions[0],
                ),
                target_clearance=ctx.infrastructure.port_clearance(
                    port,
                    direction,
                ),
            )
        )
    return requests


def _water_route_requests(
    ctx: ChemistryPlanContext,
    chemistry: ChemicalLayout,
    source: WaterSource,
) -> list[FluidRouteRequest]:
    targets = _chemical_fluid_values(chemistry.input_ports, "water")
    target_actions = _chemical_fluid_values(
        chemistry.actions,
        "water",
        chemistry.input_ports,
    )
    target_directions = _chemical_fluid_values(
        chemistry.input_directions,
        "water",
    )
    target_centers = _chemical_fluid_values(
        chemistry.positions,
        "water",
        chemistry.input_ports,
    )
    return [
        FluidRouteRequest(
            f"water-consumer-{index:02d}",
            "water",
            source.port,
            port,
            source_dependency=source.action,
            target_dependency=action,
            block_id="water-trunk",
            source_clearance=ctx.infrastructure.port_clearance(
                source.port,
                source.port_direction,
            ),
            target_clearance=ctx.infrastructure.port_clearance(port, direction),
        )
        for index, (port, action, _center, direction) in enumerate(
            zip(
                targets,
                target_actions,
                target_centers,
                target_directions,
                strict=False,
            ),
            start=1,
        )
    ]


def _chemical_fluid_values(
    values_by_output: dict[Any, list[Any]],
    fluid: str,
    port_index: dict[tuple[str, str], list[Position]] | None = None,
) -> list[Any]:
    if port_index is None:
        return [
            value
            for (output_item, material), values in sorted(values_by_output.items())
            if material == fluid
            for value in values
        ]
    return [
        value
        for output_item in sorted(values_by_output)
        if (output_item, fluid) in port_index
        for value in values_by_output[output_item]
    ]


def reserved_fluid_manifold_tiles(
    requests: list[FluidRouteRequest],
) -> set[tuple[int, int]]:
    reserved: set[tuple[int, int]] = set()
    for request in requests:
        reserved.update(
            position_tile(position)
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
        start = position_tile(
            request.source_clearance[-1] if request.source_clearance else request.source
        )
        target = position_tile(
            request.target_clearance[-1] if request.target_clearance else request.target
        )
        if start[0] == target[0]:
            reserved.update(
                (start[0], y)
                for y in range(
                    min(start[1], target[1]),
                    max(start[1], target[1]) + 1,
                )
            )
        elif start[1] == target[1]:
            reserved.update(
                (x, start[1])
                for x in range(
                    min(start[0], target[0]),
                    max(start[0], target[0]) + 1,
                )
            )
    return reserved


def route_chemistry_networks(
    ctx: ChemistryPlanContext,
    refinery: RefineryLayout,
    chemistry: ChemicalLayout,
    sources: ChemistrySources,
    capabilities: CapabilitySnapshot,
    recipe_for_output: RecipeResolver,
) -> ChemistryRouting:
    used_inputs = FluidSolidInputRouter(
        ctx.infrastructure,
        ctx.catalog,
        recipe_for_output,
        ctx.blocked_world | ctx.water_blocked,
        ctx.workspace.occupied | set(sources.reserved_manifold_tiles),
        ctx.workspace.belt_tiles,
        ctx.workspace.add_build,
        ctx.inserter_name,
        ctx.allocations,
        ctx.underground_tunnels,
    ).route(
        ctx.sizing["item_inputs"],
        chemistry.positions,
        chemistry.actions,
        route_sources=True,
    )
    power_targets, power_anchor = chemistry_power_targets(
        ctx,
        refinery,
        chemistry,
        sources,
    )
    route_action_ids = compile_chemistry_pipes(
        ctx,
        sources.fluid_requests,
        capabilities,
    )
    fluid_output_contracts = append_managed_fluid_outputs(
        ctx.workspace.actions,
        {
            "crude-oil": 500.0,
            "petroleum-gas": 500.0,
            **(
                {"water": 500.0}
                if sources.offshore_position is not None
                else {}
            ),
        },
        ctx.mission,
        ctx.stage,
    )
    ctx.infrastructure.add_power_network(
        list(power_targets),
        power_anchor,
        ctx.pole_name,
        ctx.blocked_world | ctx.water_blocked,
        ctx.workspace.occupied,
        ctx.workspace.belt_tiles,
        ctx.workspace.add_build,
    )
    return ChemistryRouting(
        tuple(used_inputs),
        power_targets,
        power_anchor,
        route_action_ids,
        tuple(fluid_output_contracts),
    )


def chemistry_power_targets(
    ctx: ChemistryPlanContext,
    refinery: RefineryLayout,
    chemistry: ChemicalLayout,
    sources: ChemistrySources,
) -> tuple[tuple[tuple[Position, float], ...], Position]:
    inserters = [
        Position.from_dict(action.payload["position"])
        for action in ctx.workspace.actions
        if action.type == "build"
        and str(action.payload.get("entity", "")).endswith("inserter")
    ]
    targets_by_tile: dict[tuple[int, int], tuple[Position, float]] = {}
    for position, footprint_allowance in (
        *((position, 2.0) for position in refinery.positions),
        *(
            (position, 1.0)
            for positions in chemistry.positions.values()
            for position in positions
        ),
        *((position, 1.0) for position in sources.pumpjack_positions),
        *(
            ((sources.offshore_position, 0.5),)
            if sources.offshore_position is not None
            else ()
        ),
        *((position, 0.0) for position in inserters),
    ):
        tile = position_tile(position)
        previous = targets_by_tile.get(tile)
        if previous is None or footprint_allowance > previous[1]:
            targets_by_tile[tile] = (position, footprint_allowance)
    targets = tuple(targets_by_tile.values())
    power_anchor = min(
        (
            Position.from_dict(value.get("position"))
            for value in ctx.site_context.get("power_poles", [])
        ),
        key=lambda value: (
            min(distance_squared(value, target) for target, _ in targets),
            value.y,
            value.x,
        ),
    )
    return targets, power_anchor


def compile_chemistry_pipes(
    ctx: ChemistryPlanContext,
    requests: tuple[FluidRouteRequest, ...],
    capabilities: CapabilitySnapshot,
) -> dict[str, tuple[str, ...]]:
    water_source = next(
        (request.source for request in requests if request.fluid == "water"),
        None,
    )
    water_escape = (
        {
            (
                position_tile(water_source)[0] + offset_x,
                position_tile(water_source)[1] + offset_y,
            )
            for offset_x, offset_y in (
                (0, 0),
                (1, 0),
                (-1, 0),
                (0, 1),
                (0, -1),
            )
        }
        if water_source is not None
        else set()
    )
    candidates = []
    errors: list[str] = []
    fluids = tuple(sorted({request.fluid for request in requests}))
    for fluid_priority in ((), *permutations(fluids)):
        try:
            actions, routes = compile_fluid_pipe_routes(
                requests,
                blocked_tiles=(
                    ctx.blocked_world
                    | ctx.workspace.occupied
                    | ctx.workspace.belt_tiles
                    | (ctx.water_blocked - water_escape)
                ),
                underground_crossing_tiles=(
                    (ctx.blocked_world | ctx.workspace.belt_tiles)
                    if "pipe-to-ground" in capabilities.entities
                    else ()
                ),
                owner_player=ctx.mission.spec.owner_player,
                idempotency_prefix=f"{ctx.mission.spec.id}:{ctx.stage.id}",
                fluid_priority=fluid_priority,
                compact_straight_runs=("pipe-to-ground" in capabilities.entities),
            )
            candidates.append((len(actions), fluid_priority, actions, routes))
        except ValueError as exc:
            errors.append(f"{','.join(fluid_priority)}: {exc}")
    if not candidates:
        summary = [
            (
                request.id,
                request.fluid,
                position_tile(request.source),
                position_tile(request.target),
            )
            for request in requests
        ]
        raise MissionStrategyRequired(
            "all bounded fluid route orders failed: "
            + " | ".join(errors)
            + f"; requests={summary}"
        )
    _, _, pipe_actions, route_action_ids = min(
        candidates,
        key=lambda value: (value[0], value[1]),
    )
    ctx.workspace.actions.extend(pipe_actions)
    for action in pipe_actions:
        position = Position.from_dict(action.payload["position"])
        ctx.workspace.occupied.add(position_tile(position))
        entity_name = str(action.payload["entity"])
        ctx.workspace.required[entity_name] += 1
        ctx.workspace.previews.append(
            {
                "name": entity_name,
                "position": position.to_dict(),
                "direction": int(action.payload["direction"]),
                "role": f"fluid:{action.payload['fluid']}",
                "block_id": str(action.payload.get("block_id", "")),
            }
        )
    return route_action_ids


def commission_chemistry_machines(
    ctx: ChemistryPlanContext,
    refinery: RefineryLayout,
    chemistry: ChemicalLayout,
) -> None:
    infrastructure_ids = {action.id for action in ctx.workspace.actions}
    dependency_ids = {
        dependency
        for action in ctx.workspace.actions
        for dependency in action.depends_on
    }
    dependencies = tuple(sorted(infrastructure_ids - dependency_ids))
    specs = [
        (
            action_id,
            position,
            "oil-refinery",
            "basic-oil-processing",
            f"oil-refining-{index + 1:02d}",
        )
        for index, (action_id, position) in enumerate(
            zip(refinery.actions, refinery.positions, strict=False)
        )
    ]
    specs.extend(
        (
            chemistry.actions[output_item][index],
            position,
            "chemical-plant",
            chemistry.recipes[output_item],
            f"chemistry-{output_item}-{index + 1:02d}",
        )
        for output_item in sorted(chemistry.positions)
        for index, position in enumerate(chemistry.positions[output_item])
    )
    for machine_action, position, entity, recipe, block_id in specs:
        action_id = f"commission-{machine_action}"
        ctx.workspace.actions.append(
            PlanAction(
                action_id,
                "set_recipe",
                f"Commission {entity} with {recipe}.",
                {
                    "entity": entity,
                    "position": position.to_dict(),
                    "recipe": recipe,
                    "owner_player": ctx.mission.spec.owner_player,
                    "block_id": block_id,
                },
                depends_on=dependencies,
                preconditions=("approved_revision", "reserved_area"),
                idempotency_key=(f"{ctx.mission.spec.id}:{ctx.stage.id}:{action_id}"),
            )
        )


def assemble_chemistry_plan(
    ctx: ChemistryPlanContext,
    sketch: PlanSketch,
    planner_id: str,
    refinery: RefineryLayout,
    chemistry: ChemicalLayout,
    sources: ChemistrySources,
    routing: ChemistryRouting,
) -> PlanRevision:
    packages = make_work_packages(
        ctx.workspace.actions,
        ctx.catalog,
        routing.power_anchor,
        package_count=2,
    )
    outputs = ctx.sizing["outputs"]
    targets = tuple(
        VerificationTarget(item, rate, rate * 0.9, "final")
        for item, rate in sorted(outputs.items())
    )
    fluid_contracts = [
        {
            "id": request.id,
            "fluid": request.fluid,
            "action_ids": list(routing.pipe_route_actions.get(request.id, ())),
        }
        for request in sorted(sources.fluid_requests, key=lambda value: value.id)
    ]
    verification = VerificationSpec(
        target_item=targets[0].item,
        target_rate_per_minute=targets[0].target_rate_per_minute,
        minimum_rate_per_minute=targets[0].minimum_rate_per_minute,
        targets=targets,
        domain="fluid-chemistry-outputs",
        contracts={
            "endpoints": ctx.output_contracts,
            "fluid_endpoints": list(routing.fluid_output_contracts),
            "fluid_routes": fluid_contracts,
        },
    )
    power_kw = (
        ctx.sizing["refinery_count"] * refinery.machine.energy_usage_kw
        + sum(ctx.sizing["machine_counts"].values()) * chemistry.machine.energy_usage_kw
        + ctx.sizing["pumpjack_count"] * 90
        + (30 if sources.offshore_position is not None else 0)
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
        surface=sketch.surfaces[0],
    )
    return PlanRevision(
        plan_id=f"fc-plan-{ctx.mission.spec.id}-{ctx.stage.id}",
        revision=1,
        goal=goal,
        title=ctx.stage.objective,
        summary=(
            "Deterministic basic-oil and chemical production with dedicated "
            "crude, petroleum, and water networks."
            if sources.offshore_position is not None
            else "Pumpjacks, basic oil refineries and chemical plants on "
            "dedicated crude and petroleum pipe networks."
        ),
        actions=tuple(ctx.workspace.actions),
        entity_previews=tuple(ctx.workspace.previews),
        required_items=dict(ctx.workspace.required),
        acceptance_criteria=(
            "Every fluid route remains dedicated to one approved fluid.",
            "Basic-oil refineries and chemical plants use live unlocked recipes.",
            "Every output buffer remains registered for later stages.",
            "Measured output reaches at least 90 percent of the approved rates.",
        ),
        risk=RiskAssessment(RiskLevel.LOW),
        anchor=ctx.anchor,
        expected_metrics={
            **outputs,
            "petroleum-gas": ctx.sizing["fluid_inputs"]["petroleum-gas"],
            "crude-oil": ctx.sizing["crude_rate"],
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
