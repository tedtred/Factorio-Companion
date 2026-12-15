from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any

from factorio_companion.blueprint_ir import BlueprintEntity, BlueprintIR, BlueprintPort
from factorio_companion.bootstrap.blueprints import (
    combine_ir,
    trim_route_endpoint_overlaps,
)
from factorio_companion.bootstrap.geometry import (
    bounds_area,
    distance,
    entity_intersects_tiles,
    entity_tiles,
    point_in_site,
    rotate,
    tile,
)
from factorio_companion.bootstrap.plans import (
    bootstrap_goal,
    bootstrap_work_package,
    mission_stage,
)
from factorio_companion.bootstrap.power_geometry import (
    compact_powered_lab,
    starter_power_fluid_guard_tiles,
    validate_starter_power_fluid_networks,
)
from factorio_companion.bootstrap.types import (
    DEFAULT_DEPOT_STOCK,
    FRESH_BOOTSTRAP_PLANNER_VERSION,
    STEAM_FUEL_DELIVERY_STEP,
    STEAM_FUEL_OPERATING_TARGET,
    STEAM_FUEL_PRIME,
    STEAM_FUEL_RESERVE,
    BootstrapSite,
    FreshBootstrapError,
)
from factorio_companion.domain.gameplay import InputEndpoint
from factorio_companion.domain.mission import MissionState
from factorio_companion.domain.planning import PlanAction, PlanRevision
from factorio_companion.geometry.fluid_routing import fluid_connection_points
from factorio_companion.geometry_emitters import emit_port_connection
from factorio_companion.geometry_templates import (
    BlueprintActionCompiler,
    GeometryTemplateError,
    GeometryTemplateRegistry,
    make_layout_contract,
)
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import PrototypeCatalog


@dataclass(frozen=True)
class _PowerCandidate:
    score: tuple[float, int, int, int, str]
    ir: BlueprintIR
    instances: tuple[Any, ...]
    routes: tuple[dict[str, Any], ...]


def _compile_power_candidate(
    mission: MissionState,
    site: BootstrapSite,
    catalog: PrototypeCatalog,
    registry: GeometryTemplateRegistry,
    steam_spec,
    pump: BlueprintEntity,
    pump_output: Position,
    pump_output_direction: int,
    steam_anchor: Position,
    depot_anchor: Position,
    rotation: int,
    blockers: set[tuple[int, int]],
    *,
    include_lab: bool,
) -> tuple[BlueprintIR, tuple[Any, ...], tuple[dict[str, Any], ...]]:
    steam_instance, steam_ir = registry.instantiate(
        steam_spec.id,
        "fresh-steam",
        steam_anchor,
        catalog,
        rotation=rotation,
        block_id="bootstrap-power",
        capability_fingerprint=mission.capability_fingerprint,
    )
    depot_instance, depot_ir = registry.instantiate(
        "starter-depot-v1",
        "fresh-depot",
        depot_anchor,
        catalog,
        rotation=rotation,
        block_id="bootstrap-depot",
        capability_fingerprint=mission.capability_fingerprint,
    )
    water_port = next(
        value for value in steam_ir.ports if value.id.endswith("water-input")
    )
    occupied = entity_tiles((*steam_ir.entities, *depot_ir.entities))
    occupied.discard(tile(water_port.position))
    occupied.discard(tile(pump_output))
    route = emit_port_connection(
        "fresh-water-route",
        BlueprintPort(
            "fresh-water-source",
            "fluid",
            "output",
            pump_output,
            pump_output_direction,
            3600,
            "water",
        ),
        replace(water_port, material_name="water"),
        entity_name="pipe",
        entity_type="pipe",
        item_name="pipe",
        blocked_tiles=(
            blockers | occupied | starter_power_fluid_guard_tiles(steam_ir.entities)
        ),
        maximum_tiles=math.ceil(
            1.5
            * (
                abs(pump_output.x - water_port.position.x)
                + abs(pump_output.y - water_port.position.y)
            )
            + 12
        ),
        capability_fingerprint=mission.capability_fingerprint,
    )
    route = trim_route_endpoint_overlaps(
        route,
        (pump, *steam_ir.entities, *depot_ir.entities),
    )
    component_entities = (
        pump,
        *steam_ir.entities,
        *depot_ir.entities,
        *route.entities,
    )
    extra_entities = [pump]
    if include_lab:
        extra_entities.append(
            compact_powered_lab(component_entities, site, blockers, catalog)
        )
    combined = combine_ir(
        "fresh-bootstrap-power",
        (steam_ir, depot_ir, route),
        extra_entities=tuple(extra_entities),
        capability_fingerprint=mission.capability_fingerprint,
    )
    validate_starter_power_fluid_networks(combined)
    combined.validate(catalog).require()
    routes = (
        {
            "id": "fresh-water-route",
            "material_kind": "fluid",
            "material_name": "water",
            "tile_count": len(route.entities),
        },
    )
    return combined, (steam_instance, depot_instance), routes


