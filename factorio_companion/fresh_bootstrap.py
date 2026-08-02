from __future__ import annotations

import hashlib
import math
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, Iterable

from .blueprint_ir import (
    AABB,
    BlueprintEntity,
    BlueprintIR,
    BlueprintPort,
)
from factorio_companion.contracts.models.enums import (
    MissionStatus,
)
from factorio_companion.contracts.models.world import (
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
)
from factorio_companion.contracts.models.factory import (
    LayoutContract,
)
from factorio_companion.contracts.models.mission import (
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
)
from factorio_companion.contracts.models.planning import (
    PlanAction,
    PlanRevision,
    WorkPackage,
)
from .geometry_emitters import emit_port_connection
from .geometry_templates import (
    BlueprintActionCompiler,
    GeometryTemplateError,
    GeometryTemplateRegistry,
    make_layout_contract,
)
from .models import Direction, Position
from .geometry.fluid_routing import fluid_connection_points
from .planning.catalog import PrototypeCatalog, RecipeSpec
from .planning.packages import order_actions_by_dependencies
from .world_state import ResourcePatch, SurveySector


FRESH_BOOTSTRAP_PLANNER_VERSION = "fresh-bootstrap-v1"
BOOTSTRAP_RADIUS = 384
SURVEY_SECTOR_RADIUS = 96
TEMPORARY_FURNACE_COUNT = 8
STEAM_FUEL_RESERVE = 200
STEAM_FUEL_PRIME = 5
STEAM_FUEL_OPERATING_TARGET = 700
REQUIRED_STARTING_RESOURCES = frozenset(
    {"coal", "copper-ore", "iron-ore", "stone"}
)
DEFAULT_DEPOT_STOCK = {
    "electric-mining-drill": 6,
    "inserter": 24,
    "long-handed-inserter": 12,
    "small-electric-pole": 48,
    "stone-furnace": 12,
    "transport-belt": 160,
    "wooden-chest": 16,
}
BOOTSTRAP_MATERIAL_BUDGET = {
    "boiler": 1,
    "burner-inserter": 8,
    "burner-mining-drill": 1,
    "electric-mining-drill": 8,
    "inserter": 48,
    "lab": 1,
    "long-handed-inserter": 24,
    "offshore-pump": 1,
    "pipe": 64,
    "small-electric-pole": 80,
    "steam-engine": 2,
    "stone-furnace": 24,
    "transport-belt": 320,
    "wooden-chest": 32,
}


def _bootstrap_work_package(
    package_id: str,
    actions: Iterable[PlanAction],
    required_items: dict[str, int] | None = None,
) -> WorkPackage:
    ordered = order_actions_by_dependencies(actions)
    action_ids = tuple(action.id for action in ordered)
    return WorkPackage(
        package_id,
        action_ids,
        dict(required_items or {}),
        (action_ids,) if action_ids else (),
        supply_mode="bootstrap",
    )


class FreshBootstrapError(ValueError):
    pass


@dataclass(frozen=True)
class BootstrapSite:
    center: Position
    bounds: dict[str, float]
    offshore_pump: dict[str, Any]
    resource_patch_ids: tuple[str, ...]
    score: tuple[float, int, float, float, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "center": self.center.to_dict(),
            "bounds": dict(self.bounds),
            "offshore_pump": dict(self.offshore_pump),
            "resource_patch_ids": list(self.resource_patch_ids),
            "score": list(self.score),
        }


@dataclass(frozen=True)
class CraftStep:
    recipe: str
    item: str
    craft_count: int
    output_amount: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "recipe": self.recipe,
            "item": self.item,
            "craft_count": self.craft_count,
            "output_amount": self.output_amount,
        }


@dataclass(frozen=True)
class HandCraftProjection:
    targets: dict[str, int]
    boundary_items: dict[str, int]
    steps: tuple[CraftStep, ...]
    projected_inventory: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "targets": dict(self.targets),
            "boundary_items": dict(self.boundary_items),
            "steps": [value.to_dict() for value in self.steps],
            "projected_inventory": dict(self.projected_inventory),
        }


def bootstrap_mission(
    run_id: str,
    capability_fingerprint: str,
    *,
    owner_player: int = 1,
    force: str = "player",
    surface: str = "nauvis",
    steam_blocks: int = 1,
) -> MissionState:
    if steam_blocks not in {1, 2}:
        raise FreshBootstrapError(
            "fresh bootstrap supports one or two compact steam blocks"
        )
    mission_id = f"fc-fresh-bootstrap-{run_id}"
    material_budget = dict(BOOTSTRAP_MATERIAL_BUDGET)
    if steam_blocks == 2:
        material_budget.update(
            {
                "boiler": 2,
                "electric-mining-drill": 10,
                "pipe": 128,
                "small-electric-pole": 120,
                "steam-engine": 4,
                "transport-belt": 520,
            }
        )
    spec = MissionSpec(
        mission_id,
        (
            "Starting only from the live Freeplay inventory, establish "
            "steam power, a supply depot, electric extraction, and plates."
        ),
        "Fresh-world powered plates",
        owner_player,
        force,
        preferred_surfaces=(surface,),
        constraints={
            "bootstrap_radius": BOOTSTRAP_RADIUS,
            "enemy_bases": False,
            "world_mutation": False,
            "steam_blocks": steam_blocks,
            "allowed_technologies": [
                "automation",
                "electric-mining-drill",
            ],
        },
        completion_metrics={
            "iron-plate": 54,
            "copper-plate": 27,
            "coal": 27,
            "stone": 13.5,
        },
    )
    envelope = MissionEnvelope(
        mission_id,
        owner_player,
        force,
        (surface,),
        (
            {
                "id": "fresh-bootstrap-zone",
                "surface": surface,
                "left_top_x": -BOOTSTRAP_RADIUS,
                "left_top_y": -BOOTSTRAP_RADIUS,
                "right_bottom_x": BOOTSTRAP_RADIUS,
                "right_bottom_y": BOOTSTRAP_RADIUS,
            },
        ),
        allowed_actions=(
            "construction",
            "configuration",
            "gathering",
            "hand-crafting",
            "research",
        ),
        material_budget=material_budget,
        power_budget_kw=1800 * steam_blocks,
        area_budget_tiles=BOOTSTRAP_RADIUS * BOOTSTRAP_RADIUS * 4,
        tolerance=0.15,
    )
    stages = (
        MissionStage(
            "stage-010-survey",
            mission_id,
            10,
            "construction",
            "Physically survey resources, water, and a starter district.",
            verification={"domain": "survey"},
        ),
        MissionStage(
            "stage-020-starter",
            mission_id,
            20,
            "construction",
            "Produce the live iron and copper technology triggers.",
            dependencies=("stage-010-survey",),
            verification={"domain": "starter"},
        ),
        MissionStage(
            "stage-030-power",
            mission_id,
            30,
            "construction",
            "Construct steam power, a lab, and a compact supply depot.",
            dependencies=("stage-020-starter",),
            verification={"domain": "power"},
        ),
        MissionStage(
            "stage-035-research",
            mission_id,
            35,
            "research",
            "Research automation and electric mining drills legally.",
            dependencies=("stage-030-power",),
            required_capabilities=("automation", "electric-mining-drill"),
            verification={"domain": "research"},
        ),
        MissionStage(
            "stage-037-supply",
            mission_id,
            37,
            "construction",
            "Craft and stock the post-unlock construction depot.",
            dependencies=("stage-035-research",),
            verification={"domain": "supply"},
        ),
        MissionStage(
            "stage-040-plates",
            mission_id,
            40,
            "construction",
            "Build electric mining and compact measured smelting.",
            dependencies=("stage-037-supply",),
            verification={"domain": "plates"},
        ),
    )
    return MissionState(
        spec,
        envelope,
        stages,
        status=MissionStatus.DRAFTED,
        capability_fingerprint=capability_fingerprint,
    )


def survey_sector_centers(
    origin: Position = Position(0, 0),
    *,
    maximum_radius: int = BOOTSTRAP_RADIUS,
    step: int = SURVEY_SECTOR_RADIUS,
) -> tuple[Position, ...]:
    if step <= 0 or maximum_radius < 0:
        raise FreshBootstrapError("survey radius and step must be positive")
    rings = maximum_radius // step
    centers = [origin]
    for ring in range(1, rings + 1):
        for x in range(-ring, ring + 1):
            centers.append(
                Position(origin.x + x * step, origin.y - ring * step)
            )
        for y in range(-ring + 1, ring + 1):
            centers.append(
                Position(origin.x + ring * step, origin.y + y * step)
            )
        for x in range(ring - 1, -ring - 1, -1):
            centers.append(
                Position(origin.x + x * step, origin.y + ring * step)
            )
        for y in range(ring - 1, -ring, -1):
            centers.append(
                Position(origin.x - ring * step, origin.y + y * step)
            )
    return tuple(centers)


def survey_requirements_met(
    sectors: Iterable[SurveySector],
    patches: Iterable[ResourcePatch],
) -> bool:
    resources = {
        patch.resource
        for patch in patches
        if patch.status == "active" and patch.observed_amount > 0
    }
    return REQUIRED_STARTING_RESOURCES.issubset(resources) and any(
        sector.status == "complete"
        and sector.coverage_complete
        and sector.water_found
        for sector in sectors
    )


def survey_plan(
    mission: MissionState,
    bootstrap_id: str,
    centers: Iterable[Position],
    *,
    batch_index: int = 1,
    world_profile_fingerprint: str = "",
    seed: int = 0,
) -> PlanRevision:
    stage = _stage(mission, "survey")
    ordered = tuple(centers)
    if not ordered:
        raise FreshBootstrapError("a survey plan needs at least one sector")
    actions = tuple(
        PlanAction(
            f"survey-{batch_index:03d}-{index:03d}",
            "survey_sector",
            f"Physically survey sector {batch_index}-{index}.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": "survey",
                "sector_id": (
                    f"fresh-{batch_index:03d}-{index:03d}-"
                    f"{int(center.x)}-{int(center.y)}"
                ),
                "position": center.to_dict(),
                "radius": SURVEY_SECTOR_RADIUS,
            },
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:survey:"
                f"{batch_index}:{index}:{center.x}:{center.y}"
            ),
        )
        for index, center in enumerate(ordered, 1)
    )
    contract = _empty_layout_contract(
        mission.capability_fingerprint,
        world_profile_fingerprint,
        seed,
        label=f"survey-{batch_index}",
    )
    return _bootstrap_plan(
        mission,
        stage,
        f"survey-{batch_index:03d}",
        actions,
        anchor=ordered[0],
        title=f"Fresh-world survey batch {batch_index}",
        summary=f"Walk and observe {len(actions)} immutable survey sectors.",
        layout_contract=contract,
    )


