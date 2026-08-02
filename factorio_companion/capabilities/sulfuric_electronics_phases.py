from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from itertools import permutations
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
class SulfuricElectronicsContext:
    mission: MissionState
    stage: MissionStage
    snapshot: WorldSnapshot
    catalog: PrototypeCatalog
    infrastructure: ProductionInfrastructure
    capabilities: CapabilitySnapshot
    sizing: dict[str, Any]
    allocations: tuple[InputAllocation, ...]
    site_context: dict[str, Any]
    zone: dict[str, Any]
    chest_name: str
    pole_name: str
    inserter_name: str
    blocked_world: set[tuple[int, int]]
    water_tiles: set[tuple[int, int]]
    crude_points: list[Position]
    anchor: Position
    workspace: FluidBuildWorkspace
    output_contracts: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class SulfuricMachinery:
    refinery_positions: tuple[Position, ...]
    refinery_actions: tuple[str, ...]
    refinery_input_ports: tuple[Position, ...]
    refinery_input_directions: tuple[int, ...]
    refinery_output_ports: tuple[Position, ...]
    refinery_output_directions: tuple[int, ...]
    sulfur_positions: tuple[Position, ...]
    sulfur_actions: tuple[str, ...]
    sulfur_ports: dict[str, tuple[tuple[Position, int], ...]]
    acid_positions: tuple[Position, ...]
    acid_actions: tuple[str, ...]
    acid_water_ports: tuple[tuple[Position, int], ...]
    acid_output_ports: tuple[tuple[Position, int], ...]
    process_positions: dict[str, tuple[Position, ...]]
    process_acid_ports: tuple[tuple[Position, int, str], ...]
    item_trunks: dict[str, tuple[Position, ...]]


@dataclass(frozen=True)
class SulfuricSources:
    pumpjack_positions: tuple[Position, ...]
    offshore_position: Position
    water_port: Position
    fluid_requests: tuple[FluidRouteRequest, ...]


@dataclass(frozen=True)
class SulfuricRouting:
    used_inputs: tuple[InputEndpoint, ...]
    route_action_ids: dict[str, tuple[str, ...]]
    fluid_output_contracts: tuple[dict[str, Any], ...]
    fluid_requests: tuple[FluidRouteRequest, ...]


def sulfuric_output_rates(stage: MissionStage) -> dict[str, float]:
    configured = stage.verification.get("output_rates") or {}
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


def size_sulfuric_electronics(
    stage: MissionStage,
    catalog: PrototypeCatalog,
    infrastructure: ProductionInfrastructure,
    conservative_crude_per_pumpjack: float,
) -> dict[str, Any]:
    outputs = sulfuric_output_rates(stage)
    unsupported = sorted(set(outputs) - {"processing-unit", "battery"})
    if unsupported:
        raise MissionStrategyRequired(
            "sulfuric electronics cannot produce " + ", ".join(unsupported)
        )
    if not outputs:
        raise MissionStrategyRequired("sulfuric electronics has no requested outputs")
    machine_counts, item_inputs, process_acid_rate, power_kw = (
        _size_electronics_outputs(outputs, catalog)
    )
    acid_output_rate = max(
        0.0,
        float(
            (stage.verification.get("fluid_output_rates") or {}).get(
                "sulfuric-acid",
                0,
            )
        ),
    )
    chemistry = _size_acid_chain(
        process_acid_rate + acid_output_rate,
        catalog,
        infrastructure,
    )
    item_inputs["iron-plate"] += chemistry["acid_iron_rate"]
    return {
        "outputs": outputs,
        "machine_counts": machine_counts,
        "acid_count": chemistry["acid_count"],
        "sulfur_count": chemistry["sulfur_count"],
        "refinery_count": chemistry["refinery_count"],
        "pumpjack_count": max(
            1,
            math.ceil(chemistry["crude_rate"] / conservative_crude_per_pumpjack),
        ),
        "crude_rate": chemistry["crude_rate"],
        "petroleum_rate": chemistry["petroleum_rate"],
        "water_rate": chemistry["water_rate"],
        "acid_rate": process_acid_rate + acid_output_rate,
        "process_acid_rate": process_acid_rate,
        "acid_output_rate": acid_output_rate,
        "sulfur_rate": chemistry["sulfur_rate"],
        "item_inputs": dict(item_inputs),
        "estimated_power_kw": (
            power_kw
            + (chemistry["acid_count"] + chemistry["sulfur_count"])
            * infrastructure.machine("chemical-plant").energy_usage_kw
            + chemistry["refinery_count"]
            * infrastructure.machine("oil-refinery").energy_usage_kw
        ),
    }