def _select_power_candidate(
    mission: MissionState,
    site: BootstrapSite,
    site_context: dict[str, Any],
    catalog: PrototypeCatalog,
    registry: GeometryTemplateRegistry,
    *,
    include_lab: bool,
    clear_wrecks: bool,
    steam_blocks: int,
) -> tuple[_PowerCandidate, set[tuple[int, int]]]:
    pump_record = site.offshore_pump
    pump_position = Position.from_dict(pump_record.get("position"))
    pump_direction = int(pump_record.get("direction", Direction.NORTH))
    pump_spec = catalog.entities.get("offshore-pump")
    if pump_spec is None or not pump_spec.available:
        raise FreshBootstrapError("offshore pump is not currently placeable")
    output_points = fluid_connection_points(
        pump_spec,
        pump_position,
        direction=pump_direction,
        production_type="output",
    )
    if not output_points:
        raise FreshBootstrapError("offshore pump has no exported output port")
    pump_output, pump_output_direction = output_points[0]
    steam_spec = registry.get(
        "steam-one-boiler-two-engine-v1"
        if steam_blocks == 1
        else "steam-two-boiler-four-engine-v1"
    )
    water_port_data = next(
        value for value in steam_spec.ports if value["id"] == "water-input"
    )
    blockers = _power_blockers(site_context, clear_wrecks)
    pump = BlueprintEntity(
        "fresh-offshore-pump",
        "offshore-pump",
        pump_position,
        pump_direction,
        entity_type=pump_spec.type,
        width=pump_spec.width,
        height=pump_spec.height,
        metadata={
            "item": pump_spec.item,
            "template_role": "water-source",
            "block_id": "bootstrap-power",
            "legal_fluid_connection_positions": [pump_output.to_dict()],
        },
    )
    candidates: list[_PowerCandidate] = []
    rejected: Counter[str] = Counter()
    for rotation in steam_spec.rotations:
        relative = rotate(Position.from_dict(water_port_data["position"]), rotation)
        for distance_tiles in (6, 10, 14, 18, 22):
            for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0)):
                target = Position(
                    pump_output.x + dx * distance_tiles,
                    pump_output.y + dy * distance_tiles,
                )
                steam_anchor = Position(target.x - relative.x, target.y - relative.y)
                if not point_in_site(steam_anchor, site):
                    continue
                depot_distance = 7 if steam_blocks == 1 else 16
                for depot_dx, depot_dy in (
                    (0, depot_distance),
                    (0, -depot_distance),
                    (depot_distance, 0),
                    (-depot_distance, 0),
                ):
                    depot_anchor = Position(
                        steam_anchor.x + depot_dx,
                        steam_anchor.y + depot_dy,
                    )
                    try:
                        combined, instances, routes = _compile_power_candidate(
                            mission,
                            site,
                            catalog,
                            registry,
                            steam_spec,
                            pump,
                            pump_output,
                            pump_output_direction,
                            steam_anchor,
                            depot_anchor,
                            rotation,
                            blockers,
                            include_lab=include_lab,
                        )
                    except (
                        FreshBootstrapError,
                        GeometryTemplateError,
                        ValueError,
                    ) as exc:
                        rejected[f"{type(exc).__name__}: {exc}"] += 1
                        continue
                    if any(
                        entity_intersects_tiles(entity, blockers)
                        for entity in combined.entities
                        if entity.id != pump.id
                    ):
                        rejected[
                            "compiled entity footprint intersects a hard blocker"
                        ] += 1
                        continue
                    score = (
                        combined.bounds.width * combined.bounds.height,
                        routes[0]["tile_count"],
                        int(rotation),
                        distance_tiles,
                        combined.fingerprint,
                    )
                    candidates.append(
                        _PowerCandidate(score, combined, instances, routes)
                    )
    if not candidates:
        diagnostics = "; ".join(
            f"{reason} ({count})" for reason, count in rejected.most_common(5)
        )
        raise FreshBootstrapError(
            "no compact steam/depot template fits the surveyed shoreline"
            + (f": {diagnostics}" if diagnostics else "")
        )
    return min(candidates, key=lambda value: value.score), blockers


def _power_blockers(
    site_context: dict[str, Any],
    clear_wrecks: bool,
) -> set[tuple[int, int]]:
    from factorio_companion.bootstrap.environment import hard_blocked_tiles

    return hard_blocked_tiles(
        site_context,
        allow_neutral_wrecks=clear_wrecks,
    )


def _prioritize_power_actions(
    actions: list[PlanAction],
    steam_blocks: int,
) -> list[PlanAction]:
    if steam_blocks != 2:
        return actions
    water_sources = [
        value
        for value in actions
        if value.type == "build"
        and value.payload.get("template_role") == "water-source"
    ]
    water_route = sorted(
        (
            value
            for value in actions
            if value.type == "build"
            and value.payload.get("template_role") == "inter-port-route"
        ),
        key=lambda value: value.id,
        reverse=True,
    )
    early_buffers = sorted(
        (
            value
            for value in actions
            if value.type == "build"
            and value.payload.get("template_role") in {"fuel-buffer", "fuel-reserve"}
        ),
        key=lambda value: (
            float(value.payload["position"]["y"]),
            float(value.payload["position"]["x"]),
            value.id,
        ),
    )
    prioritized_ids = {
        value.id for value in (*water_sources, *water_route, *early_buffers)
    }
    return [
        *water_sources,
        *water_route,
        *early_buffers,
        *(value for value in actions if value.id not in prioritized_ids),
    ]