def select_bootstrap_site(
    site_context: dict[str, Any],
    patches: Iterable[ResourcePatch],
    *,
    origin: Position = Position(0, 0),
    district_size: int = 96,
) -> BootstrapSite:
    pumps = tuple(site_context.get("offshore_pump_placements", ()))
    if not pumps:
        raise FreshBootstrapError("survey found no legal offshore-pump site")
    patch_by_resource: dict[str, list[ResourcePatch]] = {}
    for patch in patches:
        if patch.status == "active" and patch.resource in REQUIRED_STARTING_RESOURCES:
            patch_by_resource.setdefault(patch.resource, []).append(patch)
    missing = REQUIRED_STARTING_RESOURCES - set(patch_by_resource)
    if missing:
        raise FreshBootstrapError(
            "survey is missing resource patches: " + ", ".join(sorted(missing))
        )
    half = district_size / 2
    cliffs = tuple(
        value
        for value in site_context.get("blockers", ())
        if str(value.get("type", "")) == "cliff"
    )
    water_tiles = _water_tiles(site_context)
    resource_points = tuple(
        Position.from_dict(value.get("position"))
        for values in (
            site_context.get("resource_samples_by_name") or {}
        ).values()
        for value in values
    )
    ordinary_blockers = tuple(
        value
        for value in site_context.get("blockers", ())
        if str(value.get("type", "")) != "cliff"
    )
    radius = min(
        BOOTSTRAP_RADIUS,
        int(float(site_context.get("radius", BOOTSTRAP_RADIUS))),
    )
    centers = [
        Position(x, y)
        for y in range(
            math.ceil(origin.y - radius + half),
            math.floor(origin.y + radius - half) + 1,
            16,
        )
        for x in range(
            math.ceil(origin.x - radius + half),
            math.floor(origin.x + radius - half) + 1,
            16,
        )
    ]
    candidates: list[
        tuple[
            tuple[float, int, float, float, float],
            Position,
            dict[str, Any],
            tuple[str, ...],
        ]
    ] = []
    for center in centers:
        bounds = AABB(
            center.x - half,
            center.y - half,
            center.x + half,
            center.y + half,
        )
        if any(_record_intersects(value, bounds) for value in cliffs):
            continue
        if any(_point_in_bounds(point, bounds) for point in resource_points):
            continue
        if any(_tile_in_bounds(tile, bounds) for tile in water_tiles):
            continue
        nearest_pump = min(
            pumps,
            key=lambda value: (
                _distance(
                    center,
                    Position.from_dict(value.get("position")),
                ),
                float(value.get("position", {}).get("y", 0)),
                float(value.get("position", {}).get("x", 0)),
                int(value.get("direction", 0)),
            ),
        )
        pump_distance = _distance(
            center,
            Position.from_dict(nearest_pump.get("position")),
        )
        if pump_distance > 160:
            continue
        chosen_patches = tuple(
            min(
                values,
                key=lambda value: (
                    _distance(center, value.center),
                    value.id,
                ),
            )
            for _, values in sorted(patch_by_resource.items())
        )
        maximum_resource_distance = max(
            _distance(center, value.center) for value in chosen_patches
        )
        if maximum_resource_distance > BOOTSTRAP_RADIUS:
            continue
        transport = sum(
            _distance(center, value.center) for value in chosen_patches
        ) + pump_distance
        clearable = sum(
            1 for value in ordinary_blockers if _record_intersects(value, bounds)
        )
        score = (
            round(transport, 6),
            clearable,
            round(_distance(origin, center), 6),
            float(center.y),
            float(center.x),
        )
        candidates.append(
            (
                score,
                center,
                dict(nearest_pump),
                tuple(sorted(value.id for value in chosen_patches)),
            )
        )
    if not candidates:
        raise FreshBootstrapError(
            "no cliff-free 96x96 district reaches water and all resources"
        )
    score, center, pump, patch_ids = min(candidates)
    return BootstrapSite(
        center,
        {
            "left": center.x - half,
            "top": center.y - half,
            "right": center.x + half,
            "bottom": center.y + half,
        },
        pump,
        patch_ids,
        score,
    )