def _size_electronics_outputs(
    outputs: dict[str, float],
    catalog: PrototypeCatalog,
) -> tuple[dict[str, int], Counter[str], float, float]:
    machine_counts: dict[str, int] = {}
    item_inputs: Counter[str] = Counter()
    process_acid_rate = 0.0
    power_kw = 0.0
    for output_item, output_rate in sorted(outputs.items()):
        recipe = catalog.recipes.get(output_item)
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
        machine = catalog.machine_for_category(recipe.category, "nauvis")
        crafts = output_rate / output.amount
        capacity = machine.crafting_speed * 60 / recipe.energy
        machine_counts[output_item] = math.ceil(crafts / capacity)
        power_kw += machine_counts[output_item] * machine.energy_usage_kw
        for ingredient in recipe.ingredients:
            demand = crafts * ingredient.amount
            if ingredient.type == "fluid":
                if ingredient.name != "sulfuric-acid":
                    raise MissionStrategyRequired(
                        f"{output_item} requires unsupported fluid {ingredient.name}"
                    )
                process_acid_rate += demand
            else:
                item_inputs[ingredient.name] += demand
    return machine_counts, item_inputs, process_acid_rate, power_kw


def _size_acid_chain(
    acid_rate: float,
    catalog: PrototypeCatalog,
    infrastructure: ProductionInfrastructure,
) -> dict[str, float | int]:
    acid_recipe = catalog.recipes.get("sulfuric-acid")
    sulfur_recipe = catalog.recipes.get("sulfur")
    if acid_recipe is None or sulfur_recipe is None:
        raise MissionStrategyRequired("sulfur and sulfuric-acid recipes are required")
    acid_output = next(
        value for value in acid_recipe.products if value.name == "sulfuric-acid"
    )
    acid_crafts = acid_rate / acid_output.amount
    chemical_machine = infrastructure.machine("chemical-plant")
    acid_count = max(
        1,
        math.ceil(
            acid_crafts / (chemical_machine.crafting_speed * 60 / acid_recipe.energy)
        ),
    )
    sulfur_demand = acid_crafts * next(
        value.amount for value in acid_recipe.ingredients if value.name == "sulfur"
    )
    acid_iron_rate = acid_crafts * next(
        value.amount for value in acid_recipe.ingredients if value.name == "iron-plate"
    )
    sulfur_output = next(
        value for value in sulfur_recipe.products if value.name == "sulfur"
    )
    sulfur_crafts = sulfur_demand / sulfur_output.amount
    sulfur_count = max(
        1,
        math.ceil(
            sulfur_crafts
            / (chemical_machine.crafting_speed * 60 / sulfur_recipe.energy)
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
    refinery_recipe = catalog.recipes.get("basic-oil-processing")
    refinery = infrastructure.machine("oil-refinery")
    if refinery_recipe is None:
        raise MissionStrategyRequired("basic-oil-processing is required")
    petroleum_output = next(
        value for value in refinery_recipe.products if value.name == "petroleum-gas"
    )
    petroleum_capacity = (
        petroleum_output.amount * refinery.crafting_speed * 60 / refinery_recipe.energy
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
        "acid_count": acid_count,
        "sulfur_count": sulfur_count,
        "refinery_count": refinery_count,
        "crude_rate": crude_rate,
        "petroleum_rate": petroleum_rate,
        "water_rate": water_rate,
        "sulfur_rate": sulfur_demand,
        "acid_iron_rate": acid_iron_rate,
    }


def prepare_sulfuric_electronics_context(
    mission: MissionState,
    stage: MissionStage,
    snapshot: WorldSnapshot,
    catalog: PrototypeCatalog,
    infrastructure: ProductionInfrastructure,
    capabilities: CapabilitySnapshot,
    conservative_crude_per_pumpjack: float,
) -> SulfuricElectronicsContext:
    sizing = size_sulfuric_electronics(
        stage,
        catalog,
        infrastructure,
        conservative_crude_per_pumpjack,
    )
    allocations = ProceduralPlanner.allocate_inputs(
        infrastructure.endpoints(),
        sizing["item_inputs"],
    )
    site_context = snapshot.site_context or {}
    zone = approved_surface_zone(mission, "nauvis")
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
        position_tile(Position.from_dict(value.get("position")))
        for value in site_context.get("blockers", [])
    }
    blocked_world.update(
        position_tile(Position.from_dict(value.get("position")))
        for value in site_context.get("power_poles", [])
    )
    endpoint_tiles = {
        position_tile(endpoint.position) for endpoint in infrastructure.endpoints()
    }
    water_tiles = site_water_tiles(site_context)
    crude_points = [
        Position.from_dict(value.get("position"))
        for value in site_context.get("resource_samples_by_name", {}).get(
            "crude-oil",
            [],
        )
        if position_in_zone(Position.from_dict(value.get("position")), zone)
    ]
    resource_tiles = {position_tile(value) for value in crude_points}
    leased_endpoints = [
        endpoint
        for endpoint in infrastructure.endpoints()
        if any(
            allocation.endpoint_id == endpoint.id
            and allocation.allocated_rate_per_minute > 0
            for allocation in allocations
        )
    ]
    preferred_anchor = (
        Position(
            sum(endpoint.position.x for endpoint in leased_endpoints)
            / len(leased_endpoints)
            + 64,
            sum(endpoint.position.y for endpoint in leased_endpoints)
            / len(leased_endpoints),
        )
        if leased_endpoints
        else None
    )
    anchor = infrastructure.component_anchor(
        blocked_world | endpoint_tiles | water_tiles | resource_tiles,
        width=112,
        height=72,
        preferred=preferred_anchor,
    )
    workspace = FluidBuildWorkspace(
        mission.spec.owner_player,
        mission.spec.id,
        stage.id,
        blocked_world,
        normalize_positions=True,
        collision_label="sulfuric electronics",
        blocked_label="existing structure blocks sulfuric electronics",
    )
    return SulfuricElectronicsContext(
        mission,
        stage,
        snapshot,
        catalog,
        infrastructure,
        capabilities,
        sizing,
        allocations,
        site_context,
        zone,
        chest_name,
        pole_name,
        inserter_name,
        blocked_world,
        water_tiles,
        crude_points,
        anchor,
        workspace,
    )


def emit_sulfuric_machinery(
    ctx: SulfuricElectronicsContext,
) -> SulfuricMachinery:
    refinery_data = _emit_basic_refineries(ctx)
    sulfur_data = _emit_sulfur_plants(ctx)
    acid_data = _emit_acid_plants(ctx)
    process_positions, process_acid_ports = _emit_electronics_outputs(ctx)
    item_trunks = _emit_electronics_item_trunks(
        ctx,
        acid_data[0],
        process_positions,
    )
    _emit_sulfur_transfer(
        ctx,
        sulfur_data[0],
        sulfur_data[1],
        acid_data[0],
        acid_data[1],
    )
    return SulfuricMachinery(
        *refinery_data,
        *sulfur_data,
        *acid_data,
        process_positions,
        process_acid_ports,
        item_trunks,
    )


def _emit_basic_refineries(
    ctx: SulfuricElectronicsContext,
) -> tuple[
    tuple[Position, ...],
    tuple[str, ...],
    tuple[Position, ...],
    tuple[int, ...],
    tuple[Position, ...],
    tuple[int, ...],
]:
    refinery_machine = ctx.infrastructure.machine("oil-refinery")
    refinery_recipe = ctx.catalog.recipes["basic-oil-processing"]
    positions: list[Position] = []
    actions: list[str] = []
    input_ports: list[Position] = []
    input_directions: list[int] = []
    output_ports: list[Position] = []
    output_directions: list[int] = []
    for index in range(ctx.sizing["refinery_count"]):
        position = ctx.anchor.offset(0, index * 10)
        action_id = ctx.workspace.add_build(
            "oil-refinery",
            position,
            Direction.NORTH,
            "basic-oil-processing",
            f"oil-refining-{index + 1:02d}",
            recipe="basic-oil-processing",
        )
        ctx.workspace.reserve_footprint(position, 2)
        positions.append(position)
        actions.append(action_id)
        port, direction = ctx.infrastructure.recipe_fluid_connection(
            refinery_machine,
            refinery_recipe,
            "crude-oil",
            position,
            production_type="input",
            prefer="west",
        )
        input_ports.append(port)
        input_directions.append(direction)
        port, direction = ctx.infrastructure.recipe_fluid_connection(
            refinery_machine,
            refinery_recipe,
            "petroleum-gas",
            position,
            production_type="output",
            prefer="east",
        )
        output_ports.append(port)
        output_directions.append(direction)
    return (
        tuple(positions),
        tuple(actions),
        tuple(input_ports),
        tuple(input_directions),
        tuple(output_ports),
        tuple(output_directions),
    )


def _emit_sulfur_plants(
    ctx: SulfuricElectronicsContext,
) -> tuple[
    tuple[Position, ...],
    tuple[str, ...],
    dict[str, tuple[tuple[Position, int], ...]],
]:
    chemical_machine = ctx.infrastructure.machine("chemical-plant")
    sulfur_recipe = ctx.catalog.recipes["sulfur"]
    positions: list[Position] = []
    actions: list[str] = []
    ports: dict[str, list[tuple[Position, int]]] = {
        "water": [],
        "petroleum-gas": [],
    }
    for index in range(ctx.sizing["sulfur_count"]):
        position = ctx.anchor.offset(16, index * 8)
        action_id = ctx.workspace.add_build(
            "chemical-plant",
            position,
            Direction.EAST,
            "sulfur",
            f"sulfur-{index + 1:02d}",
            recipe="sulfur",
        )
        ctx.workspace.reserve_footprint(position, 1)
        positions.append(position)
        actions.append(action_id)
        for fluid in ("water", "petroleum-gas"):
            ports[fluid].append(
                ctx.infrastructure.recipe_fluid_connection(
                    chemical_machine,
                    sulfur_recipe,
                    fluid,
                    position,
                    production_type="input",
                    prefer="north" if fluid == "petroleum-gas" else "south",
                    direction=Direction.EAST,
                )
            )
    return (
        tuple(positions),
        tuple(actions),
        {fluid: tuple(values) for fluid, values in ports.items()},
    )


def _emit_acid_plants(
    ctx: SulfuricElectronicsContext,
) -> tuple[
    tuple[Position, ...],
    tuple[str, ...],
    tuple[tuple[Position, int], ...],
    tuple[tuple[Position, int], ...],
]:
    chemical_machine = ctx.infrastructure.machine("chemical-plant")
    acid_recipe = ctx.catalog.recipes["sulfuric-acid"]
    positions: list[Position] = []
    actions: list[str] = []
    water_ports: list[tuple[Position, int]] = []
    output_ports: list[tuple[Position, int]] = []
    for index in range(ctx.sizing["acid_count"]):
        position = ctx.anchor.offset(32, index * 8)
        direction = Direction.WEST
        action_id = ctx.workspace.add_build(
            "chemical-plant",
            position,
            direction,
            "sulfuric-acid",
            f"sulfuric-acid-{index + 1:02d}",
            recipe="sulfuric-acid",
        )
        ctx.workspace.reserve_footprint(position, 1)
        positions.append(position)
        actions.append(action_id)
        water_ports.append(
            ctx.infrastructure.recipe_fluid_connection(
                chemical_machine,
                acid_recipe,
                "water",
                position,
                production_type="input",
                prefer="south",
                direction=direction,
            )
        )
        output_ports.append(
            ctx.infrastructure.recipe_fluid_connection(
                chemical_machine,
                acid_recipe,
                "sulfuric-acid",
                position,
                production_type="output",
                prefer="east",
                direction=direction,
            )
        )
    return (
        tuple(positions),
        tuple(actions),
        tuple(water_ports),
        tuple(output_ports),
    )


def _emit_electronics_outputs(
    ctx: SulfuricElectronicsContext,
) -> tuple[
    dict[str, tuple[Position, ...]],
    tuple[tuple[Position, int, str], ...],
]:
    process_positions: dict[str, tuple[Position, ...]] = {}
    process_acid_ports: list[tuple[Position, int, str]] = []
    row_y = {
        "battery": ctx.anchor.y,
        "processing-unit": ctx.anchor.y + 24,
    }
    for output_item in sorted(ctx.sizing["outputs"]):
        recipe = ctx.catalog.recipes[output_item]
        machine = ctx.catalog.machine_for_category(recipe.category, "nauvis")
        positions: list[Position] = []
        for index in range(ctx.sizing["machine_counts"][output_item]):
            position = Position(
                ctx.anchor.x + 48 + index * 8,
                row_y[output_item],
            )
            block_id = f"{output_item}-{index + 1:02d}"
            direction = Direction.WEST if output_item == "battery" else Direction.NORTH
            action_id = ctx.workspace.add_build(
                machine.name,
                position,
                direction,
                output_item,
                block_id,
                recipe=recipe.name,
            )
            ctx.workspace.reserve_footprint(position, 1)
            positions.append(position)
            process_acid_ports.append(
                (
                    *ctx.infrastructure.recipe_fluid_connection(
                        machine,
                        recipe,
                        "sulfuric-acid",
                        position,
                        production_type="input",
                        prefer="south",
                        direction=direction,
                    ),
                    action_id,
                )
            )
            _emit_electronics_output_buffer(
                ctx,
                output_item,
                index + 1,
                position,
                block_id,
                action_id,
            )
        process_positions[output_item] = tuple(positions)
    return process_positions, tuple(process_acid_ports)


def _emit_electronics_output_buffer(
    ctx: SulfuricElectronicsContext,
    output_item: str,
    index: int,
    machine_position: Position,
    block_id: str,
    machine_action: str,
) -> None:
    output_inserter = ctx.workspace.add_build(
        ctx.inserter_name,
        machine_position.offset(2, 0),
        Direction.WEST,
        f"output:{output_item}",
        block_id,
        depends_on=(machine_action,),
    )
    chest_position = machine_position.offset(3, 0)
    output_chest = ctx.workspace.add_build(
        ctx.chest_name,
        chest_position,
        Direction.NORTH,
        f"buffer:{output_item}",
        block_id,
        depends_on=(output_inserter,),
    )
    endpoint_id = (
        f"fc-mission-input-{ctx.mission.spec.id}-"
        f"{ctx.stage.id}-{output_item}-{index:02d}"
    )
    register_id = f"register-{output_item}-{index:02d}"
    per_machine_rate = (
        ctx.sizing["outputs"][output_item] / ctx.sizing["machine_counts"][output_item]
    )
    ctx.workspace.actions.append(
        PlanAction(
            register_id,
            "register_input",
            f"Register {output_item} output.",
            {
                "endpoint_id": endpoint_id,
                "entity": ctx.chest_name,
                "item": output_item,
                "rate_per_minute": per_machine_rate,
                "position": chest_position.to_dict(),
                "owner_player": ctx.mission.spec.owner_player,
                "block_id": block_id,
            },
            depends_on=(output_chest,),
            idempotency_key=(f"{ctx.mission.spec.id}:{ctx.stage.id}:{register_id}"),
        )
    )
    ctx.output_contracts.append(
        {
            "endpoint_id": endpoint_id,
            "item": output_item,
            "rate_per_minute": per_machine_rate,
            "position": chest_position.to_dict(),
        }
    )


def _emit_electronics_item_trunks(
    ctx: SulfuricElectronicsContext,
    acid_positions: tuple[Position, ...],
    process_positions: dict[str, tuple[Position, ...]],
) -> dict[str, tuple[Position, ...]]:
    trunks: dict[str, tuple[Position, ...]] = {}
    if acid_positions:
        _emit_horizontal_trunk(
            ctx,
            trunks,
            "iron-plate",
            (*acid_positions, *process_positions.get("battery", ())),
            ctx.anchor.y - 3,
        )
    _emit_horizontal_trunk(
        ctx,
        trunks,
        "copper-plate",
        process_positions.get("battery", ()),
        ctx.anchor.y + 3,
        side="south",
    )
    _emit_horizontal_trunk(
        ctx,
        trunks,
        "electronic-circuit",
        process_positions.get("processing-unit", ()),
        ctx.anchor.y + 27,
        side="south",
    )
    _emit_horizontal_trunk(
        ctx,
        trunks,
        "advanced-circuit",
        process_positions.get("processing-unit", ()),
        ctx.anchor.y + 28,
        long_handed=True,
        side="south",
    )
    return trunks


def _emit_horizontal_trunk(
    ctx: SulfuricElectronicsContext,
    trunks: dict[str, tuple[Position, ...]],
    item: str,
    centers: tuple[Position, ...],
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
        math.floor(ctx.anchor.x) + 104,
    )
    trunk_positions: list[Position] = []
    for tile_x in range(left, right + 1):
        belt_position = Position(tile_x + 0.5, belt_y)
        ctx.workspace.add_build(
            "transport-belt",
            belt_position,
            Direction.EAST,
            f"input:{item}",
            f"input-{item}",
        )
        trunk_positions.append(belt_position)
    trunks[item] = tuple(trunk_positions)
    for center in centers:
        machine_action = next(
            action.id
            for action in ctx.workspace.actions
            if action.type == "build"
            and action.payload.get("recipe")
            and position_tile(Position.from_dict(action.payload.get("position")))
            == position_tile(center)
        )
        inserter_x = center.x + (1 if long_handed else 0)
        inserter_y = center.y - 2 if side == "north" else center.y + 2
        ctx.workspace.add_build(
            "long-handed-inserter" if long_handed else ctx.inserter_name,
            Position(inserter_x, inserter_y),
            Direction.NORTH if side == "north" else Direction.SOUTH,
            f"feed:{item}",
            f"input-{item}",
            depends_on=(machine_action,),
        )


def _emit_sulfur_transfer(
    ctx: SulfuricElectronicsContext,
    sulfur_positions: tuple[Position, ...],
    sulfur_actions: tuple[str, ...],
    acid_positions: tuple[Position, ...],
    acid_actions: tuple[str, ...],
) -> None:
    sulfur_source = sulfur_positions[0]
    acid_target = acid_positions[0]
    previous = ctx.workspace.add_build(
        ctx.inserter_name,
        sulfur_source.offset(2, 0),
        Direction.WEST,
        "output:sulfur",
        "sulfur-transfer",
        depends_on=(sulfur_actions[0],),
    )
    for tile_x in range(
        math.floor(sulfur_source.x) + 3,
        math.floor(acid_target.x) - 2,
    ):
        previous = ctx.workspace.add_build(
            "transport-belt",
            Position(tile_x + 0.5, sulfur_source.y),
            Direction.EAST,
            "route:sulfur",
            "sulfur-transfer",
            depends_on=(previous,),
        )
    ctx.workspace.add_build(
        ctx.inserter_name,
        acid_target.offset(-2, 0),
        Direction.WEST,
        "feed:sulfur",
        "sulfur-transfer",
        depends_on=(acid_actions[0], previous),
    )


def emit_sulfuric_sources(
    ctx: SulfuricElectronicsContext,
    machinery: SulfuricMachinery,
) -> SulfuricSources:
    pumpjack_positions = ctx.infrastructure.select_crude_wells(
        ctx.crude_points,
        ctx.sizing["pumpjack_count"],
        (ctx.blocked_world | ctx.workspace.occupied | ctx.workspace.belt_tiles),
        reference=ctx.anchor,
    )
    pumpjack_spec = ctx.catalog.entities["pumpjack"]
    pumpjack_ports: list[tuple[Position, int, str]] = []
    for index, position in enumerate(pumpjack_positions, start=1):
        action_id = ctx.workspace.add_build(
            "pumpjack",
            position,
            Direction.NORTH,
            "extract:crude-oil",
            f"crude-oil-{index:02d}",
        )
        ctx.workspace.reserve_footprint(position, 1)
        port, direction = ctx.infrastructure.entity_fluid_connection(
            pumpjack_spec,
            position,
            Direction.NORTH,
            "output",
            "north",
        )
        pumpjack_ports.append((port, direction, action_id))
    offshore_position, offshore_direction = _select_sulfuric_offshore(
        ctx,
        machinery,
    )
    offshore_action = ctx.workspace.add_build(
        "offshore-pump",
        offshore_position,
        offshore_direction,
        "extract:water",
        "water-intake",
    )
    water_port, water_direction = ctx.infrastructure.entity_fluid_connection(
        ctx.catalog.entities["offshore-pump"],
        offshore_position,
        offshore_direction,
        "output",
        "nearest",
    )
    requests = _sulfuric_fluid_requests(
        ctx,
        machinery,
        tuple(pumpjack_ports),
        offshore_action,
        water_port,
        water_direction,
    )
    return SulfuricSources(
        tuple(pumpjack_positions),
        offshore_position,
        water_port,
        requests,
    )


def _select_sulfuric_offshore(
    ctx: SulfuricElectronicsContext,
    machinery: SulfuricMachinery,
) -> tuple[Position, int]:
    placement = min(
        (
            value
            for value in ctx.site_context.get("offshore_pump_placements", [])
            if position_in_zone(
                Position.from_dict(value.get("position")),
                ctx.zone,
            )
        ),
        key=lambda value: (
            distance_squared(
                Position.from_dict(value.get("position")),
                machinery.acid_positions[0],
            ),
            float(value.get("position", {}).get("y", 0)),
            float(value.get("position", {}).get("x", 0)),
            int(value.get("direction", 0)),
        ),
    )
    return (
        Position.from_dict(placement.get("position")),
        int(placement.get("direction", Direction.NORTH)),
    )


def _sulfuric_fluid_requests(
    ctx: SulfuricElectronicsContext,
    machinery: SulfuricMachinery,
    pumpjack_ports: tuple[tuple[Position, int, str], ...],
    offshore_action: str,
    water_port: Position,
    water_direction: int,
) -> tuple[FluidRouteRequest, ...]:
    requests: list[FluidRouteRequest] = []
    _append_sulfuric_crude_requests(
        ctx,
        machinery,
        pumpjack_ports,
        requests,
    )
    _append_petroleum_requests(ctx, machinery, requests)
    _append_sulfuric_water_requests(
        ctx,
        machinery,
        offshore_action,
        water_port,
        water_direction,
        requests,
    )
    _append_acid_requests(ctx, machinery, requests)
    return tuple(requests)


def _append_sulfuric_crude_requests(
    ctx: SulfuricElectronicsContext,
    machinery: SulfuricMachinery,
    pumpjack_ports: tuple[tuple[Position, int, str], ...],
    requests: list[FluidRouteRequest],
) -> None:
    for index, (port, direction, action_id) in enumerate(
        pumpjack_ports,
        start=1,
    ):
        refinery_index = min(
            range(len(machinery.refinery_input_ports)),
            key=lambda value: (
                distance_squared(port, machinery.refinery_input_ports[value]),
                value,
            ),
        )
        requests.append(
            FluidRouteRequest(
                f"crude-source-{index:02d}",
                "crude-oil",
                port,
                machinery.refinery_input_ports[refinery_index],
                source_dependency=action_id,
                target_dependency=machinery.refinery_actions[refinery_index],
                block_id="crude-trunk",
                source_clearance=ctx.infrastructure.port_clearance(
                    port,
                    direction,
                ),
                target_clearance=ctx.infrastructure.port_clearance(
                    machinery.refinery_input_ports[refinery_index],
                    machinery.refinery_input_directions[refinery_index],
                ),
            )
        )


def _append_petroleum_requests(
    ctx: SulfuricElectronicsContext,
    machinery: SulfuricMachinery,
    requests: list[FluidRouteRequest],
) -> None:
    petroleum_hub = machinery.refinery_output_ports[0]
    for index in range(1, len(machinery.refinery_output_ports)):
        requests.append(
            FluidRouteRequest(
                f"petroleum-source-{index + 1:02d}",
                "petroleum-gas",
                machinery.refinery_output_ports[index],
                petroleum_hub,
                source_dependency=machinery.refinery_actions[index],
                target_dependency=machinery.refinery_actions[0],
                block_id="petroleum-trunk",
                source_clearance=ctx.infrastructure.port_clearance(
                    machinery.refinery_output_ports[index],
                    machinery.refinery_output_directions[index],
                ),
                target_clearance=ctx.infrastructure.port_clearance(
                    petroleum_hub,
                    machinery.refinery_output_directions[0],
                ),
            )
        )
    for index, ((port, direction), action_id) in enumerate(
        zip(
            machinery.sulfur_ports["petroleum-gas"],
            machinery.sulfur_actions,
            strict=False,
        ),
        start=1,
    ):
        requests.append(
            FluidRouteRequest(
                f"petroleum-consumer-{index:02d}",
                "petroleum-gas",
                petroleum_hub,
                port,
                source_dependency=machinery.refinery_actions[0],
                target_dependency=action_id,
                block_id="petroleum-trunk",
                source_clearance=ctx.infrastructure.port_clearance(
                    petroleum_hub,
                    machinery.refinery_output_directions[0],
                ),
                target_clearance=ctx.infrastructure.port_clearance(
                    port,
                    direction,
                ),
            )
        )


def _append_sulfuric_water_requests(
    ctx: SulfuricElectronicsContext,
    machinery: SulfuricMachinery,
    offshore_action: str,
    water_port: Position,
    water_direction: int,
    requests: list[FluidRouteRequest],
) -> None:
    consumers = [
        *(
            (port, direction, action_id)
            for (port, direction), action_id in zip(
                machinery.sulfur_ports["water"],
                machinery.sulfur_actions,
                strict=False,
            )
        ),
        *(
            (port, direction, action_id)
            for (port, direction), action_id in zip(
                machinery.acid_water_ports,
                machinery.acid_actions,
                strict=False,
            )
        ),
    ]
    for index, (port, direction, action_id) in enumerate(consumers, start=1):
        requests.append(
            FluidRouteRequest(
                f"water-consumer-{index:02d}",
                "water",
                water_port,
                port,
                source_dependency=offshore_action,
                target_dependency=action_id,
                block_id="water-trunk",
                source_clearance=ctx.infrastructure.port_clearance(
                    water_port,
                    water_direction,
                ),
                target_clearance=ctx.infrastructure.port_clearance(
                    port,
                    direction,
                ),
            )
        )


def _append_acid_requests(
    ctx: SulfuricElectronicsContext,
    machinery: SulfuricMachinery,
    requests: list[FluidRouteRequest],
) -> None:
    acid_hub, acid_direction = machinery.acid_output_ports[0]
    for index, (port, direction, action_id) in enumerate(
        machinery.process_acid_ports,
        start=1,
    ):
        requests.append(
            FluidRouteRequest(
                f"acid-consumer-{index:02d}",
                "sulfuric-acid",
                acid_hub,
                port,
                source_dependency=machinery.acid_actions[0],
                target_dependency=action_id,
                block_id="sulfuric-acid-trunk",
                source_clearance=ctx.infrastructure.port_clearance(
                    acid_hub,
                    acid_direction,
                ),
                target_clearance=ctx.infrastructure.port_clearance(
                    port,
                    direction,
                ),
            )
        )


def route_sulfuric_networks(
    ctx: SulfuricElectronicsContext,
    machinery: SulfuricMachinery,
    sources: SulfuricSources,
) -> SulfuricRouting:
    fluid_leg_tiles = {
        position_tile(position)
        for request in sources.fluid_requests
        for position in (
            request.source,
            request.target,
            *request.source_clearance,
            *request.target_clearance,
        )
    }
    local_collisions = sorted(fluid_leg_tiles & ctx.workspace.belt_tiles)
    if local_collisions:
        raise MissionStrategyRequired(
            "local ingredient belts overlap fluidbox clearance at "
            + ", ".join(f"{x},{y}" for x, y in local_collisions)
        )
    fluid_escape_tiles = _fluid_escape_tiles(
        sources.fluid_requests,
        fluid_leg_tiles,
    )
    used_inputs = ctx.infrastructure.route_registered_items(
        ctx.sizing["item_inputs"],
        ctx.allocations,
        {item: list(positions) for item, positions in machinery.item_trunks.items()},
        ctx.blocked_world | ctx.water_tiles | fluid_escape_tiles,
        ctx.workspace.occupied,
        ctx.workspace.belt_tiles,
        ctx.workspace.add_build,
        ctx.inserter_name,
    )
    pipe_actions, route_action_ids = _select_sulfuric_pipe_routes(
        ctx,
        sources,
    )
    _append_sulfuric_pipe_actions(ctx, pipe_actions)
    fluid_output_contracts = append_managed_fluid_outputs(
        ctx.workspace.actions,
        {"sulfuric-acid": ctx.sizing["acid_output_rate"]},
        ctx.mission,
        ctx.stage,
    )
    return SulfuricRouting(
        tuple(used_inputs),
        route_action_ids,
        tuple(fluid_output_contracts),
        sources.fluid_requests,
    )


def _fluid_escape_tiles(
    requests: tuple[FluidRouteRequest, ...],
    fluid_leg_tiles: set[tuple[int, int]],
) -> set[tuple[int, int]]:
    escape_tiles = set(fluid_leg_tiles)
    for request in requests:
        for position in (
            (
                request.source_clearance[-1]
                if request.source_clearance
                else request.source
            ),
            (
                request.target_clearance[-1]
                if request.target_clearance
                else request.target
            ),
        ):
            tile_x, tile_y = position_tile(position)
            escape_tiles.update(
                {
                    (tile_x + 1, tile_y),
                    (tile_x - 1, tile_y),
                    (tile_x, tile_y + 1),
                    (tile_x, tile_y - 1),
                }
            )
    return escape_tiles


def _select_sulfuric_pipe_routes(
    ctx: SulfuricElectronicsContext,
    sources: SulfuricSources,
) -> tuple[tuple[PlanAction, ...], dict[str, tuple[str, ...]]]:
    water_escape = _water_escape_tiles(sources.water_port)
    candidates: list[
        tuple[
            int,
            tuple[str, ...],
            tuple[PlanAction, ...],
            dict[str, tuple[str, ...]],
        ]
    ] = []
    errors: list[str] = []
    fluids = tuple(sorted({request.fluid for request in sources.fluid_requests}))
    for priority in ((), *permutations(fluids)):
        try:
            pipe_actions, route_ids = compile_fluid_pipe_routes(
                sources.fluid_requests,
                blocked_tiles=(
                    ctx.blocked_world
                    | ctx.workspace.occupied
                    | ctx.workspace.belt_tiles
                    | (ctx.water_tiles - water_escape)
                    | mission_zone_boundary_tiles(ctx.zone)
                ),
                underground_crossing_tiles=(
                    ctx.workspace.belt_tiles
                    if "pipe-to-ground" in ctx.capabilities.entities
                    else ()
                ),
                owner_player=ctx.mission.spec.owner_player,
                idempotency_prefix=(f"{ctx.mission.spec.id}:{ctx.stage.id}"),
                fluid_priority=priority,
                compact_straight_runs=("pipe-to-ground" in ctx.capabilities.entities),
            )
            candidates.append((len(pipe_actions), priority, pipe_actions, route_ids))
        except ValueError as exc:
            errors.append(f"{','.join(priority)}: {exc}")
    if not candidates:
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
        candidates,
        key=lambda value: (value[0], value[1]),
    )
    return pipe_actions, route_action_ids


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