def _fuel_action_groups(
    mission: MissionState,
    bootstrap_id: str,
    actions: list[PlanAction],
    steam_blocks: int,
) -> tuple[list[tuple[str, str, PlanAction, PlanAction]], PlanAction, Position]:
    stage = mission_stage(mission, "power")
    boiler_actions = sorted(
        (
            value
            for value in actions
            if value.type == "build" and value.payload.get("template_role") == "boiler"
        ),
        key=lambda value: (
            float(value.payload["position"]["y"]),
            float(value.payload["position"]["x"]),
            value.id,
        ),
    )
    buffer_actions = sorted(
        (
            value
            for value in actions
            if value.type == "build"
            and value.payload.get("template_role") in {"fuel-buffer", "fuel-reserve"}
        ),
        key=lambda value: (
            float(value.payload["position"]["y"]),
            float(value.payload["position"]["x"]),
            value.id,
        ),
    )
    if len(boiler_actions) != steam_blocks or len(buffer_actions) != steam_blocks:
        raise FreshBootstrapError(
            "compact power template boiler and fuel-buffer counts do not match "
            "its declared capacity"
        )
    depot_action = next(
        value
        for value in actions
        if value.type == "build"
        and value.payload.get("template_role") == "supply-depot"
    )
    depot_position = Position.from_dict(depot_action.payload["position"])
    groups: list[tuple[str, str, PlanAction, PlanAction]] = []
    for index, (boiler_action, buffer_action) in enumerate(
        zip(boiler_actions, buffer_actions, strict=True), 1
    ):
        suffix = "" if index == 1 else f"-{index:02d}"
        buffer_position = Position.from_dict(buffer_action.payload["position"])
        boiler_position = Position.from_dict(boiler_action.payload["position"])
        fuel_action = PlanAction(
            f"bootstrap-stock-power-fuel-buffer{suffix}",
            "transfer_inventory",
            "Stock the approved persistent steam-power fuel buffer.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": "power",
                "position": buffer_position.to_dict(),
                "source_kind": "worker",
                "destination_kind": "entity",
                "destination_entity": "wooden-chest",
                "destination_position": buffer_position.to_dict(),
                "destination_inventory": "chest",
                "items": {"coal": STEAM_FUEL_RESERVE - STEAM_FUEL_PRIME},
            },
            depends_on=(buffer_action.id,),
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:stock-power-fuel-buffer{suffix}"
            ),
        )
        prime_action = PlanAction(
            f"bootstrap-prime-power-boiler{suffix}",
            "transfer_inventory",
            "Prime the approved boiler while the persistent fuel line starts.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": "power",
                "position": boiler_position.to_dict(),
                "source_kind": "worker",
                "destination_kind": "entity",
                "destination_entity": "boiler",
                "destination_position": boiler_position.to_dict(),
                "destination_inventory": "fuel",
                "items": {"coal": STEAM_FUEL_PRIME},
            },
            depends_on=(boiler_action.id, fuel_action.id),
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:prime-power-boiler{suffix}"
            ),
        )
        groups.append((buffer_action.id, boiler_action.id, fuel_action, prime_action))
    return groups, depot_action, depot_position


def power_egress_gate(
    actions: list[PlanAction],
    depot_position: Position,
    ir: BlueprintIR,
    blockers: set[tuple[int, int]],
) -> tuple[PlanAction, Position]:
    water_pipes = [
        action
        for action in actions
        if action.type == "build"
        and action.payload.get("entity") == "pipe"
        and action.payload.get("template_role") == "water-input"
    ]
    horizontal: dict[float, list[PlanAction]] = {}
    vertical: dict[float, list[PlanAction]] = {}
    for action in water_pipes:
        position = Position.from_dict(action.payload.get("position"))
        horizontal.setdefault(position.y, []).append(action)
        vertical.setdefault(position.x, []).append(action)
    occupied = entity_tiles(ir.entities)
    candidates: list[tuple[tuple[float, float, str], PlanAction, Position]] = []
    for axis, groups in (("horizontal", horizontal), ("vertical", vertical)):
        for actions_on_line in groups.values():
            if len(actions_on_line) < 5:
                continue
            ordered = sorted(
                actions_on_line,
                key=lambda action: (
                    float(action.payload["position"]["x"])
                    if axis == "horizontal"
                    else float(action.payload["position"]["y"]),
                    action.id,
                ),
            )
            midpoint = Position(
                sum(float(action.payload["position"]["x"]) for action in ordered)
                / len(ordered),
                sum(float(action.payload["position"]["y"]) for action in ordered)
                / len(ordered),
            )
            for gate_action in ordered[1:-1]:
                gate = Position.from_dict(gate_action.payload.get("position"))
                if axis == "horizontal":
                    normal_x = 0
                    normal_y = 1 if depot_position.y > gate.y else -1
                else:
                    normal_x = 1 if depot_position.x > gate.x else -1
                    normal_y = 0
                occupied_without_gate = occupied - {tile(gate)}
                corridor = [
                    Position(
                        gate.x + normal_x * distance_tiles,
                        gate.y + normal_y * distance_tiles,
                    )
                    for distance_tiles in (1, 2, 3)
                ]
                if any(
                    tile(position) in (occupied_without_gate | blockers)
                    for position in corridor
                ):
                    continue
                egress = corridor[-1]
                score = (
                    distance(egress, depot_position),
                    distance(gate, midpoint),
                    gate_action.id,
                )
                candidates.append((score, gate_action, egress))
    if not candidates:
        raise FreshBootstrapError(
            "compact power template has no deterministic physical construction egress"
        )
    _, gate_action, egress = min(candidates, key=lambda value: value[0])
    return gate_action, egress