def project_hand_crafting(
    catalog: PrototypeCatalog,
    targets: dict[str, int],
    *,
    initial_inventory: dict[str, int] | None = None,
    boundary_items: Iterable[str] = (
        "coal",
        "copper-plate",
        "iron-plate",
        "stone",
        "wood",
    ),
) -> HandCraftProjection:
    boundaries = set(boundary_items)
    inventory = Counter(
        {
            str(name): max(0, int(count))
            for name, count in (initial_inventory or {}).items()
        }
    )
    needed_boundaries: Counter[str] = Counter()
    steps: list[CraftStep] = []
    active: set[str] = set()
    recipes = _hand_recipes_by_product(catalog)

    def consume(item: str, amount: int) -> None:
        if amount <= 0:
            return
        available = min(amount, inventory[item])
        inventory[item] -= available
        deficit = amount - available
        if deficit <= 0:
            return
        if item in boundaries:
            needed_boundaries[item] += deficit
            return
        recipe = recipes.get(item)
        if recipe is None:
            raise FreshBootstrapError(
                f"no enabled deterministic hand recipe produces {item}"
            )
        if item in active:
            raise FreshBootstrapError(f"hand-craft recipe cycle reaches {item}")
        active.add(item)
        product = next(value for value in recipe.products if value.name == item)
        output = max(1, int(round(product.amount)))
        craft_count = math.ceil(deficit / output)
        for ingredient in sorted(
            recipe.ingredients,
            key=lambda value: (value.name, value.amount),
        ):
            consume(
                ingredient.name,
                int(math.ceil(ingredient.amount * craft_count)),
            )
        active.remove(item)
        produced = output * craft_count
        inventory[item] += produced
        steps.append(CraftStep(recipe.name, item, craft_count, produced))
        inventory[item] -= deficit

    normalized = {
        str(name): max(0, int(count))
        for name, count in targets.items()
        if int(count) > 0
    }
    for item, amount in sorted(normalized.items()):
        consume(item, amount)
    return HandCraftProjection(
        normalized,
        dict(sorted(needed_boundaries.items())),
        tuple(steps),
        {
            name: count
            for name, count in sorted(inventory.items())
            if count > 0
        },
    )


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
    stage = _stage(mission, "power")
    registry = registry or GeometryTemplateRegistry.load_default()
    if steam_blocks not in {1, 2}:
        raise FreshBootstrapError(
            "fresh bootstrap supports one or two compact steam blocks"
        )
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
        (
            "steam-one-boiler-two-engine-v1"
            if steam_blocks == 1
            else "steam-two-boiler-four-engine-v1"
        )
    )
    water_port_data = next(
        value for value in steam_spec.ports if value["id"] == "water-input"
    )
    blockers = _hard_blocked_tiles(
        site_context,
        allow_neutral_wrecks=clear_wrecks,
    )
    candidates: list[
        tuple[
            tuple[float, int, int, int, str],
            BlueprintIR,
            tuple[Any, ...],
            tuple[dict[str, Any], ...],
        ]
    ] = []
    rejected: Counter[str] = Counter()
    for rotation in steam_spec.rotations:
        relative = _rotate(
            Position.from_dict(water_port_data["position"]),
            rotation,
        )
        for distance_tiles in (6, 10, 14, 18, 22):
            for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0)):
                target = Position(
                    pump_output.x + dx * distance_tiles,
                    pump_output.y + dy * distance_tiles,
                )
                steam_anchor = Position(
                    target.x - relative.x,
                    target.y - relative.y,
                )
                if not _point_in_site(steam_anchor, site):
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
                        steam_instance, steam_ir = registry.instantiate(
                            steam_spec.id,
                            "fresh-steam",
                            steam_anchor,
                            catalog,
                            rotation=rotation,
                            block_id="bootstrap-power",
                            capability_fingerprint=(
                                mission.capability_fingerprint
                            ),
                        )
                        depot_instance, depot_ir = registry.instantiate(
                            "starter-depot-v1",
                            "fresh-depot",
                            depot_anchor,
                            catalog,
                            rotation=rotation,
                            block_id="bootstrap-depot",
                            capability_fingerprint=(
                                mission.capability_fingerprint
                            ),
                        )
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
                                "legal_fluid_connection_positions": [
                                    pump_output.to_dict()
                                ],
                            },
                        )
                        water_port = next(
                            value
                            for value in steam_ir.ports
                            if value.id.endswith("water-input")
                        )
                        occupied = _entity_tiles(
                            (*steam_ir.entities, *depot_ir.entities)
                        )
                        occupied.discard(_tile(water_port.position))
                        occupied.discard(_tile(pump_output))
                        fluid_guard = _starter_power_fluid_guard_tiles(
                            steam_ir.entities
                        )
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
                                blockers | occupied | fluid_guard
                            ),
                            maximum_tiles=math.ceil(
                                1.5
                                * (
                                    abs(pump_output.x - water_port.position.x)
                                    + abs(pump_output.y - water_port.position.y)
                                )
                                + 12
                            ),
                            capability_fingerprint=(
                                mission.capability_fingerprint
                            ),
                        )
                        route = _trim_route_endpoint_overlaps(
                            route,
                            (
                                pump,
                                *steam_ir.entities,
                                *depot_ir.entities,
                            ),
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
                                _compact_powered_lab(
                                    component_entities,
                                    site,
                                    blockers,
                                    catalog,
                                )
                            )
                        combined = _combine_ir(
                            "fresh-bootstrap-power",
                            (steam_ir, depot_ir, route),
                            extra_entities=tuple(extra_entities),
                            capability_fingerprint=(
                                mission.capability_fingerprint
                            ),
                        )
                        _validate_starter_power_fluid_networks(combined)
                        combined.validate(catalog).require()
                    except (
                        FreshBootstrapError,
                        GeometryTemplateError,
                        ValueError,
                    ) as exc:
                        rejected[f"{type(exc).__name__}: {exc}"] += 1
                        continue
                    if any(
                        _entity_intersects_tiles(entity, blockers)
                        for entity in combined.entities
                        if entity.id != pump.id
                    ):
                        rejected[
                            "compiled entity footprint intersects a hard blocker"
                        ] += 1
                        continue
                    score = (
                        combined.bounds.width * combined.bounds.height,
                        len(route.entities),
                        int(rotation),
                        distance_tiles,
                        combined.fingerprint,
                    )
                    candidates.append(
                        (
                            score,
                            combined,
                            (steam_instance, depot_instance),
                            (
                                {
                                    "id": "fresh-water-route",
                                    "material_kind": "fluid",
                                    "material_name": "water",
                                    "tile_count": len(route.entities),
                                },
                            ),
                        )
                    )
    if not candidates:
        diagnostics = "; ".join(
            f"{reason} ({count})"
            for reason, count in rejected.most_common(5)
        )
        raise FreshBootstrapError(
            "no compact steam/depot template fits the surveyed shoreline"
            + (f": {diagnostics}" if diagnostics else "")
        )
    _, ir, instances, routes = min(candidates, key=lambda value: value[0])
    contract = make_layout_contract(
        ir,
        registry,
        instances,
        capability_fingerprint=mission.capability_fingerprint,
        world_profile_fingerprint=world_profile_fingerprint,
        site_context=site_context,
        seed=seed,
        routes=routes,
        production_core_bounds=dict(site.bounds),
        catalog=catalog,
    )
    goal = _goal(mission, stage, "power")
    compiled = BlueprintActionCompiler().compile(
        ir,
        goal,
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
    actions = list(compiled.actions)
    if steam_blocks == 2:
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
                and value.payload.get("template_role")
                == "inter-port-route"
            ),
            key=lambda value: value.id,
            reverse=True,
        )
        early_fuel_buffers = sorted(
            (
                value
                for value in actions
                if value.type == "build"
                and value.payload.get("template_role")
                in {"fuel-buffer", "fuel-reserve"}
            ),
            key=lambda value: (
                float(value.payload["position"]["y"]),
                float(value.payload["position"]["x"]),
                value.id,
            ),
        )
        prioritized_ids = {
            value.id
            for value in (
                *water_sources,
                *water_route,
                *early_fuel_buffers,
            )
        }
        actions = [
            *water_sources,
            *water_route,
            *early_fuel_buffers,
            *(
                value
                for value in actions
                if value.id not in prioritized_ids
            ),
        ]
    boiler_actions = sorted(
        (
            value
            for value in actions
            if value.type == "build"
            and value.payload.get("template_role") == "boiler"
        ),
        key=lambda value: (
            float(value.payload["position"]["y"]),
            float(value.payload["position"]["x"]),
            value.id,
        ),
    )
    fuel_buffer_actions = sorted(
        (
            value
            for value in actions
            if value.type == "build"
            and value.payload.get("template_role")
            in {"fuel-buffer", "fuel-reserve"}
        ),
        key=lambda value: (
            float(value.payload["position"]["y"]),
            float(value.payload["position"]["x"]),
            value.id,
        ),
    )
    if (
        len(boiler_actions) != steam_blocks
        or len(fuel_buffer_actions) != steam_blocks
    ):
        raise FreshBootstrapError(
            "compact power template boiler and fuel-buffer counts "
            "do not match its declared capacity"
        )
    depot_action = next(
        value
        for value in actions
        if value.type == "build"
        and value.payload.get("template_role") == "supply-depot"
    )
    depot_position = Position.from_dict(depot_action.payload["position"])
    fuel_action_groups: list[
        tuple[str, str, PlanAction, PlanAction]
    ] = []
    for index, (boiler_action, fuel_buffer_action) in enumerate(
        zip(boiler_actions, fuel_buffer_actions),
        1,
    ):
        suffix = "" if index == 1 else f"-{index:02d}"
        fuel_buffer_position = Position.from_dict(
            fuel_buffer_action.payload["position"]
        )
        boiler_position = Position.from_dict(
            boiler_action.payload["position"]
        )
        fuel_action = PlanAction(
            f"bootstrap-stock-power-fuel-buffer{suffix}",
            "transfer_inventory",
            "Stock the approved persistent steam-power fuel buffer.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": "power",
                "position": fuel_buffer_position.to_dict(),
                "source_kind": "worker",
                "destination_kind": "entity",
                "destination_entity": "wooden-chest",
                "destination_position": fuel_buffer_position.to_dict(),
                "destination_inventory": "chest",
                "items": {
                    "coal": STEAM_FUEL_RESERVE - STEAM_FUEL_PRIME
                },
            },
            depends_on=(fuel_buffer_action.id,),
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:"
                f"stock-power-fuel-buffer{suffix}"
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
                f"{mission.spec.id}:{stage.id}:"
                f"prime-power-boiler{suffix}"
            ),
        )
        fuel_action_groups.append(
            (
                fuel_buffer_action.id,
                boiler_action.id,
                fuel_action,
                prime_action,
            )
        )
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
        for (
            buffer_action_id,
            _,
            fuel_action,
            _,
        ) in (
            fuel_action_groups
        ):
            buffer_index = next(
                index
                for index, value in enumerate(actions)
                if value.id == buffer_action_id
            )
            actions[buffer_index + 1:buffer_index + 1] = [
                fuel_action,
            ]
        for (
            _,
            boiler_action_id,
            _,
            prime_action,
        ) in fuel_action_groups:
            boiler_index = next(
                index
                for index, value in enumerate(actions)
                if value.id == boiler_action_id
            )
            actions[boiler_index + 1:boiler_index + 1] = [
                prime_action,
            ]
        gate_action, egress_position = _power_egress_gate(
            actions,
            depot_position,
            ir,
            blockers,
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
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:exit-power-block"
            ),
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
                dict.fromkeys(
                    (*register_action.depends_on, gate_action.id)
                )
            ),
        )
        actions.extend((egress_action, gate_action, register_action))
    else:
        actions.extend(
            (
                *(
                    action
                    for _, _, fuel_action, prime_action
                    in fuel_action_groups
                    for action in (fuel_action, prime_action)
                ),
                register_action,
            )
        )
    stock = dict(
        DEFAULT_DEPOT_STOCK
        if depot_stock is None
        else depot_stock
    )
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
    package = _bootstrap_work_package(
        "bootstrap-power-package",
        actions,
        dict(compiled.required_items),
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
            "area_tiles": _bounds_area(ir.bounds),
            "capability_fingerprint": mission.capability_fingerprint,
            "strategy_id": FRESH_BOOTSTRAP_PLANNER_VERSION,
            "construction_order": (
                "shoreline-first-v4"
                if steam_blocks == 2
                else "template-order-v1"
            ),
        },
        planner_version=FRESH_BOOTSTRAP_PLANNER_VERSION,
    )


