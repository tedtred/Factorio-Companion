from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any

from factorio_companion.capabilities.production_infrastructure import (
    ProductionInfrastructure,
)
from factorio_companion.capabilities.site_support import (
    approved_surface_zone,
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
    position_in_zone as _position_in_zone,
)
from factorio_companion.capabilities.site_support import (
    position_tile as _position_tile,
)
from factorio_companion.capabilities.site_support import (
    preview_area as _preview_area,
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
    MaterialFlow,
    PlanAction,
    PlanRevision,
    ProductionBlock,
    VerificationSpec,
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
    InputEndpoint,
    RiskAssessment,
)
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.planning.packages import (
    make_work_packages as _make_work_packages,
)
from factorio_companion.planning.types import MissingInputError


class RocketConstructionCapabilityPlanner:
    id = "nauvis-rocket-construction-v1"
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
        if domain != "rocket-construction":
            reasons.append(
                f"domain {domain or 'unspecified'} is not rocket construction"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the rocket-construction compiler supports Nauvis only")
        try:
            recipe, machine, requirements, _ = self._sizing()
            ProceduralPlanner.allocate_inputs(
                self.infrastructure.endpoints(),
                requirements,
            )
        except (
            MissionStrategyRequired,
            MissingInputError,
            ValueError,
        ) as exc:
            reasons.append(str(exc))
            return False, tuple(dict.fromkeys(reasons))
        if recipe.name not in capabilities.recipes:
            reasons.append(f"recipe {recipe.name} is not currently unlocked")
        if machine.name not in capabilities.entities:
            reasons.append(f"{machine.name} is not currently placeable")
        for entity in ("transport-belt", "fast-inserter"):
            if entity not in capabilities.entities:
                reasons.append(f"{entity} is not currently placeable")
        if not select_pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        silo_item = self.catalog.items.get(machine.item)
        if silo_item is None or not silo_item.available:
            reasons.append(f"placement item {machine.item} is not currently available")
        if not self._silo_endpoints(machine.item):
            reasons.append("no registered rocket-silo construction item is available")
        zone = approved_surface_zone(self.mission, "nauvis")
        if not any(
            _position_in_zone(Position.from_dict(value.get("position")), zone)
            for value in (self.snapshot.site_context or {}).get("power_poles", [])
        ):
            reasons.append("rocket construction has no in-zone power anchor")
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
            score=920 - len(plan.actions) / 1000,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def _silo_endpoints(self, item: str) -> tuple[InputEndpoint, ...]:
        return tuple(
            endpoint
            for endpoint in self.infrastructure.endpoints(item)
            if endpoint.unit_number > 0
        )

    def _sizing(self) -> tuple[Any, Any, dict[str, float], float]:
        recipe = self.catalog.recipes.get("rocket-part")
        if recipe is None or not recipe.enabled:
            raise MissionStrategyRequired(
                "rocket-part is not a currently enabled recipe"
            )
        products = [
            product
            for product in recipe.products
            if product.name == "rocket-part"
            and product.type == "item"
            and product.probability == 1
            and product.amount > 0
        ]
        ingredients = [
            ingredient
            for ingredient in recipe.ingredients
            if ingredient.type == "item" and ingredient.amount > 0
        ]
        if (
            len(products) != 1
            or len(ingredients) == 0
            or len(ingredients) > 3
            or len(ingredients) != len(recipe.ingredients)
        ):
            raise MissionStrategyRequired(
                "rocket-part must be a deterministic item-only recipe with "
                "one to three ingredients"
            )
        machine = self.catalog.machines.get("rocket-silo")
        if (
            machine is None
            or not machine.available
            or recipe.category not in machine.categories
        ):
            raise MissionStrategyRequired(
                "rocket-silo is not a currently available rocket-part machine"
            )
        part_rate = float(
            self.stage.verification.get(
                "rocket_part_rate_per_minute",
                10.0,
            )
        )
        if part_rate <= 0:
            raise MissionStrategyRequired(
                "rocket construction requires a positive part rate"
            )
        requirements = {
            ingredient.name: (part_rate * ingredient.amount / products[0].amount)
            for ingredient in ingredients
        }
        return recipe, machine, requirements, part_rate

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        recipe, machine, requirements, part_rate = self._sizing()
        allocations = ProceduralPlanner.allocate_inputs(
            self.infrastructure.endpoints(),
            requirements,
        )
        silo_endpoint = self._silo_endpoints(machine.item)[0]
        context = self.snapshot.site_context or {}
        zone = approved_surface_zone(self.mission, "nauvis")
        pole_name = select_pole_name(capabilities)
        if not pole_name:
            raise MissionStrategyRequired(
                "rocket construction requires an electric pole"
            )

        (
            blocked_world,
            endpoints,
            used_allocations,
            anchor,
            silo_position,
        ) = prepare_rocket_construction_site(
            context,
            self.infrastructure,
            tuple(allocations),
            silo_endpoint,
        )
        endpoint_tiles = {_position_tile(endpoint.position) for endpoint in endpoints}
        workspace = RocketBuildWorkspace(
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
        belt_action_at = workspace.belt_action_at
        add_build = workspace.add_build
        silo_action = add_build(
            machine.name,
            silo_position,
            Direction.NORTH,
            "recipe:rocket-part",
            "rocket-parts",
            recipe=recipe.name,
        )
        silo_tile_x, silo_tile_y = _position_tile(silo_position)
        occupied.update(
            (x, y)
            for x in range(silo_tile_x - 4, silo_tile_x + 5)
            for y in range(silo_tile_y - 4, silo_tile_y + 5)
        )

        ordered_ingredients = sorted(
            requirements,
            key=lambda item: (-requirements[item], item),
        )
        port_templates = (
            (
                "north",
                tuple(silo_position.offset(0, -12 + offset) for offset in range(7)),
                silo_position.offset(0, -5),
                Direction.NORTH,
                Direction.SOUTH,
            ),
            (
                "west",
                tuple(silo_position.offset(-12 + offset, 0) for offset in range(7)),
                silo_position.offset(-5, 0),
                Direction.WEST,
                Direction.EAST,
            ),
            (
                "south",
                tuple(silo_position.offset(0, 12 - offset) for offset in range(7)),
                silo_position.offset(0, 5),
                Direction.SOUTH,
                Direction.NORTH,
            ),
        )
        port_by_item: dict[str, dict[str, Any]] = {}
        targets: dict[str, list[Position]] = {}
        feed_action_by_item: dict[str, str] = {}
        local_action_ids: list[str] = [silo_action]
        for index, item in enumerate(ordered_ingredients):
            (
                port_name,
                trunk_positions,
                inserter_position,
                inserter_direction,
                belt_direction,
            ) = port_templates[index]
            port_id = f"rocket-parts-port-{index + 1:02d}-{item}"
            trunk_actions = [
                add_build(
                    "transport-belt",
                    belt_position,
                    belt_direction,
                    f"input:{item}",
                    "rocket-parts",
                )
                for belt_position in trunk_positions
            ]
            feed_belt_position = trunk_positions[-1]
            feed_action = add_build(
                "fast-inserter",
                inserter_position,
                inserter_direction,
                f"feed:{item}",
                "rocket-parts",
                depends_on=(silo_action, trunk_actions[-1]),
            )
            local_action_ids.extend((*trunk_actions, feed_action))
            targets[item] = [trunk_positions[0]]
            feed_action_by_item[item] = feed_action
            port_by_item[item] = {
                "id": port_id,
                "item": item,
                "rate_per_minute": requirements[item],
                "kind": port_name,
                "position": feed_belt_position.to_dict(),
            }

        used_inputs = self.infrastructure.route_registered_items(
            requirements,
            allocations,
            targets,
            blocked_world | endpoint_tiles,
            occupied,
            belt_tiles,
            add_build,
            "fast-inserter",
        )
        allocation_by_endpoint = {
            allocation.endpoint_id: allocation for allocation in used_allocations
        }
        material_flows = compile_rocket_material_flows(
            actions,
            tuple(used_inputs),
            used_allocations,
            port_by_item,
            feed_action_by_item,
            belt_action_at,
        )
        power_targets = [
            (silo_position, 4.0),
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
            key=lambda position: (
                _distance_squared(position, silo_position),
                position.y,
                position.x,
            ),
        )
        self.infrastructure.add_power_network(
            power_targets,
            power_anchor,
            pole_name,
            blocked_world,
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
                "rocket-construction geometry leaves the approved zone at "
                f"{position.x:g},{position.y:g} ({outside[0].id})"
            )

        plan = assemble_rocket_construction_plan(
            self.mission,
            self.stage,
            sketch,
            self.id,
            self.catalog,
            machine,
            recipe,
            requirements,
            part_rate,
            silo_endpoint,
            silo_position,
            anchor,
            actions,
            previews,
            required,
            power_anchor,
            silo_action,
            tuple(used_inputs),
            allocation_by_endpoint,
            port_by_item,
            ordered_ingredients,
            local_action_ids,
            material_flows,
            used_allocations,
        )
        self._compiled[sketch.id] = plan
        return plan


@dataclass
class RocketBuildWorkspace:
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
    belt_action_at: dict[tuple[int, int], str] = field(default_factory=dict)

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
                    f"rocket-construction collision at {tile[0]},{tile[1]}"
                )
            return existing[1]
        if tile in self.blocked_world or tile in self.occupied:
            raise MissionStrategyRequired(
                f"existing structure blocks rocket construction at {tile[0]},{tile[1]}"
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
            self.belt_action_at[tile] = action_id
        else:
            self.occupied.add(tile)
        return action_id


def compile_rocket_material_flows(
    actions: list[PlanAction],
    used_inputs: tuple[InputEndpoint, ...],
    used_allocations: tuple[Any, ...],
    port_by_item: dict[str, dict[str, Any]],
    feed_action_by_item: dict[str, str],
    belt_action_at: dict[tuple[int, int], str],
) -> tuple[MaterialFlow, ...]:
    action_by_id = {action.id: action for action in actions}
    direction_offsets = {
        Direction.NORTH: (0, -1),
        Direction.EAST: (1, 0),
        Direction.SOUTH: (0, 1),
        Direction.WEST: (-1, 0),
    }
    inserter_drop_offsets = {
        Direction.NORTH: (0, 1),
        Direction.EAST: (-1, 0),
        Direction.SOUTH: (0, -1),
        Direction.WEST: (1, 0),
    }
    allocation_by_endpoint = {
        allocation.endpoint_id: allocation for allocation in used_allocations
    }
    flows: list[MaterialFlow] = []
    for endpoint in used_inputs:
        flow_action_ids = _rocket_flow_action_ids(
            actions,
            action_by_id,
            endpoint,
            port_by_item[endpoint.item],
            feed_action_by_item[endpoint.item],
            belt_action_at,
            direction_offsets,
            inserter_drop_offsets,
        )
        allocation = allocation_by_endpoint[endpoint.id]
        flows.append(
            MaterialFlow(
                id=f"flow-{len(flows) + 1:03d}-{endpoint.item}",
                item=endpoint.item,
                rate_per_minute=allocation.allocated_rate_per_minute,
                source_endpoint_id=endpoint.id,
                target_block_id="rocket-parts",
                ingredient_port_id=port_by_item[endpoint.item]["id"],
                action_ids=flow_action_ids,
            )
        )
    return tuple(flows)


def _rocket_flow_action_ids(
    actions: list[PlanAction],
    action_by_id: dict[str, PlanAction],
    endpoint: InputEndpoint,
    port: dict[str, Any],
    feed_action: str,
    belt_action_at: dict[tuple[int, int], str],
    direction_offsets: dict[int, tuple[int, int]],
    inserter_drop_offsets: dict[int, tuple[int, int]],
) -> tuple[str, ...]:
    route_block = f"route-{endpoint.id}"
    route_actions = [
        action
        for action in actions
        if action.type == "build"
        and action.payload.get("entity") == "transport-belt"
        and action.payload.get("block_id") == route_block
    ]
    source_action = next(
        (
            action
            for action in actions
            if action.type == "build"
            and action.payload.get("block_id") == f"source-{endpoint.id}"
        ),
        None,
    )
    if source_action is None:
        raise MissionStrategyRequired(
            f"rocket construction lost source action for {endpoint.id}"
        )
    flow_action_ids = [source_action.id]
    flow_action_ids.extend(action.id for action in route_actions)
    if route_actions:
        last = route_actions[-1]
        current_tile = _position_tile(Position.from_dict(last.payload["position"]))
        offset = direction_offsets[int(last.payload["direction"])]
        current_tile = (current_tile[0] + offset[0], current_tile[1] + offset[1])
    else:
        source_tile = _position_tile(
            Position.from_dict(source_action.payload["position"])
        )
        offset = inserter_drop_offsets[int(source_action.payload["direction"])]
        current_tile = (source_tile[0] + offset[0], source_tile[1] + offset[1])
    target_tile = _position_tile(Position.from_dict(port["position"]))
    visited: set[tuple[int, int]] = set()
    while current_tile not in visited:
        visited.add(current_tile)
        belt_action_id = belt_action_at.get(current_tile)
        if belt_action_id is None:
            break
        if belt_action_id not in flow_action_ids:
            flow_action_ids.append(belt_action_id)
        if current_tile == target_tile:
            break
        belt_action = action_by_id[belt_action_id]
        offset = direction_offsets[int(belt_action.payload["direction"])]
        current_tile = (current_tile[0] + offset[0], current_tile[1] + offset[1])
    if current_tile != target_tile:
        raise MissionStrategyRequired(
            f"approved {endpoint.item} belt from {endpoint.id} "
            "does not reach its rocket-silo port"
        )
    flow_action_ids.append(feed_action)
    return tuple(dict.fromkeys(flow_action_ids))


def isolate_silo_supply_batches(
    packages: tuple[Any, ...],
    silo_action: str,
) -> tuple[Any, ...]:
    isolated = []
    for package in packages:
        batches: list[tuple[str, ...]] = []
        for batch in package.supply_batches:
            if silo_action not in batch:
                batches.append(batch)
                continue
            silo_index = batch.index(silo_action)
            before = tuple(
                action_id
                for action_id in batch
                if action_id != silo_action and batch.index(action_id) < silo_index
            )
            after = tuple(
                action_id
                for action_id in batch
                if action_id != silo_action and batch.index(action_id) > silo_index
            )
            if before:
                batches.append(before)
            batches.append((silo_action,))
            if after:
                batches.append(after)
        isolated.append(replace(package, supply_batches=tuple(batches)))
    return tuple(isolated)


def assemble_rocket_construction_plan(
    mission: MissionState,
    stage: MissionStage,
    sketch: PlanSketch,
    planner_id: str,
    catalog: PrototypeCatalog,
    machine: Any,
    recipe: Any,
    requirements: dict[str, float],
    part_rate: float,
    silo_endpoint: InputEndpoint,
    silo_position: Position,
    anchor: Position,
    actions: list[PlanAction],
    previews: list[dict[str, Any]],
    required: Counter[str],
    power_anchor: Position,
    silo_action: str,
    used_inputs: tuple[InputEndpoint, ...],
    allocation_by_endpoint: dict[str, Any],
    port_by_item: dict[str, dict[str, Any]],
    ordered_ingredients: list[str],
    local_action_ids: list[str],
    material_flows: tuple[MaterialFlow, ...],
    used_allocations: tuple[Any, ...],
) -> PlanRevision:
    packages = isolate_silo_supply_batches(
        _make_work_packages(actions, catalog, power_anchor, package_count=2),
        silo_action,
    )
    required_parts = machine.rocket_parts_required or 100
    verification = VerificationSpec(
        "",
        0,
        0,
        warmup_ticks=0,
        window_ticks=0,
        deadline_ticks=108000,
        domain="rocket-construction",
        contracts={
            "silo_position": silo_position.to_dict(),
            "silo_item_endpoint_id": silo_endpoint.id,
            "recipe": recipe.name,
            "required_parts": required_parts,
            "part_rate_per_minute": part_rate,
            "ingredient_endpoints": [
                {
                    "endpoint_id": endpoint.id,
                    "item": endpoint.item,
                    "position": endpoint.position.to_dict(),
                    "rate_per_minute": allocation_by_endpoint[
                        endpoint.id
                    ].allocated_rate_per_minute,
                }
                for endpoint in used_inputs
            ],
        },
    )
    block = ProductionBlock(
        id="rocket-parts",
        recipe=recipe.name,
        machine=machine.name,
        machine_count=1,
        graph_depth=1,
        anchor=silo_position,
        input_rates=dict(requirements),
        output_rates={"rocket-part": part_rate},
        port_assignments=tuple(port_by_item[item] for item in ordered_ingredients),
        action_ids=tuple(local_action_ids),
        bounding_box={
            "left_top_x": silo_position.x - 6,
            "left_top_y": silo_position.y - 6,
            "right_bottom_x": silo_position.x + 6,
            "right_bottom_y": silo_position.y + 6,
        },
    )
    quote = {
        "materials": dict(required),
        "power_kw": machine.energy_usage_kw,
        "area_tiles": _area_for_previews(previews),
    }
    goal = GoalSpec(
        id=f"{mission.spec.id}-{stage.id}-goal",
        text=stage.objective,
        title=stage.objective,
        player_index=mission.spec.owner_player,
        force=mission.spec.force,
        surface="nauvis",
    )
    return PlanRevision(
        plan_id=f"fc-plan-{mission.spec.id}-{stage.id}",
        revision=1,
        goal=goal,
        title=stage.objective,
        summary=(
            "A powered rocket silo fed by three dedicated, "
            "capability-checked material contracts."
        ),
        actions=tuple(actions),
        entity_previews=tuple(previews),
        required_items=dict(required),
        acceptance_criteria=(
            "The rocket-silo and rocket-part recipe are currently unlocked.",
            "Each rocket-part ingredient has a dedicated verified belt.",
            f"The silo completes {required_parts} rocket parts.",
        ),
        risk=RiskAssessment(
            RiskLevel.MEDIUM,
            ("The stage constructs and charges a rocket silo.",),
        ),
        anchor=anchor,
        expected_metrics={
            "rocket-parts": float(required_parts),
            "rocket-part-per-minute": part_rate,
            "estimated_power_kw": machine.energy_usage_kw,
        },
        planner_version=planner_id,
        input_endpoints=tuple(dict.fromkeys((silo_endpoint, *used_inputs))),
        work_packages=packages,
        verification=verification,
        revision_schema=6,
        production_blocks=(block,),
        material_flows=material_flows,
        input_allocations=used_allocations,
        mission_id=mission.spec.id,
        mission_stage_id=stage.id,
        mission_envelope_hash=mission.envelope.envelope_hash,
        mission_quote=quote,
    )


def prepare_rocket_construction_site(
    context: dict[str, Any],
    infrastructure: ProductionInfrastructure,
    allocations: tuple[Any, ...],
    silo_endpoint: InputEndpoint,
) -> tuple[
    set[tuple[int, int]],
    tuple[InputEndpoint, ...],
    tuple[Any, ...],
    Position,
    Position,
]:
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
        radius = (
            4
            if str(value.get("type", "")) == "rocket-silo"
            else 2
            if str(value.get("type", "")) in wide_types
            else 0
        )
        blocked_world.update(
            (x, y)
            for x in range(tile_x - radius, tile_x + radius + 1)
            for y in range(tile_y - radius, tile_y + radius + 1)
        )
    blocked_world.update(
        _position_tile(Position.from_dict(value.get("position")))
        for value in context.get("power_poles", [])
    )
    endpoints = infrastructure.endpoints()
    endpoint_tiles = {_position_tile(endpoint.position) for endpoint in endpoints}
    used_allocations = tuple(
        allocation
        for allocation in allocations
        if allocation.allocated_rate_per_minute > 0
    )
    endpoint_by_id = {endpoint.id: endpoint for endpoint in endpoints}
    preferred_points = [
        silo_endpoint.position,
        *(
            endpoint_by_id[allocation.endpoint_id].position
            for allocation in used_allocations
        ),
    ]
    preferred = Position(
        sum(position.x for position in preferred_points) / len(preferred_points),
        sum(position.y for position in preferred_points) / len(preferred_points),
    )
    anchor = infrastructure.component_anchor(
        blocked_world | endpoint_tiles,
        width=128,
        height=96,
        preferred=preferred,
    )
    return (
        blocked_world,
        endpoints,
        used_allocations,
        anchor,
        anchor.offset(52, 0),
    )