def _insert_power_transfers(
    mission: MissionState,
    bootstrap_id: str,
    actions: list[PlanAction],
    groups: list[tuple[str, str, PlanAction, PlanAction]],
    depot_action: PlanAction,
    depot_position: Position,
    ir: BlueprintIR,
    blockers: set[tuple[int, int]],
    steam_blocks: int,
) -> tuple[list[PlanAction], PlanAction]:
    stage = mission_stage(mission, "power")
    register_action = PlanAction(
        "bootstrap-register-depot",
        "register_supply",
        "Register the approved wooden chest as worker supply.",
        {
            "bootstrap_id": bootstrap_id,
            "bootstrap_phase": "power",
            "position": depot_position.to_dict(),
            "entity": "wooden-chest",
        },
        depends_on=(depot_action.id,),
        idempotency_key=f"{mission.spec.id}:{stage.id}:register-depot",
    )
    if steam_blocks == 2:
        for buffer_action_id, _, fuel_action, _ in groups:
            index = next(
                index
                for index, value in enumerate(actions)
                if value.id == buffer_action_id
            )
            actions[index + 1 : index + 1] = [fuel_action]
        for _, boiler_action_id, _, prime_action in groups:
            index = next(
                index
                for index, value in enumerate(actions)
                if value.id == boiler_action_id
            )
            actions[index + 1 : index + 1] = [prime_action]
        gate_action, egress_position = power_egress_gate(
            actions, depot_position, ir, blockers
        )
        actions.remove(gate_action)
        egress_action = PlanAction(
            "bootstrap-exit-power-block",
            "move_to",
            "Walk out through the temporary power-block access gate.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": "power",
                "position": egress_position.to_dict(),
                "purpose": "construction-egress",
                "gate_action_id": gate_action.id,
            },
            mutates_world=False,
            depends_on=((actions[-1].id,) if actions else ()),
            idempotency_key=f"{mission.spec.id}:{stage.id}:exit-power-block",
        )
        gate_action = replace(
            gate_action,
            depends_on=tuple(
                dict.fromkeys((*gate_action.depends_on, egress_action.id))
            ),
        )
        register_action = replace(
            register_action,
            depends_on=tuple(
                dict.fromkeys((*register_action.depends_on, gate_action.id))
            ),
        )
        actions.extend((egress_action, gate_action, register_action))
    else:
        actions.extend(
            (
                *(
                    action
                    for _, _, fuel_action, prime_action in groups
                    for action in (fuel_action, prime_action)
                ),
                register_action,
            )
        )
    return actions, register_action


def compile_power_layout(
    mission: MissionState,
    bootstrap_id: str,
    site: BootstrapSite,
    site_context: dict[str, Any],
    catalog: PrototypeCatalog,
    *,
    world_profile_fingerprint: str,
    seed: int,
    depot_stock: dict[str, int] | None = None,
    include_lab: bool = True,
    clear_wrecks: bool = False,
    steam_blocks: int = 1,
    registry: GeometryTemplateRegistry | None = None,
) -> PlanRevision:
    stage = mission_stage(mission, "power")
    registry = registry or GeometryTemplateRegistry.load_default()
    if steam_blocks not in {1, 2}:
        raise FreshBootstrapError(
            "fresh bootstrap supports one or two compact steam blocks"
        )
    selected, blockers = _select_power_candidate(
        mission,
        site,
        site_context,
        catalog,
        registry,
        include_lab=include_lab,
        clear_wrecks=clear_wrecks,
        steam_blocks=steam_blocks,
    )
    contract = make_layout_contract(
        selected.ir,
        registry,
        selected.instances,
        capability_fingerprint=mission.capability_fingerprint,
        world_profile_fingerprint=world_profile_fingerprint,
        site_context=site_context,
        seed=seed,
        routes=selected.routes,
        production_core_bounds=dict(site.bounds),
        catalog=catalog,
    )
    compiled = BlueprintActionCompiler().compile(
        selected.ir,
        bootstrap_goal(mission, stage, "power"),
        catalog,
        contract,
        title="Compact steam power and starter depot",
        summary=(
            "Build the repository-owned "
            f"{steam_blocks}-boiler/{steam_blocks * 2}-engine template, "
            "route live water, and register the starter depot."
        ),
        package_count=1,
    )
    actions = _prioritize_power_actions(list(compiled.actions), steam_blocks)
    groups, depot_action, depot_position = _fuel_action_groups(
        mission, bootstrap_id, actions, steam_blocks
    )
    actions, register_action = _insert_power_transfers(
        mission,
        bootstrap_id,
        actions,
        groups,
        depot_action,
        depot_position,
        selected.ir,
        blockers,
        steam_blocks,
    )
    stock = dict(DEFAULT_DEPOT_STOCK if depot_stock is None else depot_stock)
    if stock:
        actions.append(
            PlanAction(
                "bootstrap-stock-depot",
                "transfer_inventory",
                "Transfer the projected construction stock into the depot.",
                {
                    "bootstrap_id": bootstrap_id,
                    "bootstrap_phase": "power",
                    "position": depot_position.to_dict(),
                    "source_kind": "worker",
                    "destination_kind": "entity",
                    "destination_entity": "wooden-chest",
                    "destination_position": depot_position.to_dict(),
                    "destination_inventory": "chest",
                    "items": stock,
                },
                depends_on=(register_action.id,),
                idempotency_key=f"{mission.spec.id}:{stage.id}:stock-depot",
            )
        )
    package = bootstrap_work_package(
        "bootstrap-power-package", actions, dict(compiled.required_items)
    )
    return replace(
        compiled,
        actions=tuple(actions),
        work_packages=(package,),
        mission_id=mission.spec.id,
        mission_stage_id=stage.id,
        mission_envelope_hash=mission.envelope.envelope_hash,
        mission_quote={
            "materials": dict(compiled.required_items),
            "power_kw": 0,
            "area_tiles": bounds_area(selected.ir.bounds),
            "capability_fingerprint": mission.capability_fingerprint,
            "strategy_id": FRESH_BOOTSTRAP_PLANNER_VERSION,
            "construction_order": (
                "shoreline-first-v4" if steam_blocks == 2 else "template-order-v1"
            ),
        },
        planner_version=FRESH_BOOTSTRAP_PLANNER_VERSION,
    )