def _power_egress_gate(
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

    occupied = _entity_tiles(ir.entities)
    candidates: list[
        tuple[tuple[float, float, str], PlanAction, Position]
    ] = []
    for axis, groups in (("horizontal", horizontal), ("vertical", vertical)):
        for actions_on_line in groups.values():
            if len(actions_on_line) < 5:
                continue
            ordered = sorted(
                actions_on_line,
                key=lambda action: (
                    (
                        float(action.payload["position"]["x"])
                        if axis == "horizontal"
                        else float(action.payload["position"]["y"])
                    ),
                    action.id,
                ),
            )
            midpoint = Position(
                sum(
                    float(action.payload["position"]["x"])
                    for action in ordered
                )
                / len(ordered),
                sum(
                    float(action.payload["position"]["y"])
                    for action in ordered
                )
                / len(ordered),
            )
            for gate_action in ordered[1:-1]:
                gate = Position.from_dict(
                    gate_action.payload.get("position")
                )
                if axis == "horizontal":
                    normal_x = 0
                    normal_y = (
                        1 if depot_position.y > gate.y else -1
                    )
                else:
                    normal_x = (
                        1 if depot_position.x > gate.x else -1
                    )
                    normal_y = 0
                gate_tile = _tile(gate)
                occupied_without_gate = occupied - {gate_tile}
                corridor = [
                    Position(
                        gate.x + normal_x * distance_tiles,
                        gate.y + normal_y * distance_tiles,
                    )
                    for distance_tiles in (1, 2, 3)
                ]
                if any(
                    _tile(position)
                    in (occupied_without_gate | blockers)
                    for position in corridor
                ):
                    continue
                egress = corridor[-1]
                score = (
                    _distance(egress, depot_position),
                    _distance(gate, midpoint),
                    gate_action.id,
                )
                candidates.append((score, gate_action, egress))
    if not candidates:
        raise FreshBootstrapError(
            "compact power template has no deterministic physical "
            "construction egress"
        )
    _, gate_action, egress = min(
        candidates,
        key=lambda value: value[0],
    )
    return gate_action, egress


def starter_plan(
    mission: MissionState,
    bootstrap_id: str,
    bootstrap_inventory: dict[str, int],
    site: BootstrapSite,
    site_context: dict[str, Any],
    catalog: PrototypeCatalog,
    power_plan: PlanRevision | None = None,
    *,
    world_profile_fingerprint: str,
    seed: int,
    depot_stock: dict[str, int] | None = None,
) -> tuple[PlanRevision, HandCraftProjection]:
    if power_plan is None:
        return inventory_preparation_plan(
            mission,
            bootstrap_id,
            bootstrap_inventory,
            site,
            site_context,
            catalog,
            stage_suffix="starter",
            plan_suffix="starter-trigger",
            targets={},
            forced_plate_output={
                "iron-plate": 50,
                "copper-plate": 10,
            },
            build_temporary_furnaces=True,
            world_profile_fingerprint=world_profile_fingerprint,
            seed=seed,
            title="Physical burner bootstrap and technology triggers",
            summary=(
                "Hand-mine natural resources, build a temporary furnace "
                "bank, and physically produce the iron and copper plate "
                "technology triggers."
            ),
        )
    targets = Counter(bootstrap_worker_supply_targets(power_plan))
    return inventory_preparation_plan(
        mission,
        bootstrap_id,
        bootstrap_inventory,
        site,
        site_context,
        catalog,
        stage_suffix="starter",
        plan_suffix="starter",
        targets=dict(targets),
        build_temporary_furnaces=True,
        clear_plan=power_plan,
        world_profile_fingerprint=world_profile_fingerprint,
        seed=seed,
        title="Physical gathering and burner bootstrap",
        summary=(
            "Hand-mine natural resources, run temporary furnaces, and "
            "hand-craft the immutable steam/depot construction stock."
        ),
    )


def bootstrap_worker_supply_targets(
    plan: PlanRevision,
) -> dict[str, int]:
    targets = Counter(
        {
            str(name): max(0, int(count))
            for name, count in plan.required_items.items()
        }
    )
    for action in plan.actions:
        if (
            action.type != "transfer_inventory"
            or action.payload.get("source_kind") != "worker"
        ):
            continue
        targets.update(
            {
                str(name): max(0, int(count))
                for name, count in dict(
                    action.payload.get("items") or {}
                ).items()
            }
        )
    return {
        name: count
        for name, count in sorted(targets.items())
        if count > 0
    }


def _fuel_buffer_geometry(
    entity_previews: Iterable[dict[str, Any]],
) -> tuple[Position, Position, int]:
    fuel_belts = tuple(
        value
        for value in entity_previews
        if value.get("role") == "fuel-belt"
        and value.get("name") == "transport-belt"
    )
    if not fuel_belts:
        raise FreshBootstrapError(
            "stored power plan has no typed fuel-belt geometry"
        )
    directions = {
        int(value.get("direction", Direction.NORTH))
        for value in fuel_belts
    }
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
    positions = {
        Position.from_dict(value.get("position"))
        for value in fuel_belts
    }
    sources = tuple(
        sorted(
            (
                value
                for value in positions
                if Position(value.x - dx, value.y - dy)
                not in positions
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
        value.get("role") == "fuel-buffer"
        and value.get("name") == "wooden-chest"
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
    stage = _stage(mission, "plates")
    registry = registry or GeometryTemplateRegistry.load_default()
    buffer_position, loader_position, direction = (
        _fuel_buffer_geometry(power_plan.entity_previews)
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
            if value.get("role") == "boiler"
            and value.get("name") == "boiler"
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
                    "depends_on": [
                        "bootstrap-power-fuel-buffer"
                    ],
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
    goal = _goal(mission, stage, "power-fuel-buffer")
    compiled = BlueprintActionCompiler().compile(
        ir,
        goal,
        catalog,
        contract,
        title="Persistent bootstrap steam fuel buffer",
        summary=(
            "Attach a chest-fed burner inserter to the stored power "
            "plan's typed fuel-belt input."
        ),
        package_count=1,
    )
    actions = list(compiled.actions)
    buffer_action = next(
        value
        for value in actions
        if value.payload.get("template_role") == "fuel-buffer"
    )
    stored_fuel_direction = int(
        fuel_inserter.get("direction", Direction.NORTH)
    )
    corrected_fuel_direction = (stored_fuel_direction + 8) % 16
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
            "direction": corrected_fuel_direction,
        },
        idempotency_key=(
            f"{mission.spec.id}:{stage.id}:"
            "correct-power-fuel-inserter"
        ),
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
                f"{mission.spec.id}:{stage.id}:"
                "retrofit-power-fuel-buffer"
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
                f"{mission.spec.id}:{stage.id}:"
                "prime-retrofit-power-boiler"
            ),
        )
    )
    package = _bootstrap_work_package(
        "bootstrap-power-fuel-buffer-package",
        actions,
        dict(compiled.required_items),
    )
    return replace(
        compiled,
        plan_id=(
            f"fc-plan-{mission.spec.id}-{stage.id}-power-fuel-buffer"
        ),
        actions=tuple(actions),
        work_packages=(package,),
        mission_id=mission.spec.id,
        mission_stage_id=stage.id,
        mission_envelope_hash=mission.envelope.envelope_hash,
        mission_quote={
            "materials": dict(compiled.required_items),
            "power_kw": 0,
            "area_tiles": _bounds_area(ir.bounds),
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
    stage = _stage(mission, "plates")
    registry = registry or GeometryTemplateRegistry.load_default()
    buffer_position, loader_position, loader_direction = (
        _fuel_buffer_geometry(power_plan.entity_previews)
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
            if value.get("role") == "boiler"
            and value.get("name") == "boiler"
        ),
        None,
    )
    if fuel_inserter is None or boiler is None:
        raise FreshBootstrapError(
            "stored power plan is missing typed boiler fuel geometry"
        )
    stored_fuel_direction = int(
        fuel_inserter.get("direction", Direction.NORTH)
    )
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
                "expected_direction": (
                    loader_direction + 8
                ) % 16,
                "direction": loader_direction,
            },
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:"
                "correct-power-buffer-loader"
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
                f"{mission.spec.id}:{stage.id}:"
                "correct-power-fuel-inserter"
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
                f"{mission.spec.id}:{stage.id}:"
                "prime-repaired-power-boiler"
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
    goal = _goal(mission, stage, "power-direction-repair")
    package = _bootstrap_work_package(
        "bootstrap-power-direction-repair-package",
        actions,
        {},
    )
    return PlanRevision(
        plan_id=(
            f"fc-plan-{mission.spec.id}-{stage.id}-"
            "power-direction-repair"
        ),
        revision=1,
        goal=goal,
        title="Bootstrap steam fuel direction repair",
        summary=(
            "Correct both persisted burner-inserter directions and "
            "prime the boiler from the approved fuel buffer."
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
    stage = _stage(mission, "plates")
    source_position = coal_endpoint.position
    actions: list[PlanAction] = []
    routes: list[dict[str, Any]] = []
    previous_delivery_id = ""
    for index, fuel_buffer in enumerate(fuel_buffers, 1):
        suffix = "" if index == 1 else f"-{index:02d}"
        buffer_position = Position.from_dict(fuel_buffer.get("position"))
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
            depends_on=(
                (previous_delivery_id,)
                if previous_delivery_id
                else ()
            ),
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:"
                f"withdraw-operating-coal{suffix}"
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
                f"{mission.spec.id}:{stage.id}:"
                f"deliver-operating-coal{suffix}"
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
    package = _bootstrap_work_package(
        "bootstrap-power-fuel-delivery-package",
        actions,
        {},
    )
    return PlanRevision(
        plan_id=(
            f"fc-plan-{mission.spec.id}-{stage.id}-power-fuel-delivery"
        ),
        revision=1,
        goal=_goal(mission, stage, "power-fuel-delivery"),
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


def _resource_patch_contract(
    site_context: dict[str, Any],
    name: str,
    position: Position,
) -> dict[str, Any]:
    candidates = []
    for patch in (
        site_context.get("resource_patches_by_name") or {}
    ).get(name, ()):
        bounds = dict(patch.get("bounding_box") or {})
        left = float(
            bounds.get("left", bounds.get("left_top_x", math.inf))
        )
        top = float(
            bounds.get("top", bounds.get("left_top_y", math.inf))
        )
        right = float(
            bounds.get(
                "right",
                bounds.get("right_bottom_x", -math.inf),
            )
        )
        bottom = float(
            bounds.get(
                "bottom",
                bounds.get("right_bottom_y", -math.inf),
            )
        )
        if (
            left <= position.x <= right
            and top <= position.y <= bottom
        ):
            candidates.append(
                (
                    str(patch.get("id", "")),
                    {
                        "left": left,
                        "top": top,
                        "right": right,
                        "bottom": bottom,
                    },
                )
            )
    if not candidates:
        return {}
    patch_id, bounds = min(candidates, key=lambda value: value[0])
    return {
        "resource_patch_id": patch_id,
        "resource_patch_bounds": bounds,
    }


def inventory_preparation_plan(
    mission: MissionState,
    bootstrap_id: str,
    bootstrap_inventory: dict[str, int],
    site: BootstrapSite,
    site_context: dict[str, Any],
    catalog: PrototypeCatalog,
    *,
    stage_suffix: str,
    plan_suffix: str,
    targets: dict[str, int],
    world_profile_fingerprint: str,
    seed: int,
    forced_plate_output: dict[str, int] | None = None,
    build_temporary_furnaces: bool = False,
    furnace_positions: tuple[Position, ...] = (),
    clear_plan: PlanRevision | None = None,
    clear_wrecks: bool = False,
    material_sources: Iterable[dict[str, Any]] = (),
    terminal_transfers: tuple[dict[str, Any], ...] = (),
    title: str = "Physical bootstrap inventory preparation",
    summary: str = (
        "Physically gather, smelt, and hand-craft the approved phase stock."
    ),
) -> tuple[PlanRevision, HandCraftProjection]:
    stage = _stage(mission, stage_suffix)
    action_prefix = (
        "bootstrap-"
        + "".join(
            value if value.isalnum() or value == "-" else "-"
            for value in plan_suffix
        ).strip("-")
    )
    projection_inventory = dict(bootstrap_inventory)
    if build_temporary_furnaces:
        projection_inventory["stone-furnace"] = max(
            0,
            projection_inventory.get("stone-furnace", 0) - 1,
        )
        projection_inventory["burner-mining-drill"] = max(
            0,
            projection_inventory.get("burner-mining-drill", 0) - 1,
        )
    projection = project_hand_crafting(
        catalog,
        targets,
        initial_inventory=projection_inventory,
    )
    forced = Counter(
        {
            str(name): max(0, int(count))
            for name, count in (forced_plate_output or {}).items()
        }
    )
    iron_plates = (
        projection.boundary_items.get("iron-plate", 0)
        + forced["iron-plate"]
    )
    copper_plates = (
        projection.boundary_items.get("copper-plate", 0)
        + forced["copper-plate"]
    )
    projection = replace(
        projection,
        boundary_items={
            **projection.boundary_items,
            **{
                name: projection.boundary_items.get(name, 0) + count
                for name, count in forced.items()
                if count > 0
            },
        },
    )
    direct_stone = projection.boundary_items.get("stone", 0)
    direct_coal = projection.boundary_items.get("coal", 0)
    actions: list[PlanAction] = []
    previews: list[dict[str, Any]] = []
    required: Counter[str] = Counter()
    sources_by_item: dict[str, list[dict[str, Any]]] = {}
    for source in material_sources:
        item = str(source.get("item", ""))
        if item:
            sources_by_item.setdefault(item, []).append(dict(source))
    for item in sources_by_item:
        sources_by_item[item].sort(
            key=lambda value: (
                float(value.get("position", {}).get("y", 0)),
                float(value.get("position", {}).get("x", 0)),
                str(value.get("id", "")),
            )
        )

    iron_ore_to_smelt = (
        0 if sources_by_item.get("iron-plate") else iron_plates
    )
    copper_ore_to_smelt = (
        0 if sources_by_item.get("copper-plate") else copper_plates
    )

    resource_samples = site_context.get("resource_samples_by_name") or {}

    def resource_position(name: str, offset: int = 0) -> Position:
        samples = resource_samples.get(name, ())
        if not samples:
            raise FreshBootstrapError(f"survey has no {name} mining sample")
        value = samples[min(offset, len(samples) - 1)]
        return Position.from_dict(value.get("position"))

    mine_amounts = {
        "iron-plate": iron_plates - iron_ore_to_smelt,
        "copper-plate": copper_plates - copper_ore_to_smelt,
        "iron-ore": iron_ore_to_smelt,
        "copper-ore": copper_ore_to_smelt,
        "stone": (
            direct_stone
            + (
                (TEMPORARY_FURNACE_COUNT - 1) * 5
                if build_temporary_furnaces
                else 0
            )
        ),
        "coal": (
            direct_coal
            + _temporary_smelting_fuel(
                catalog,
                iron_ore_to_smelt,
                copper_ore_to_smelt,
            )
            + (8 if build_temporary_furnaces else 0)
        ),
    }
    previous_mining = ""

    for item, amount in sorted(mine_amounts.items()):
        if amount <= 0:
            continue
        sources = sources_by_item.get(item, [])
        if sources:
            rates = [
                max(0.0, float(value.get("rate_per_minute", 0)))
                for value in sources
            ]
            total_rate = sum(rates)
            if total_rate <= 0:
                rates = [1.0 for _ in sources]
                total_rate = float(len(sources))
            allocations = [
                math.floor(amount * rate / total_rate)
                for rate in rates
            ]
            for index in range(amount - sum(allocations)):
                allocations[index % len(allocations)] += 1
            for source_index, (source, allocation) in enumerate(
                zip(sources, allocations, strict=True),
                1,
            ):
                if allocation <= 0:
                    continue
                position = Position.from_dict(source.get("position"))
                source_id = str(source.get("id", source_index))
                action = PlanAction(
                    (
                        f"{action_prefix}-withdraw-{item}-"
                        f"{source_index:02d}"
                    ),
                    "transfer_inventory",
                    (
                        f"Withdraw {allocation} {item} from registered "
                        "material production."
                    ),
                    {
                        "bootstrap_id": bootstrap_id,
                        "bootstrap_phase": stage_suffix,
                        "position": position.to_dict(),
                        "source_kind": "entity",
                        "source_entity": str(
                            source.get("entity", "wooden-chest")
                        ),
                        "source_position": position.to_dict(),
                        "source_inventory": "chest",
                        "destination_kind": "worker",
                        "items": {item: allocation},
                        "wait_for_items": True,
                        "source_endpoint_id": source_id,
                    },
                    depends_on=(
                        (previous_mining,) if previous_mining else ()
                    ),
                    idempotency_key=(
                        f"{mission.spec.id}:{stage.id}:{plan_suffix}:"
                        f"withdraw:{item}:{source_id}"
                    ),
                )
                actions.append(action)
                previous_mining = action.id
            continue
        position = resource_position(item)
        patch_contract = _resource_patch_contract(
            site_context,
            item,
            position,
        )
        action = PlanAction(
            f"{action_prefix}-mine-{item}",
            "mine_entity",
            f"Physically hand-mine {amount} {item}.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": stage_suffix,
                "entity": item,
                "resource": item,
                "item": item,
                "amount": amount,
                "position": position.to_dict(),
                **patch_contract,
            },
            depends_on=((previous_mining,) if previous_mining else ()),
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:{plan_suffix}:mine:{item}"
            ),
        )
        actions.append(action)
        previous_mining = action.id

    needed_wood = projection.boundary_items.get("wood", 0)
    trees = [
        value
        for value in site_context.get("blockers", ())
        if str(value.get("type", "")) == "tree"
    ]
    sorted_trees = sorted(
        trees,
        key=lambda value: (
            float(value.get("position", {}).get("y", 0)),
            float(value.get("position", {}).get("x", 0)),
            str(value.get("name", "")),
            int(value.get("unit_number", 0) or 0),
        ),
    )
    power_obstacles = (
        _natural_obstacles_for_plan(
            clear_plan,
            site_context,
            catalog,
            include_wrecks=clear_wrecks,
        )
        if clear_plan is not None
        else ()
    )
    selected_natural: dict[str, dict[str, Any]] = {
        _natural_key(value): value for value in power_obstacles
    }
    if needed_wood > 0 and clear_plan is None:
        if not sorted_trees:
            raise FreshBootstrapError(
                f"survey exposes no usable trees for {needed_wood} wood"
            )
        first_tree = sorted_trees[0]
        actions.append(
            PlanAction(
                f"{action_prefix}-gather-wood",
                "mine_entity",
                f"Physically gather {needed_wood} wood from surveyed trees.",
                {
                    "bootstrap_id": bootstrap_id,
                    "bootstrap_phase": stage_suffix,
                    "entity": str(first_tree.get("name", "")),
                    "unit_number": int(
                        first_tree.get("unit_number", 0) or 0
                    ),
                    "item": "wood",
                    "amount": needed_wood,
                    "position": Position.from_dict(
                        first_tree.get("position")
                    ).to_dict(),
                    "natural_targets": [
                        {
                            "entity": str(value.get("name", "")),
                            "unit_number": int(
                                value.get("unit_number", 0) or 0
                            ),
                            "type": "tree",
                            "position": Position.from_dict(
                                value.get("position")
                            ).to_dict(),
                        }
                        for value in sorted_trees
                    ],
                },
                idempotency_key=(
                    f"{mission.spec.id}:{stage.id}:{plan_suffix}:wood"
                ),
            )
        )
    else:
        guaranteed_wood = sum(
            _guaranteed_natural_output(value, "wood")
            for value in selected_natural.values()
            if str(value.get("type", "")) == "tree"
        )
        for tree in sorted_trees:
            if guaranteed_wood >= needed_wood:
                break
            key = _natural_key(tree)
            if key in selected_natural:
                continue
            selected_natural[key] = tree
            guaranteed_wood += _guaranteed_natural_output(
                tree,
                "wood",
            )
        if guaranteed_wood < needed_wood:
            raise FreshBootstrapError(
                f"surveyed trees guarantee {guaranteed_wood} of "
                f"{needed_wood} required wood"
            )
    for index, natural in enumerate(
        sorted(
            selected_natural.values(),
            key=lambda value: (
                float(value.get("position", {}).get("y", 0)),
                float(value.get("position", {}).get("x", 0)),
                str(value.get("name", "")),
                int(value.get("unit_number", 0) or 0),
            ),
        ),
        1,
    ):
        is_tree = str(natural.get("type", "")) == "tree"
        is_wreck = _is_removable_wreck(natural)
        item = "wood" if is_tree else "stone"
        output_amount = max(
            1,
            _guaranteed_natural_output(natural, item),
        )
        payload: dict[str, Any] = {
            "bootstrap_id": bootstrap_id,
            "bootstrap_phase": stage_suffix,
            "entity": str(natural.get("name", "")),
            "unit_number": int(natural.get("unit_number", 0) or 0),
            "amount": output_amount,
            "position": Position.from_dict(
                natural.get("position")
            ).to_dict(),
        }
        if is_wreck:
            payload["remove_only"] = True
            payload["neutral_wreck"] = True
        else:
            payload["item"] = item
        action = PlanAction(
            f"{action_prefix}-clear-natural-{index:03d}",
            "mine_entity",
            (
                "Physically clear one approved neutral crash-site wreck."
                if is_wreck
                else "Physically clear one approved natural bootstrap obstacle."
            ),
            payload,
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:{plan_suffix}:natural:"
                f"{_natural_key(natural)}"
            ),
        )
        actions.append(action)

    furnace_build_ids: list[str] = []
    if build_temporary_furnaces:
        furnace_positions = _temporary_furnace_positions(
            site,
            site_context,
        )
        craft_furnaces = PlanAction(
            f"{action_prefix}-craft-temporary-furnaces",
            "hand_craft",
            "Hand-craft the temporary burner-smelting bank.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": stage_suffix,
                "recipe": "stone-furnace",
                "item": "stone-furnace",
                "count": TEMPORARY_FURNACE_COUNT - 1,
                "amount": TEMPORARY_FURNACE_COUNT - 1,
                "position": site.center.to_dict(),
            },
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:{plan_suffix}:"
                "craft-temp-furnaces"
            ),
        )
        actions.append(craft_furnaces)
    elif (
        iron_ore_to_smelt > 0 or copper_ore_to_smelt > 0
    ) and not furnace_positions:
        raise FreshBootstrapError(
            "physical inventory preparation requires the persisted "
            "temporary furnace positions"
        )
    for index, position in enumerate(
        furnace_positions if build_temporary_furnaces else (),
        1,
    ):
        action_id = f"{action_prefix}-build-furnace-{index:02d}"
        actions.append(
            PlanAction(
                action_id,
                "build",
                "Build a temporary physical stone furnace.",
                {
                    "bootstrap_id": bootstrap_id,
                    "bootstrap_phase": stage_suffix,
                    "entity": "stone-furnace",
                    "item": "stone-furnace",
                    "position": position.to_dict(),
                    "direction": Direction.NORTH,
                    "template_id": "furnace-row-v1",
                    "template_role": "temporary-furnace",
                },
                depends_on=(
                    (craft_furnaces.id,)
                    if index > 1
                    else ()
                ),
                idempotency_key=(
                    f"{mission.spec.id}:{stage.id}:{plan_suffix}:"
                    f"furnace:{index}"
                ),
            )
        )
        previews.append(
            {
                "name": "stone-furnace",
                "position": position.to_dict(),
                "direction": Direction.NORTH,
                "role": "temporary-furnace",
            }
        )
        furnace_build_ids.append(action_id)
        required["stone-furnace"] += 1

    if build_temporary_furnaces:
        drill_position = _burner_drill_position(site_context)
        drill_action = PlanAction(
            f"{action_prefix}-build-burner-drill",
            "build",
            "Place the live Freeplay burner mining drill as the starter seed.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": stage_suffix,
                "entity": "burner-mining-drill",
                "item": "burner-mining-drill",
                "position": drill_position.to_dict(),
                "direction": Direction.EAST,
                "template_role": "burner-seed",
            },
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:{plan_suffix}:burner-seed"
            ),
        )
        actions.append(drill_action)
        previews.append(
            {
                "name": "burner-mining-drill",
                "position": drill_position.to_dict(),
                "direction": Direction.EAST,
                "role": "burner-seed",
            }
        )
        required["burner-mining-drill"] += 1
        actions.append(
            PlanAction(
                f"{action_prefix}-fuel-burner-drill",
                "transfer_inventory",
                "Fuel the physical burner mining seed.",
                {
                    "bootstrap_id": bootstrap_id,
                    "bootstrap_phase": stage_suffix,
                    "position": drill_position.to_dict(),
                    "source_kind": "worker",
                    "destination_kind": "entity",
                    "destination_entity": "burner-mining-drill",
                    "destination_position": drill_position.to_dict(),
                    "destination_inventory": "fuel",
                    "items": {"coal": 8},
                },
                depends_on=(drill_action.id,),
                idempotency_key=(
                    f"{mission.spec.id}:{stage.id}:{plan_suffix}:"
                    "fuel-burner-seed"
                ),
            )
        )

    for item, total in (
        ("iron-ore", iron_ore_to_smelt),
        ("copper-ore", copper_ore_to_smelt),
    ):
        output_item = (
            "iron-plate"
            if item == "iron-ore"
            else "copper-plate"
        )
        batch_limit = min(
            catalog.items.get(item).stack_size
            if catalog.items.get(item) is not None
            else 50,
            catalog.items.get(output_item).stack_size
            if catalog.items.get(output_item) is not None
            else 100,
        )
        remaining = total
        cycle = 0
        prior_unload_by_furnace: dict[int, str] = {}
        while remaining > 0:
            cycle += 1
            cycle_unloads: list[PlanAction] = []
            for furnace_index, position in enumerate(
                furnace_positions,
                1,
            ):
                amount = min(batch_limit, remaining)
                if amount <= 0:
                    break
                suffix = f"{item}-{cycle:02d}-{furnace_index:02d}"
                load_id = f"{action_prefix}-load-{suffix}"
                fuel_id = f"{action_prefix}-fuel-{suffix}"
                unload_id = f"{action_prefix}-unload-{suffix}"
                load_dependencies: list[str] = []
                if furnace_build_ids:
                    load_dependencies.append(
                        furnace_build_ids[furnace_index - 1]
                    )
                if furnace_index in prior_unload_by_furnace:
                    load_dependencies.append(
                        prior_unload_by_furnace[furnace_index]
                    )
                actions.append(
                    PlanAction(
                        load_id,
                        "transfer_inventory",
                        f"Load {amount} {item} into a physical furnace.",
                        {
                            "bootstrap_id": bootstrap_id,
                            "bootstrap_phase": stage_suffix,
                            "position": position.to_dict(),
                            "source_kind": "worker",
                            "destination_kind": "entity",
                            "destination_entity": "stone-furnace",
                            "destination_position": position.to_dict(),
                            "destination_inventory": "furnace-source",
                            "items": {item: amount},
                        },
                        depends_on=tuple(load_dependencies),
                        idempotency_key=(
                            f"{mission.spec.id}:{stage.id}:{plan_suffix}:"
                            f"load:{suffix}"
                        ),
                    )
                )
                actions.append(
                    PlanAction(
                        fuel_id,
                        "transfer_inventory",
                        "Fuel the temporary furnace for its approved batch.",
                        {
                            "bootstrap_id": bootstrap_id,
                            "bootstrap_phase": stage_suffix,
                            "position": position.to_dict(),
                            "source_kind": "worker",
                            "destination_kind": "entity",
                            "destination_entity": "stone-furnace",
                            "destination_position": position.to_dict(),
                            "destination_inventory": "fuel",
                            "items": {"coal": math.ceil(amount / 10)},
                        },
                        depends_on=(load_id,),
                        idempotency_key=(
                            f"{mission.spec.id}:{stage.id}:{plan_suffix}:"
                            f"fuel:{suffix}"
                        ),
                    )
                )
                cycle_unloads.append(
                    PlanAction(
                        unload_id,
                        "transfer_inventory",
                        f"Collect {amount} physically smelted {output_item}.",
                        {
                            "bootstrap_id": bootstrap_id,
                            "bootstrap_phase": stage_suffix,
                            "position": position.to_dict(),
                            "source_kind": "entity",
                            "source_entity": "stone-furnace",
                            "source_position": position.to_dict(),
                            "source_inventory": "furnace-result",
                            "destination_kind": "worker",
                            "items": {output_item: amount},
                            "wait_for_items": True,
                        },
                        depends_on=(fuel_id,),
                        idempotency_key=(
                            f"{mission.spec.id}:{stage.id}:{plan_suffix}:"
                            f"unload:{suffix}"
                        ),
                    )
                )
                prior_unload_by_furnace[furnace_index] = unload_id
                remaining -= amount
            actions.extend(cycle_unloads)

    previous_craft = ""
    for index, step in enumerate(projection.steps, 1):
        action = PlanAction(
            f"{action_prefix}-craft-{index:04d}-{step.item}",
            "hand_craft",
            f"Hand-craft {step.output_amount} {step.item}.",
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": stage_suffix,
                "recipe": step.recipe,
                "item": step.item,
                "count": step.craft_count,
                "amount": step.output_amount,
                "position": site.center.to_dict(),
            },
            depends_on=((previous_craft,) if previous_craft else ()),
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:{plan_suffix}:"
                f"craft:{index}:{step.recipe}"
            ),
        )
        actions.append(action)
        previous_craft = action.id
    previous_transfer = previous_craft
    for index, transfer in enumerate(terminal_transfers, 1):
        items = {
            str(name): max(0, int(count))
            for name, count in (
                transfer.get("items") or {}
            ).items()
            if int(count) > 0
        }
        if not items:
            continue
        position = Position.from_dict(
            transfer.get("destination_position")
            or transfer.get("position")
        )
        action = PlanAction(
            f"{action_prefix}-terminal-transfer-{index:02d}",
            "transfer_inventory",
            str(
                transfer.get("description")
                or "Transfer the approved bootstrap phase stock."
            ),
            {
                "bootstrap_id": bootstrap_id,
                "bootstrap_phase": stage_suffix,
                "position": position.to_dict(),
                "source_kind": "worker",
                "destination_kind": "entity",
                "destination_entity": str(
                    transfer.get("destination_entity", "")
                ),
                "destination_position": position.to_dict(),
                "destination_inventory": str(
                    transfer.get("destination_inventory", "chest")
                ),
                "items": items,
                "wait_for_items": bool(
                    transfer.get("wait_for_items", False)
                ),
            },
            depends_on=(
                (previous_transfer,) if previous_transfer else ()
            ),
            idempotency_key=(
                f"{mission.spec.id}:{stage.id}:{plan_suffix}:"
                f"terminal-transfer:{index}"
            ),
        )
        actions.append(action)
        previous_transfer = action.id
    if actions:
        actions[0] = replace(
            actions[0],
            payload={
                **actions[0].payload,
                "bootstrap_selected_site": site.to_dict(),
                "bootstrap_patch_ids": list(site.resource_patch_ids),
            },
        )
    ir = _ir_from_build_actions(
        f"fresh-{plan_suffix}",
        actions,
        catalog,
        mission.capability_fingerprint,
    )
    registry = GeometryTemplateRegistry.load_default()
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
    plan = _bootstrap_plan(
        mission,
        stage,
        plan_suffix,
        tuple(actions),
        anchor=site.center,
        title=title,
        summary=summary,
        entity_previews=tuple(previews),
        required_items=dict(required),
        layout_contract=contract,
    )
    return plan, projection