def _append_sulfuric_pipe_actions(
    ctx: SulfuricElectronicsContext,
    actions: tuple[PlanAction, ...],
) -> None:
    for action in actions:
        ctx.workspace.actions.append(action)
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


def power_and_validate_sulfuric(
    ctx: SulfuricElectronicsContext,
    machinery: SulfuricMachinery,
    sources: SulfuricSources,
) -> Position:
    power_targets = [
        *((position, 2.0) for position in machinery.refinery_positions),
        *((position, 1.0) for position in machinery.sulfur_positions),
        *((position, 1.0) for position in machinery.acid_positions),
        *(
            (position, 1.0)
            for positions in machinery.process_positions.values()
            for position in positions
        ),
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
            "sulfuric-electronics geometry leaves the approved zone at "
            f"{position.x:g},{position.y:g} ({outside[0].id})"
        )
    return power_anchor


def assemble_sulfuric_electronics_plan(
    ctx: SulfuricElectronicsContext,
    sketch: PlanSketch,
    planner_id: str,
    routing: SulfuricRouting,
    power_anchor: Position,
) -> PlanRevision:
    packages = make_work_packages(
        ctx.workspace.actions,
        ctx.catalog,
        power_anchor,
        package_count=2,
    )
    targets = tuple(
        VerificationTarget(item, rate, rate * 0.9, "final")
        for item, rate in sorted(ctx.sizing["outputs"].items())
    )
    verification = VerificationSpec(
        targets[0].item,
        targets[0].target_rate_per_minute,
        targets[0].minimum_rate_per_minute,
        targets=targets,
        domain="sulfuric-electronics-outputs",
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
    quote = {
        "materials": dict(ctx.workspace.required),
        "power_kw": ctx.sizing["estimated_power_kw"],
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
            "Basic oil, sulfur, and sulfuric-acid cells feeding measured "
            "electronics outputs from leased solid-item contracts."
        ),
        actions=tuple(ctx.workspace.actions),
        entity_previews=tuple(ctx.workspace.previews),
        required_items=dict(ctx.workspace.required),
        acceptance_criteria=(
            "Crude oil and water feed dedicated verified fluid networks.",
            "Sulfuric acid reaches every approved electronics machine.",
            "Processing-unit and battery buffers remain registered.",
            "Measured outputs reach at least 90 percent of their quotes.",
        ),
        risk=RiskAssessment(RiskLevel.LOW),
        anchor=ctx.anchor,
        expected_metrics={
            **ctx.sizing["outputs"],
            "sulfuric-acid": ctx.sizing["acid_output_rate"],
            "estimated_power_kw": ctx.sizing["estimated_power_kw"],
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