def fuel_buffer_geometry(
    entity_previews: tuple[dict[str, Any], ...],
) -> tuple[Position, Position, int]:
    fuel_belts = tuple(
        value
        for value in entity_previews
        if value.get("role") == "fuel-belt" and value.get("name") == "transport-belt"
    )
    if not fuel_belts:
        raise FreshBootstrapError("stored power plan has no typed fuel-belt geometry")
    directions = {int(value.get("direction", Direction.NORTH)) for value in fuel_belts}
    if len(directions) != 1:
        raise FreshBootstrapError(
            "stored power fuel belt is not a single directed lane"
        )
    direction = next(iter(directions))
    steps = {
        int(Direction.NORTH): (0, -1),
        int(Direction.EAST): (1, 0),
        int(Direction.SOUTH): (0, 1),
        int(Direction.WEST): (-1, 0),
    }
    if direction not in steps:
        raise FreshBootstrapError(
            f"stored power fuel belt has invalid direction {direction}"
        )
    dx, dy = steps[direction]
    positions = {Position.from_dict(value.get("position")) for value in fuel_belts}
    sources = tuple(
        sorted(
            (
                value
                for value in positions
                if Position(value.x - dx, value.y - dy) not in positions
            ),
            key=lambda value: (value.y, value.x),
        )
    )
    if len(sources) != 1:
        raise FreshBootstrapError(
            "stored power fuel belt must have exactly one upstream end"
        )
    source = sources[0]
    loader = Position(source.x - dx, source.y - dy)
    buffer = Position(source.x - 2 * dx, source.y - 2 * dy)
    return buffer, loader, (direction + 8) % 16


def power_plan_has_fuel_buffer(plan: PlanRevision) -> bool:
    return any(
        value.get("role") == "fuel-buffer" and value.get("name") == "wooden-chest"
        for value in plan.entity_previews
    )