def _temporary_smelting_fuel(
    catalog: PrototypeCatalog,
    iron_plates: int,
    copper_plates: int,
) -> int:
    fuel = 0
    for input_item, output_item, amount in (
        ("iron-ore", "iron-plate", iron_plates),
        ("copper-ore", "copper-plate", copper_plates),
    ):
        input_spec = catalog.items.get(input_item)
        output_spec = catalog.items.get(output_item)
        batch_limit = min(
            input_spec.stack_size if input_spec is not None else 50,
            output_spec.stack_size if output_spec is not None else 100,
        )
        full_batches, remainder = divmod(
            max(0, int(amount)),
            batch_limit,
        )
        fuel += full_batches * math.ceil(batch_limit / 10)
        if remainder:
            fuel += math.ceil(remainder / 10)
    return fuel


def temporary_furnace_positions(
    plan: PlanRevision,
) -> tuple[Position, ...]:
    return tuple(
        Position.from_dict(preview.get("position"))
        for preview in plan.entity_previews
        if preview.get("name") == "stone-furnace"
        and preview.get("role") == "temporary-furnace"
    )


def _bootstrap_plan(
    mission: MissionState,
    stage: MissionStage,
    suffix: str,
    actions: tuple[PlanAction, ...],
    *,
    anchor: Position,
    title: str,
    summary: str,
    entity_previews: tuple[dict[str, Any], ...] = (),
    required_items: dict[str, int] | None = None,
    layout_contract: LayoutContract,
) -> PlanRevision:
    required = dict(required_items or {})
    goal = _goal(mission, stage, suffix)
    package = _bootstrap_work_package(
        f"bootstrap-{suffix}-package",
        actions,
        required,
    )
    bounds = layout_contract.bounds
    area = (
        max(0.0, bounds.get("right", 0) - bounds.get("left", 0))
        * max(0.0, bounds.get("bottom", 0) - bounds.get("top", 0))
    )
    return PlanRevision(
        f"{mission.spec.id}-{suffix}",
        1,
        goal,
        title,
        summary,
        actions,
        entity_previews=entity_previews,
        required_items=required,
        acceptance_criteria=(
            "Every physical action commits exactly once.",
            "Bootstrap inventory accounting remains authoritative.",
        ),
        risk=RiskAssessment(),
        anchor=anchor,
        planner_version=FRESH_BOOTSTRAP_PLANNER_VERSION,
        work_packages=(package,),
        revision_schema=6,
        mission_id=mission.spec.id,
        mission_stage_id=stage.id,
        mission_envelope_hash=mission.envelope.envelope_hash,
        mission_quote={
            "materials": required,
            "power_kw": 0,
            "area_tiles": area,
            "capability_fingerprint": mission.capability_fingerprint,
            "strategy_id": FRESH_BOOTSTRAP_PLANNER_VERSION,
        },
        layout_contract=layout_contract,
    )


