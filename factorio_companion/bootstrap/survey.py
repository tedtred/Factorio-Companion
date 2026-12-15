from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from factorio_companion.blueprint_ir import AABB
from factorio_companion.bootstrap.blueprints import empty_layout_contract
from factorio_companion.bootstrap.environment import water_tiles
from factorio_companion.bootstrap.geometry import (
    distance,
    point_in_bounds,
    record_intersects,
    tile_in_bounds,
)
from factorio_companion.bootstrap.plans import bootstrap_plan, mission_stage
from factorio_companion.bootstrap.types import (
    BOOTSTRAP_RADIUS,
    REQUIRED_STARTING_RESOURCES,
    SURVEY_SECTOR_RADIUS,
    BootstrapSite,
    FreshBootstrapError,
)
from factorio_companion.domain.mission import MissionState
from factorio_companion.domain.planning import PlanAction, PlanRevision
from factorio_companion.models import Direction, Position
from factorio_companion.world_state import ResourcePatch, SurveySector

_DEFAULT_ORIGIN = Position(0, 0)


def survey_sector_centers(
    origin: Position = _DEFAULT_ORIGIN,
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
            centers.append(Position(origin.x + x * step, origin.y - ring * step))
        for y in range(-ring + 1, ring + 1):
            centers.append(Position(origin.x + ring * step, origin.y + y * step))
        for x in range(ring - 1, -ring - 1, -1):
            centers.append(Position(origin.x + x * step, origin.y + ring * step))
        for y in range(ring - 1, -ring, -1):
            centers.append(Position(origin.x - ring * step, origin.y + y * step))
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
        sector.status == "complete" and sector.coverage_complete and sector.water_found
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
    stage = mission_stage(mission, "survey")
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
    contract = empty_layout_contract(
        mission.capability_fingerprint,
        world_profile_fingerprint,
        seed,
        label=f"survey-{batch_index}",
    )
    return bootstrap_plan(
        mission,
        stage,
        f"survey-{batch_index:03d}",
        actions,
        anchor=ordered[0],
        title=f"Fresh-world survey batch {batch_index}",
        summary=f"Walk and observe {len(actions)} immutable survey sectors.",
        layout_contract=contract,
    )


# The starter steam block is placed 6 to 22 tiles from the pump along one axis
# and has to sit at least 4 tiles inside the district, so a district only works
# when a pump lies just outside one of its edges.
_PUMP_REACH_TILES = 10
_PUMP_EDGE_MARGIN_TILES = 16


def _pump_reaches_district(pump: dict[str, Any], bounds: AABB) -> bool:
    position = Position.from_dict(pump.get("position"))
    # A pump faces the water, so its outlet points the opposite way. The water
    # pipe can only leave on that side.
    direction = int(pump.get("direction", Direction.NORTH))
    if direction == Direction.NORTH:
        gap = bounds.top - position.y
    elif direction == Direction.SOUTH:
        gap = position.y - bounds.bottom
    elif direction == Direction.WEST:
        gap = bounds.left - position.x
    elif direction == Direction.EAST:
        gap = position.x - bounds.right
    else:
        return False
    if not 0 <= gap <= _PUMP_REACH_TILES:
        return False
    if direction in (Direction.NORTH, Direction.SOUTH):
        return (
            bounds.left + _PUMP_EDGE_MARGIN_TILES
            <= position.x
            <= bounds.right - _PUMP_EDGE_MARGIN_TILES
        )
    return (
        bounds.top + _PUMP_EDGE_MARGIN_TILES
        <= position.y
        <= bounds.bottom - _PUMP_EDGE_MARGIN_TILES
    )


def site_reaches_water(site: BootstrapSite) -> bool:
    """Whether the site's pump can feed a steam block inside the district."""

    return _pump_reaches_district(
        site.offshore_pump,
        AABB(
            site.bounds["left"],
            site.bounds["top"],
            site.bounds["right"],
            site.bounds["bottom"],
        ),
    )


def select_bootstrap_site(
    site_context: dict[str, Any],
    patches: Iterable[ResourcePatch],
    *,
    origin: Position = _DEFAULT_ORIGIN,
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
    water = water_tiles(site_context)
    resource_points = tuple(
        Position.from_dict(value.get("position"))
        for values in (site_context.get("resource_samples_by_name") or {}).values()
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
            bool,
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
        if any(record_intersects(value, bounds) for value in cliffs):
            continue
        if any(point_in_bounds(point, bounds) for point in resource_points):
            continue
        if any(tile_in_bounds(value, bounds) for value in water):
            continue
        nearest_pump = min(
            pumps,
            key=lambda value: (
                not _pump_reaches_district(value, bounds),
                distance(center, Position.from_dict(value.get("position"))),
                float(value.get("position", {}).get("y", 0)),
                float(value.get("position", {}).get("x", 0)),
                int(value.get("direction", 0)),
            ),
        )
        pump_reachable = _pump_reaches_district(nearest_pump, bounds)
        pump_distance = distance(
            center, Position.from_dict(nearest_pump.get("position"))
        )
        if pump_distance > 160:
            continue
        chosen_patches = tuple(
            min(
                values,
                key=lambda value: (distance(center, value.center), value.id),
            )
            for _, values in sorted(patch_by_resource.items())
        )
        maximum_resource_distance = max(
            distance(center, value.center) for value in chosen_patches
        )
        if maximum_resource_distance > BOOTSTRAP_RADIUS:
            continue
        transport = (
            sum(distance(center, value.center) for value in chosen_patches)
            + pump_distance
        )
        clearable = sum(
            1 for value in ordinary_blockers if record_intersects(value, bounds)
        )
        score = (
            round(transport, 6),
            clearable,
            round(distance(origin, center), 6),
            float(center.y),
            float(center.x),
        )
        candidates.append(
            (
                not pump_reachable,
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
    _, score, center, pump, patch_ids = min(candidates)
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