def compile_power_fuel_buffer(
    mission: MissionState,
    bootstrap_id: str,
    power_plan: PlanRevision,
    site: BootstrapSite,
    site_context: dict[str, Any],
    catalog: PrototypeCatalog,
    *,
    world_profile_fingerprint: str,
    seed: int,
    registry: GeometryTemplateRegistry | None = None,
) -> PlanRevision:
    stage = mission_stage(mission, "plates")
    registry = registry or GeometryTemplateRegistry.load_default()
    buffer_position, loader_position, direction = fuel_buffer_geometry(
        power_plan.entity_previews
    )
    fuel_inserter = next(
        (
            value
            for value in power_plan.entity_previews
            if value.get("role") == "fuel-inserter"
            and value.get("name") == "burner-inserter"
        ),
        None,
    )
    boiler = next(
        (
            value
            for value in power_plan.entity_previews
            if value.get("role") == "boiler" and value.get("name") == "boiler"
        ),
        None,
    )
    if fuel_inserter is None or boiler is None:
        raise FreshBootstrapError(
            "stored power plan is missing typed boiler fuel geometry"
        )
    ir = BlueprintIR(
        "Persistent bootstrap steam fuel buffer retrofit",
        entities=(
            BlueprintEntity(
                "bootstrap-power-fuel-buffer",
                "wooden-chest",
                buffer_position,
                entity_type="container",
                metadata={
                    "item": "wooden-chest",
                    "block_id": "bootstrap-power",
                    "template_role": "fuel-buffer",
                },
            ),
            BlueprintEntity(
                "bootstrap-power-fuel-loader",
                "burner-inserter",
                loader_position,
                direction,
                entity_type="inserter",
                metadata={
                    "item": "burner-inserter",
                    "block_id": "bootstrap-power",
                    "template_role": "fuel-loader",
                    "depends_on": ["bootstrap-power-fuel-buffer"],
                },
            ),
        ),
        capability_fingerprint=mission.capability_fingerprint,
    )
    ir.validate(catalog).require()
    contract = make_layout_contract(
        ir,
        registry,
        (),
        capability_fingerprint=mission.capability_fingerprint,
        world_profile_fingerprint=world_profile_fingerprint,
        site_context=site_context,
        seed=seed,
        routes=(
            {
                "id": "bootstrap-power-fuel-buffer-route",
                "material_kind": "item",
                "material_name": "coal",
                "tile_count": 0,
            },
        ),
        production_core_bounds=dict(site.bounds),
        catalog=catalog,
    )
    compiled = BlueprintActionCompiler().compile(
        ir,
        bootstrap_goal(mission, stage, "power-fuel-buffer"),
        catalog,
        contract,
        title="Persistent bootstrap steam fuel buffer",
        summary=(
            "Attach a chest-fed burner inserter to the stored power plan's "
            "typed fuel-belt input."
        ),
        package_count=1,
    )
    actions = list(compiled.actions)
    buffer_action = next(
        value
        for value in actions
        if value.payload.get("template_role") == "fuel-buffer"
    )
    stored_fuel_direction = int(fuel_inserter.get("direction", Direction.NORTH))
    correct_fuel_action = PlanAction(
        "bootstrap-correct-power-fuel-inserter",
        "set_direction",
        "Correct the stored boiler fuel inserter orientation.",
        {
            "bootstrap_id": bootstrap_id,
            "bootstrap_phase": "power",
            "entity": "burner-inserter",
            "position": dict(fuel_inserter["position"]),
            "expected_direction": stored_fuel_direction,
            "direction": (stored_fuel_direction + 8) % 16,
        },
        idempotency_key=(f"{mission.spec.id}:{stage.id}:correct-power-fuel-inserter"),
    )
    actions.append(
        PlanAction(
            "bootstrap-stock-power-fuel-buffer",
            "transfer_inventory",
            "Stock the persistent steam-power fuel reserve.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": "power",
                "position": buffer_position.to_dict(),
                "source_kind": "worker",
                "destination_kind": "entity",
                "destination_entity": "wooden-chest",
                "destination_position": buffer_position.to_dict(),
                "destination_inventory": "chest",
                "items": {"coal": STEAM_FUEL_RESERVE},
            },
            depends_on=(buffer_action.id,),
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:retrofit-power-fuel-buffer"
            ),
        )
    )
    actions.append(correct_fuel_action)
    actions.append(
        PlanAction(
            "bootstrap-prime-power-boiler",
            "transfer_inventory",
            "Prime the boiler from its persistent fuel buffer.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": "power",
                "position": dict(boiler["position"]),
                "source_kind": "entity",
                "source_entity": "wooden-chest",
                "source_position": buffer_position.to_dict(),
                "source_inventory": "chest",
                "destination_kind": "entity",
                "destination_entity": "boiler",
                "destination_position": dict(boiler["position"]),
                "destination_inventory": "fuel",
                "items": {"coal": STEAM_FUEL_PRIME},
            },
            depends_on=(
                buffer_action.id,
                "bootstrap-stock-power-fuel-buffer",
                correct_fuel_action.id,
            ),
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:prime-retrofit-power-boiler"
            ),
        )
    )
    package = bootstrap_work_package(
        "bootstrap-power-fuel-buffer-package",
        actions,
        dict(compiled.required_items),
    )
    return replace(
        compiled,
        plan_id=f"fc-plan-{mission.spec.id}-{stage.id}-power-fuel-buffer",
        actions=tuple(actions),
        work_packages=(package,),
        mission_id=mission.spec.id,
        mission_stage_id=stage.id,
        mission_envelope_hash=mission.envelope.envelope_hash,
        mission_quote={
            "materials": dict(compiled.required_items),
            "power_kw": 0,
            "area_tiles": bounds_area(ir.bounds),
            "capability_fingerprint": mission.capability_fingerprint,
            "strategy_id": FRESH_BOOTSTRAP_PLANNER_VERSION,
        },
        planner_version=FRESH_BOOTSTRAP_PLANNER_VERSION,
    )