def _goal(
    mission: MissionState,
    stage: MissionStage,
    suffix: str,
) -> GoalSpec:
    event_id = int.from_bytes(
        hashlib.sha256(
            f"{mission.spec.id}:{stage.id}:{suffix}".encode("utf-8")
        ).digest()[:4],
        "big",
    )
    return GoalSpec(
        f"{mission.spec.id}:{stage.id}:{suffix}",
        stage.objective,
        stage.objective,
        mission.spec.owner_player,
        mission.spec.force,
        mission.spec.preferred_surfaces[0],
        created_event_id=event_id,
        constraints={"bootstrap_stage": stage.id},
    )


def _stage(mission: MissionState, suffix: str) -> MissionStage:
    return next(
        (
            value
            for value in mission.stages
            if value.id.endswith(f"-{suffix}")
        ),
        None,
    ) or _raise_missing_stage(suffix)


def _raise_missing_stage(suffix: str) -> MissionStage:
    raise FreshBootstrapError(f"bootstrap mission has no {suffix} stage")


def _hand_recipes_by_product(
    catalog: PrototypeCatalog,
) -> dict[str, RecipeSpec]:
    result: dict[str, RecipeSpec] = {}
    for recipe in sorted(catalog.recipes.values(), key=lambda value: value.name):
        if (
            not recipe.enabled
            or recipe.category
            not in {"crafting", "basic-crafting", "advanced-crafting"}
            or any(value.type != "item" for value in recipe.ingredients)
            or any(
                value.type != "item"
                or value.probability != 1
                or value.amount <= 0
                for value in recipe.products
            )
        ):
            continue
        for product in recipe.products:
            result.setdefault(product.name, recipe)
    return result