def compile_power_direction_repair(
    mission: MissionState,
    bootstrap_id: str,
    power_plan: PlanRevision,
    site: BootstrapSite,
    site_context: dict[str, Any],
    catalog: PrototypeCatalog,
    *,
    world_profile_fingerprint: str,
    seed: int,
    registry: GeometryTemplateRegistry | None = None,
) -> PlanRevision:
    stage = mission_stage(mission, "plates")
    registry = registry or GeometryTemplateRegistry.load_default()
    buffer_position, loader_position, loader_direction = fuel_buffer_geometry(
        power_plan.entity_previews
    )
    fuel_inserter = next(
        (
            value
            for value in power_plan.entity_previews
            if value.get("role") == "fuel-inserter"
            and value.get("name") == "burner-inserter"
        ),
        None,
    )
    boiler = next(
        (
            value
            for value in power_plan.entity_previews
            if value.get("role") == "boiler" and value.get("name") == "boiler"
        ),
        None,
    )
    if fuel_inserter is None or boiler is None:
        raise FreshBootstrapError(
            "stored power plan is missing typed boiler fuel geometry"
        )
    stored_fuel_direction = int(fuel_inserter.get("direction", Direction.NORTH))
    actions = (
        PlanAction(
            "bootstrap-correct-power-buffer-loader",
            "set_direction",
            "Correct the persistent fuel-buffer loader orientation.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": "power",
                "entity": "burner-inserter",
                "position": loader_position.to_dict(),
                "expected_direction": (loader_direction + 8) % 16,
                "direction": loader_direction,
            },
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:correct-power-buffer-loader"
            ),
        ),
        PlanAction(
            "bootstrap-correct-power-fuel-inserter",
            "set_direction",
            "Correct the stored boiler fuel inserter orientation.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": "power",
                "entity": "burner-inserter",
                "position": dict(fuel_inserter["position"]),
                "expected_direction": stored_fuel_direction,
                "direction": (stored_fuel_direction + 8) % 16,
            },
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:correct-power-fuel-inserter"
            ),
        ),
        PlanAction(
            "bootstrap-prime-power-boiler",
            "transfer_inventory",
            "Prime the boiler from its persistent fuel buffer.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": "power",
                "position": dict(boiler["position"]),
                "source_kind": "entity",
                "source_entity": "wooden-chest",
                "source_position": buffer_position.to_dict(),
                "source_inventory": "chest",
                "destination_kind": "entity",
                "destination_entity": "boiler",
                "destination_position": dict(boiler["position"]),
                "destination_inventory": "fuel",
                "items": {"coal": STEAM_FUEL_PRIME},
            },
            depends_on=(
                "bootstrap-correct-power-buffer-loader",
                "bootstrap-correct-power-fuel-inserter",
            ),
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:prime-repaired-power-boiler"
            ),
        ),
    )
    ir = BlueprintIR(
        "Bootstrap steam fuel direction repair",
        capability_fingerprint=mission.capability_fingerprint,
    )
    contract = make_layout_contract(
        ir,
        registry,
        (),
        capability_fingerprint=mission.capability_fingerprint,
        world_profile_fingerprint=world_profile_fingerprint,
        site_context=site_context,
        seed=seed,
        production_core_bounds=dict(site.bounds),
        catalog=catalog,
    )
    package = bootstrap_work_package(
        "bootstrap-power-direction-repair-package", actions, {}
    )
    return PlanRevision(
        plan_id=f"fc-plan-{mission.spec.id}-{stage.id}-power-direction-repair",
        revision=1,
        goal=bootstrap_goal(mission, stage, "power-direction-repair"),
        title="Bootstrap steam fuel direction repair",
        summary=(
            "Correct both persisted burner-inserter directions and prime the "
            "boiler from the approved fuel buffer."
        ),
        actions=actions,
        acceptance_criteria=(
            "The buffer loader moves coal toward the boiler.",
            "The boiler fuel inserter moves coal into the boiler.",
            "The boiler receives its deterministic prime.",
        ),
        anchor=loader_position,
        planner_version=FRESH_BOOTSTRAP_PLANNER_VERSION,
        work_packages=(package,),
        revision_schema=6,
        mission_id=mission.spec.id,
        mission_stage_id=stage.id,
        mission_envelope_hash=mission.envelope.envelope_hash,
        mission_quote={
            "materials": {},
            "power_kw": 0,
            "area_tiles": 0,
            "capability_fingerprint": mission.capability_fingerprint,
            "strategy_id": FRESH_BOOTSTRAP_PLANNER_VERSION,
        },
        layout_contract=contract,
    )