def _temporary_furnace_positions(
    site: BootstrapSite,
    context: dict[str, Any],
) -> tuple[Position, ...]:
    hard = _occupied_tiles(context)
    center_x = int(round(site.center.x))
    center_y = int(round(site.center.y))
    for row_offset in range(-32, 33, 4):
        positions = tuple(
            Position(
                center_x - 14 + index * 4,
                center_y + row_offset,
            )
            for index in range(TEMPORARY_FURNACE_COUNT)
        )
        if all(
            _point_in_site(value, site)
            and not (
                {
                    (x, y)
                    for x in range(int(value.x) - 1, int(value.x) + 2)
                    for y in range(int(value.y) - 1, int(value.y) + 2)
                }
                & hard
            )
            for value in positions
        ):
            return positions
    raise FreshBootstrapError("no temporary furnace row fits the selected site")


def _burner_drill_position(context: dict[str, Any]) -> Position:
    samples = (
        context.get("resource_samples_by_name") or {}
    ).get("coal", ())
    if not samples:
        raise FreshBootstrapError("survey has no coal for the burner seed")
    sample = Position.from_dict(samples[-1].get("position"))
    return Position(round(sample.x), round(sample.y))


def _compact_powered_lab(
    existing: Iterable[BlueprintEntity],
    site: BootstrapSite,
    blocked_tiles: set[tuple[int, int]],
    catalog: PrototypeCatalog,
) -> BlueprintEntity:
    entities = tuple(existing)
    prototype = catalog.entities.get("lab") or catalog.machines.get("lab")
    if prototype is None or not prototype.available:
        raise FreshBootstrapError("lab is not currently placeable")
    poles = tuple(
        sorted(
            (
                entity
                for entity in entities
                if entity.entity_type == "electric-pole"
                or entity.name.endswith("-electric-pole")
            ),
            key=lambda value: (
                (
                    0
                    if value.metadata.get("template_role")
                    == "power-output"
                    else 1
                ),
                value.position.y,
                value.position.x,
                value.id,
            ),
        )
    )
    if not poles:
        raise FreshBootstrapError(
            "compact steam/depot template exposes no powered lab anchor"
        )
    offsets = (
        (2, 0),
        (0, 2),
        (-2, 0),
        (0, -2),
        (2, 2),
        (-2, 2),
        (2, -2),
        (-2, -2),
    )
    for pole in poles:
        pole_spec = catalog.entities.get(pole.name)
        supply = float(
            getattr(pole_spec, "supply_area_distance", 0)
        )
        for dx, dy in offsets:
            position = pole.position.offset(dx, dy)
            candidate = BlueprintEntity(
                "fresh-research-lab",
                "lab",
                position,
                Direction.NORTH,
                entity_type=str(
                    getattr(
                        prototype,
                        "type",
                        getattr(prototype, "entity_type", "lab"),
                    )
                ),
                width=int(getattr(prototype, "width", 3)),
                height=int(getattr(prototype, "height", 3)),
                metadata={
                    "item": str(getattr(prototype, "item", "lab")),
                    "template_role": "bootstrap-research-lab",
                    "block_id": "bootstrap-power",
                },
            )
            if not _point_in_site(position, site):
                continue
            if any(
                candidate.bounds.intersects(entity.bounds)
                for entity in entities
            ):
                continue
            if _entity_tiles((candidate,)).intersection(blocked_tiles):
                continue
            if supply > 0 and max(abs(dx), abs(dy)) > supply:
                continue
            return candidate
    raise FreshBootstrapError(
        "no collision-free powered lab position fits the compact power block"
    )