def compile_power_fuel_delivery(
    mission: MissionState,
    bootstrap_id: str,
    power_plan: PlanRevision,
    coal_endpoint: InputEndpoint,
    site: BootstrapSite,
    site_context: dict[str, Any],
    catalog: PrototypeCatalog,
    *,
    world_profile_fingerprint: str,
    seed: int,
    target_count: int = STEAM_FUEL_OPERATING_TARGET,
    registry: GeometryTemplateRegistry | None = None,
) -> PlanRevision:
    if coal_endpoint.item != "coal" or coal_endpoint.unit_number <= 0:
        raise FreshBootstrapError(
            "steam fuel delivery requires an authoritative coal chest endpoint"
        )
    if target_count <= 0 or target_count > 800:
        raise FreshBootstrapError(
            "steam fuel delivery target must fit one wooden chest"
        )
    fuel_buffers = tuple(
        sorted(
            (
                value
                for value in power_plan.entity_previews
                if value.get("role") == "fuel-buffer"
                and value.get("name") == "wooden-chest"
            ),
            key=lambda value: (
                float(value["position"]["y"]),
                float(value["position"]["x"]),
            ),
        )
    )
    if not fuel_buffers:
        raise FreshBootstrapError(
            "stored power plan has no approved wooden fuel buffer"
        )
    stage = mission_stage(mission, "plates")
    source_position = coal_endpoint.position
    actions: list[PlanAction] = []
    routes: list[dict[str, Any]] = []
    previous_delivery_id = ""
    for index, fuel_buffer in enumerate(fuel_buffers, 1):
        suffix = "" if index == 1 else f"-{index:02d}"
        buffer_position = Position.from_dict(fuel_buffer.get("position"))
        # Carry the coal in small loads first. Waiting at the mine for the
        # whole target takes longer than the priming fuel lasts on maps where
        # the mine is far from the boilers, and once the boilers go out the
        # electric drills stop and the wait never ends.
        for trip in range(1, (target_count - 1) // STEAM_FUEL_DELIVERY_STEP + 1):
            trip_suffix = f"{suffix}-trip-{trip:02d}"
            early_withdraw = PlanAction(
                f"bootstrap-withdraw-operating-coal{trip_suffix}",
                "transfer_inventory",
                "Withdraw one load of coal from powered extraction.",
                {
                    "bootstrap_id": bootstrap_id,
                    "bootstrap_phase": "plates",
                    "position": source_position.to_dict(),
                    "source_kind": "entity",
                    "source_unit_number": coal_endpoint.unit_number,
                    "source_position": source_position.to_dict(),
                    "source_inventory": "chest",
                    "destination_kind": "worker",
                    "items": {"coal": STEAM_FUEL_DELIVERY_STEP},
                    "wait_for_items": True,
                    "source_endpoint_id": coal_endpoint.id,
                },
                depends_on=(
                    (previous_delivery_id,) if previous_delivery_id else ()
                ),
                idempotency_key=(
                    f"{mission.spec.id}:{stage.id}:"
                    f"withdraw-operating-coal{trip_suffix}"
                ),
            )
            early_deliver = PlanAction(
                f"bootstrap-deliver-operating-coal{trip_suffix}",
                "transfer_inventory",
                "Deliver one load of coal to the persistent steam buffer.",
                {
                    "bootstrap_id": bootstrap_id,
                    "bootstrap_phase": "plates",
                    "position": buffer_position.to_dict(),
                    "source_kind": "worker",
                    "destination_kind": "entity",
                    "destination_entity": "wooden-chest",
                    "destination_position": buffer_position.to_dict(),
                    "destination_inventory": "chest",
                    "items": {"coal": STEAM_FUEL_DELIVERY_STEP},
                },
                depends_on=(early_withdraw.id,),
                idempotency_key=(
                    f"{mission.spec.id}:{stage.id}:"
                    f"deliver-operating-coal{trip_suffix}"
                ),
            )
            actions.extend((early_withdraw, early_deliver))
            previous_delivery_id = early_deliver.id
        withdraw = PlanAction(
            f"bootstrap-withdraw-operating-coal{suffix}",
            "transfer_inventory",
            "Withdraw the operating coal target from powered extraction.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": "plates",
                "position": source_position.to_dict(),
                "source_kind": "entity",
                "source_unit_number": coal_endpoint.unit_number,
                "source_position": source_position.to_dict(),
                "source_inventory": "chest",
                "destination_kind": "worker",
                "items": {"coal": target_count},
                "destination_target_counts": True,
                "wait_for_items": True,
                "source_endpoint_id": coal_endpoint.id,
            },
            depends_on=((previous_delivery_id,) if previous_delivery_id else ()),
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:withdraw-operating-coal{suffix}"
            ),
        )
        deliver = PlanAction(
            f"bootstrap-deliver-operating-coal{suffix}",
            "transfer_inventory",
            "Deliver mined coal to the approved persistent steam buffer.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": "plates",
                "position": buffer_position.to_dict(),
                "source_kind": "worker",
                "destination_kind": "entity",
                "destination_entity": "wooden-chest",
                "destination_position": buffer_position.to_dict(),
                "destination_inventory": "chest",
                "items": {"coal": target_count},
                "destination_target_counts": True,
            },
            depends_on=(withdraw.id,),
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:deliver-operating-coal{suffix}"
            ),
        )
        actions.extend((withdraw, deliver))
        previous_delivery_id = deliver.id
        routes.append(
            {
                "id": (
                    "bootstrap-worker-coal-delivery"
                    if index == 1
                    else f"bootstrap-worker-coal-delivery{suffix}"
                ),
                "material_kind": "item",
                "material_name": "coal",
                "tile_count": math.ceil(
                    math.dist(
                        (source_position.x, source_position.y),
                        (buffer_position.x, buffer_position.y),
                    )
                ),
            }
        )
    ir = BlueprintIR(
        "Physical bootstrap steam fuel delivery",
        capability_fingerprint=mission.capability_fingerprint,
    )
    registry = registry or GeometryTemplateRegistry.load_default()
    contract = make_layout_contract(
        ir,
        registry,
        (),
        capability_fingerprint=mission.capability_fingerprint,
        world_profile_fingerprint=world_profile_fingerprint,
        site_context=site_context,
        seed=seed,
        routes=tuple(routes),
        production_core_bounds=dict(site.bounds),
        catalog=catalog,
    )
    package = bootstrap_work_package(
        "bootstrap-power-fuel-delivery-package", actions, {}
    )
    return PlanRevision(
        plan_id=f"fc-plan-{mission.spec.id}-{stage.id}-power-fuel-delivery",
        revision=1,
        goal=bootstrap_goal(mission, stage, "power-fuel-delivery"),
        title="Physical bootstrap steam fuel delivery",
        summary=(
            "Move machine-produced coal from its authoritative mining buffer "
            "to the approved steam-power buffer before sustained construction."
        ),
        actions=tuple(actions),
        acceptance_criteria=(
            "Coal is withdrawn only from the approved powered mining endpoint.",
            "The persistent fuel buffer reaches its deterministic target.",
            "Retries do not overfill or duplicate coal.",
        ),
        anchor=Position.from_dict(fuel_buffers[0].get("position")),
        planner_version=FRESH_BOOTSTRAP_PLANNER_VERSION,
        work_packages=(package,),
        revision_schema=6,
        mission_id=mission.spec.id,
        mission_stage_id=stage.id,
        mission_envelope_hash=mission.envelope.envelope_hash,
        mission_quote={
            "materials": {},
            "power_kw": 0,
            "area_tiles": 0,
            "capability_fingerprint": mission.capability_fingerprint,
            "strategy_id": FRESH_BOOTSTRAP_PLANNER_VERSION,
        },
        layout_contract=contract,
    )