def _ir_from_build_actions(
    label: str,
    actions: Iterable[PlanAction],
    catalog: PrototypeCatalog,
    capability_fingerprint: str,
) -> BlueprintIR:
    entities: list[BlueprintEntity] = []
    for action in actions:
        if action.type != "build":
            continue
        name = str(action.payload.get("entity", ""))
        prototype = catalog.entities.get(name) or catalog.machines.get(name)
        if prototype is None:
            raise FreshBootstrapError(f"catalog has no build entity {name}")
        entities.append(
            BlueprintEntity(
                action.id,
                name,
                Position.from_dict(action.payload.get("position")),
                int(action.payload.get("direction", 0)),
                entity_type=str(
                    getattr(
                        prototype,
                        "type",
                        getattr(prototype, "entity_type", ""),
                    )
                ),
                width=int(getattr(prototype, "width", 1)),
                height=int(getattr(prototype, "height", 1)),
                metadata={
                    "item": str(getattr(prototype, "item", name)),
                    "template_role": str(
                        action.payload.get("template_role", "")
                    ),
                },
            )
        )
    result = BlueprintIR(
        label,
        entities=tuple(entities),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return result


def _combine_ir(
    label: str,
    values: Iterable[BlueprintIR],
    *,
    extra_entities: tuple[BlueprintEntity, ...] = (),
    capability_fingerprint: str = "",
) -> BlueprintIR:
    irs = tuple(values)
    return BlueprintIR(
        label,
        entities=(
            *extra_entities,
            *(entity for value in irs for entity in value.entities),
        ),
        tiles=tuple(tile for value in irs for tile in value.tiles),
        wires=tuple(wire for value in irs for wire in value.wires),
        ports=tuple(port for value in irs for port in value.ports),
        capability_fingerprint=capability_fingerprint,
    )


def _trim_route_endpoint_overlaps(
    route: BlueprintIR,
    endpoint_entities: Iterable[BlueprintEntity],
) -> BlueprintIR:
    endpoints = tuple(endpoint_entities)
    entities = tuple(
        segment
        for segment in route.entities
        if not any(
            _tile(segment.position) == _tile(endpoint.position)
            for endpoint in endpoints
        )
    )
    if not entities:
        raise FreshBootstrapError(
            f"{route.label} has no exposed segment between its endpoints"
        )
    return replace(route, entities=entities)


def _starter_power_fluid_kind(entity: BlueprintEntity) -> str:
    if entity.name not in {"pipe", "pipe-to-ground"}:
        return ""
    material = str(entity.metadata.get("material_name", ""))
    if material in {"steam", "water"}:
        return material
    role = str(entity.metadata.get("template_role", ""))
    if role == "steam":
        return "steam"
    if role == "water-input":
        return "water"
    return ""


def _starter_power_fluid_tiles(
    entities: Iterable[BlueprintEntity],
) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    water: set[tuple[int, int]] = set()
    steam: set[tuple[int, int]] = set()
    for entity in entities:
        kind = _starter_power_fluid_kind(entity)
        if kind == "water":
            water.add(_tile(entity.position))
        elif kind == "steam":
            steam.add(_tile(entity.position))
    return water, steam


def _starter_power_fluid_guard_tiles(
    entities: Iterable[BlueprintEntity],
) -> set[tuple[int, int]]:
    _, steam = _starter_power_fluid_tiles(entities)
    return {
        (x + dx, y + dy)
        for x, y in steam
        for dx, dy in (
            (0, 0),
            (0, -1),
            (1, 0),
            (0, 1),
            (-1, 0),
        )
    }


def _connected_pipe_tiles(
    tiles: set[tuple[int, int]],
) -> set[tuple[int, int]]:
    if not tiles:
        return set()
    pending = [min(tiles, key=lambda value: (value[1], value[0]))]
    visited: set[tuple[int, int]] = set()
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        x, y = current
        pending.extend(
            neighbor
            for neighbor in (
                (x, y - 1),
                (x + 1, y),
                (x, y + 1),
                (x - 1, y),
            )
            if neighbor in tiles and neighbor not in visited
        )
    return visited


def _validate_starter_power_fluid_networks(ir: BlueprintIR) -> None:
    water, steam = _starter_power_fluid_tiles(ir.entities)
    if not water or not steam:
        raise FreshBootstrapError(
            "starter power layout is missing a typed water or steam network"
        )
    touching = sorted(
        (
            water_tile,
            steam_tile,
        )
        for water_tile in water
        for steam_tile in steam
        if (
            abs(water_tile[0] - steam_tile[0])
            + abs(water_tile[1] - steam_tile[1])
        )
        <= 1
    )
    if touching:
        water_tile, steam_tile = touching[0]
        raise FreshBootstrapError(
            "starter water route touches the steam manifold at "
            f"{water_tile[0]},{water_tile[1]} -> "
            f"{steam_tile[0]},{steam_tile[1]}"
        )
    for name, tiles in (("water", water), ("steam", steam)):
        connected = _connected_pipe_tiles(tiles)
        if connected != tiles:
            raise FreshBootstrapError(
                f"starter {name} pipe network is disconnected"
            )


def _empty_layout_contract(
    capability_fingerprint: str,
    world_profile_fingerprint: str,
    seed: int,
    *,
    label: str,
) -> LayoutContract:
    ir = BlueprintIR(label, capability_fingerprint=capability_fingerprint)
    registry = GeometryTemplateRegistry.load_default()
    return make_layout_contract(
        ir,
        registry,
        (),
        capability_fingerprint=capability_fingerprint,
        world_profile_fingerprint=world_profile_fingerprint,
        site_context={},
        seed=seed,
    )


def _water_tiles(context: dict[str, Any]) -> set[tuple[int, int]]:
    result: set[tuple[int, int]] = set()
    for row in context.get("water_rows", ()):
        y = int(row.get("y", 0))
        result.update(
            (x, y)
            for x in range(
                int(row.get("start_x", 0)),
                int(row.get("end_x", -1)) + 1,
            )
        )
    if not result:
        result.update(
            (
                int(math.floor(float(value.get("x", 0)))),
                int(math.floor(float(value.get("y", 0)))),
            )
            for value in context.get("water_samples", ())
        )
    return result


def _hard_blocked_tiles(
    context: dict[str, Any],
    *,
    allow_neutral_wrecks: bool = False,
) -> set[tuple[int, int]]:
    result = set(_water_tiles(context))
    for values in (
        context.get("resource_samples_by_name") or {}
    ).values():
        result.update(
            _tile(Position.from_dict(value.get("position")))
            for value in values
        )
    for value in context.get("blockers", ()):
        blocker_type = str(value.get("type", ""))
        if blocker_type in {"tree", "simple-entity"}:
            continue
        if allow_neutral_wrecks and _is_removable_wreck(value):
            continue
        bounds = _record_bounds(value)
        result.update(
            (x, y)
            for x in range(
                math.floor(bounds.left),
                math.ceil(bounds.right),
            )
            for y in range(
                math.floor(bounds.top),
                math.ceil(bounds.bottom),
            )
        )
    return result


def _occupied_tiles(context: dict[str, Any]) -> set[tuple[int, int]]:
    result = set(_hard_blocked_tiles(context))
    for value in context.get("blockers", ()):
        bounds = _record_bounds(value)
        result.update(
            (x, y)
            for x in range(
                math.floor(bounds.left),
                math.ceil(bounds.right),
            )
            for y in range(
                math.floor(bounds.top),
                math.ceil(bounds.bottom),
            )
        )
    return result


def _natural_obstacles_for_plan(
    plan: PlanRevision,
    context: dict[str, Any],
    catalog: PrototypeCatalog,
    *,
    include_wrecks: bool = False,
) -> tuple[dict[str, Any], ...]:
    footprints: list[AABB] = []
    for preview in plan.entity_previews:
        name = str(preview.get("name", ""))
        prototype = catalog.entities.get(name) or catalog.machines.get(name)
        if prototype is None:
            continue
        position = Position.from_dict(preview.get("position"))
        width = max(1, int(getattr(prototype, "width", 1)))
        height = max(1, int(getattr(prototype, "height", 1)))
        footprints.append(
            AABB(
                position.x - width / 2,
                position.y - height / 2,
                position.x + width / 2,
                position.y + height / 2,
            )
        )
    direction_vectors = {
        Direction.NORTH: (0, -1),
        Direction.EAST: (1, 0),
        Direction.SOUTH: (0, 1),
        Direction.WEST: (-1, 0),
    }
    for action in getattr(plan, "actions", ()):
        if action.type != "register_input":
            continue
        endpoint_position = Position.from_dict(
            action.payload.get("position")
        )
        vector = direction_vectors.get(
            int(action.payload.get("egress_direction", -1))
        )
        if vector is None:
            continue
        for distance in range(1, 7):
            position = endpoint_position.offset(
                vector[0] * distance,
                vector[1] * distance,
            )
            footprints.append(
                AABB(
                    position.x - 0.5,
                    position.y - 0.5,
                    position.x + 0.5,
                    position.y + 0.5,
                )
            )
    return tuple(
        value
        for value in context.get("blockers", ())
        if (
            str(value.get("type", "")) in {"tree", "simple-entity"}
            or (include_wrecks and _is_removable_wreck(value))
        )
        and any(
            _record_bounds(value).intersects(bounds)
            for bounds in footprints
        )
    )


def _is_removable_wreck(value: dict[str, Any]) -> bool:
    return (
        str(value.get("force", "")) == "neutral"
        and str(value.get("type", "")) == "simple-entity-with-owner"
        and str(value.get("name", "")).startswith(
            "crash-site-spaceship-wreck-small-"
        )
    )


def _guaranteed_natural_output(
    value: dict[str, Any],
    item: str,
) -> int:
    products = value.get("mineable_products")
    if products is None:
        return 1
    guaranteed = 0
    for product in products:
        if (
            str(product.get("type", "item")) != "item"
            or str(product.get("name", "")) != item
            or float(product.get("probability", 1) or 0) < 1
        ):
            continue
        raw_amount = product.get("amount")
        if raw_amount is None:
            raw_amount = product.get("amount_min", 0)
        guaranteed += max(0, math.floor(float(raw_amount or 0)))
    return guaranteed


def _natural_key(value: dict[str, Any]) -> str:
    unit_number = int(value.get("unit_number", 0) or 0)
    if unit_number:
        return str(unit_number)
    position = Position.from_dict(value.get("position"))
    return (
        f"{value.get('name', '')}:"
        f"{position.x:.3f}:{position.y:.3f}"
    )


def _record_bounds(value: dict[str, Any]) -> AABB:
    raw = value.get("bounding_box") or {}
    position = Position.from_dict(value.get("position"))
    if raw:
        left_top = raw.get("left_top") or {}
        right_bottom = raw.get("right_bottom") or {}
        if not isinstance(left_top, dict):
            left_top = {}
        if not isinstance(right_bottom, dict):
            right_bottom = {}
        left = float(
            raw.get(
                "left_top_x",
                raw.get("left", left_top.get("x", position.x - 0.5)),
            )
        )
        top = float(
            raw.get(
                "left_top_y",
                raw.get("top", left_top.get("y", position.y - 0.5)),
            )
        )
        right = float(
            raw.get(
                "right_bottom_x",
                raw.get(
                    "right",
                    right_bottom.get("x", position.x + 0.5),
                ),
            )
        )
        bottom = float(
            raw.get(
                "right_bottom_y",
                raw.get(
                    "bottom",
                    right_bottom.get("y", position.y + 0.5),
                ),
            )
        )
        if right > left and bottom > top:
            return AABB(left, top, right, bottom)
    return AABB(
        position.x - 0.5,
        position.y - 0.5,
        position.x + 0.5,
        position.y + 0.5,
    )


def _record_intersects(value: dict[str, Any], bounds: AABB) -> bool:
    return _record_bounds(value).intersects(bounds)


def _point_in_bounds(point: Position, bounds: AABB) -> bool:
    return (
        bounds.left <= point.x < bounds.right
        and bounds.top <= point.y < bounds.bottom
    )


def _tile_in_bounds(tile: tuple[int, int], bounds: AABB) -> bool:
    return (
        bounds.left <= tile[0] < bounds.right
        and bounds.top <= tile[1] < bounds.bottom
    )


def _point_in_site(point: Position, site: BootstrapSite) -> bool:
    return (
        site.bounds["left"] + 4 <= point.x <= site.bounds["right"] - 4
        and site.bounds["top"] + 4 <= point.y <= site.bounds["bottom"] - 4
    )


def _entity_tiles(
    entities: Iterable[BlueprintEntity],
) -> set[tuple[int, int]]:
    result: set[tuple[int, int]] = set()
    for entity in entities:
        bounds = entity.bounds
        result.update(
            (x, y)
            for x in range(math.floor(bounds.left), math.ceil(bounds.right))
            for y in range(math.floor(bounds.top), math.ceil(bounds.bottom))
        )
    return result


def _entity_intersects_tiles(
    entity: BlueprintEntity,
    tiles: set[tuple[int, int]],
) -> bool:
    return bool(_entity_tiles((entity,)) & tiles)


def _rotate(position: Position, turns: int) -> Position:
    turns %= 4
    if turns == 0:
        return position
    if turns == 1:
        return Position(-position.y, position.x)
    if turns == 2:
        return Position(-position.x, -position.y)
    return Position(position.y, -position.x)


def _tile(position: Position) -> tuple[int, int]:
    return (int(math.floor(position.x)), int(math.floor(position.y)))


def _distance(left: Position, right: Position) -> float:
    return math.hypot(left.x - right.x, left.y - right.y)


def _bounds_area(bounds: AABB | None) -> float:
    return 0.0 if bounds is None else bounds.width * bounds.height
