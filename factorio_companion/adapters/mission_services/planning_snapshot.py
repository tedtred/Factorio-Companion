"""Prepare bounded world snapshots for compatibility mission planning."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from factorio_companion.contracts.models.topology import PlanSketch
from factorio_companion.domain.factory_model import SourceCandidate
from factorio_companion.domain.mission import MissionState
from factorio_companion.models import Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner

MAX_DISCOVERY_RADIUS = 512
MAX_ADOPTED_SOURCES = 24
MAX_SOURCES_PER_MATERIAL = 2


def select_discovered_sources(
    candidates: tuple[SourceCandidate, ...],
    *,
    registered_items: set[str],
    registered_fluids: set[str],
) -> tuple[SourceCandidate, ...]:
    """Pick the best few candidates for each material without a contract."""

    ranked = sorted(
        candidates,
        key=lambda value: (
            not value.sustained,
            -value.rate_per_minute,
            value.distance,
            value.unit_number,
        ),
    )
    per_material: dict[tuple[str, str], int] = {}
    chosen: list[SourceCandidate] = []
    for candidate in ranked:
        registered = (
            registered_items if candidate.kind == "item" else registered_fluids
        )
        key = (candidate.kind, candidate.material)
        if candidate.material in registered or candidate.rate_per_minute < 1:
            continue
        if per_material.get(key, 0) >= MAX_SOURCES_PER_MATERIAL:
            continue
        per_material[key] = per_material.get(key, 0) + 1
        chosen.append(candidate)
        if len(chosen) >= MAX_ADOPTED_SOURCES:
            break
    return tuple(chosen)


class PlanningWorldPort(Protocol):
    def snapshot(self) -> WorldSnapshot: ...


@dataclass(frozen=True)
class SurveyScope:
    snapshot: WorldSnapshot
    surface: str
    center: Position
    radius: int
    zone_bounds: dict[str, Any]
    has_explicit_center: bool


class PreparePlanningSnapshot:
    def __init__(
        self,
        world: PlanningWorldPort,
        planner: ProceduralPlanner,
    ) -> None:
        self._world = world
        self._planner = planner

    def execute(
        self,
        mission: MissionState,
        *,
        sketch: PlanSketch | None = None,
        catalog: PrototypeCatalog | None = None,
    ) -> WorldSnapshot:
        scope = self._base_scope(mission)
        endpoints, fluid_endpoints = self._material_sources(
            mission,
            scope,
        )
        if sketch is not None and catalog is not None:
            scope = self._adjust_for_sketch(
                mission,
                scope,
                sketch,
                catalog,
                endpoints,
            )
        site_reader = getattr(self._world, "site_context", None)
        context = (
            site_reader(
                scope.surface,
                mission.spec.force,
                scope.center.to_dict(),
                scope.radius,
            )
            if callable(site_reader)
            else scope.snapshot.site_context
        )
        return replace(
            scope.snapshot,
            input_endpoints=endpoints,
            fluid_endpoints=fluid_endpoints,
            site_context=context,
        )

    def _base_scope(self, mission: MissionState) -> SurveyScope:
        snapshot = self._world.snapshot()
        surface = mission.envelope.approved_surfaces[0]
        player = next(
            (
                value
                for value in snapshot.players
                if value.index == mission.spec.owner_player
            ),
            None,
        )
        center = player.position if player is not None else Position(0, 0)
        radius = 256
        explicit_center = mission.spec.constraints.get("planning_center")
        has_explicit_center = isinstance(explicit_center, Mapping)
        if has_explicit_center:
            center = Position.from_dict(explicit_center)
        zone = next(
            (
                value
                for value in mission.envelope.expansion_zones
                if str(value.get("surface", surface)) == surface
            ),
            None,
        )
        zone_bounds: dict[str, Any] = {}
        if zone is not None and not has_explicit_center:
            zone_bounds = dict(zone.get("area") or zone)
            try:
                left = float(zone_bounds["left_top_x"])
                top = float(zone_bounds["left_top_y"])
                right = float(zone_bounds["right_bottom_x"])
                bottom = float(zone_bounds["right_bottom_y"])
                if right <= left or bottom <= top:
                    raise ValueError("mission zone has non-positive area")
                center = Position((left + right) / 2, (top + bottom) / 2)
                radius = max(
                    16,
                    min(
                        256,
                        math.ceil(max(right - left, bottom - top) / 2),
                    ),
                )
            except (KeyError, TypeError, ValueError):
                pass
        elif zone is not None:
            zone_bounds = dict(zone.get("area") or zone)
        return SurveyScope(
            snapshot,
            surface,
            center,
            radius,
            zone_bounds,
            has_explicit_center,
        )

    def _material_sources(
        self,
        mission: MissionState,
        scope: SurveyScope,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        endpoints, fluid_endpoints = self._registered_sources(mission, scope)
        if self._adopt_discovered_sources(
            mission,
            scope,
            endpoints,
            fluid_endpoints,
        ):
            endpoints, fluid_endpoints = self._registered_sources(mission, scope)
        return endpoints, fluid_endpoints

    def _adopt_discovered_sources(
        self,
        mission: MissionState,
        scope: SurveyScope,
        endpoints: list[dict[str, Any]],
        fluid_endpoints: list[dict[str, Any]],
    ) -> bool:
        """Register existing chests and tanks for materials nobody registered.

        A hand-registered input always wins: discovery only fills materials
        that have no contract yet. The contract records where material may be
        taken from; anything built against it still needs an approved plan.
        """

        discover = getattr(self._world, "discover_sources", None)
        adopt = getattr(self._world, "adopt_sources", None)
        if (
            not getattr(self._world, "auto_discover_sources", False)
            or not callable(discover)
            or not callable(adopt)
        ):
            return False
        try:
            candidates: tuple[SourceCandidate, ...] = discover(
                scope.surface,
                mission.spec.force,
                scope.center.to_dict(),
                min(MAX_DISCOVERY_RADIUS, scope.radius),
            )
            chosen = select_discovered_sources(
                candidates,
                registered_items={str(value.get("item", "")) for value in endpoints},
                registered_fluids={
                    str(value.get("fluid", "")) for value in fluid_endpoints
                },
            )
            if not chosen:
                return False
            adopt(
                scope.surface,
                mission.spec.force,
                mission.spec.owner_player,
                chosen,
            )
        except RuntimeError:
            # Discovery is an aid; planning continues with registered inputs.
            return False
        return True

    def _registered_sources(
        self,
        mission: MissionState,
        scope: SurveyScope,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        inputs_reader = getattr(self._world, "inputs", None)
        fluid_inputs_reader = getattr(self._world, "fluid_inputs", None)
        endpoints = (
            [
                {
                    **value.to_dict(),
                    "allocated_rate_per_minute": (value.allocated_rate_per_minute),
                    "available_rate_per_minute": (value.available_rate_per_minute),
                    "egress_available": value.egress_available,
                }
                for value in inputs_reader(
                    mission.spec.force,
                    scope.surface,
                    mission.spec.owner_player,
                )
            ]
            if callable(inputs_reader)
            else scope.snapshot.input_endpoints
        )
        fluid_endpoints = (
            [
                {
                    **value.to_dict(),
                    "allocated_rate_per_minute": (value.allocated_rate_per_minute),
                    "available_rate_per_minute": (value.available_rate_per_minute),
                }
                for value in fluid_inputs_reader(
                    mission.spec.force,
                    scope.surface,
                    mission.spec.owner_player,
                )
            ]
            if callable(fluid_inputs_reader)
            else scope.snapshot.fluid_endpoints
        )
        return endpoints, fluid_endpoints

    def _adjust_for_sketch(
        self,
        mission: MissionState,
        scope: SurveyScope,
        sketch: PlanSketch,
        catalog: PrototypeCatalog,
        endpoints: list[dict[str, Any]],
    ) -> SurveyScope:
        sketch_domain = str(sketch.strategy_preferences.get("domain", ""))
        radius = scope.radius
        if mission.spec.constraints.get(
            "mission_kind"
        ) == "legacy_catalog_campaign" and sketch_domain in {
            "resource-discovery",
            "mining",
            "rail-deliveries",
            "smelting",
        }:
            radius = max(radius, 384)
        target = str(sketch.strategy_preferences.get("target_item", ""))
        target_rate = float(
            sketch.strategy_preferences.get(
                "target_rate_per_minute",
                sketch.acceptance_metrics.get(target, 60),
            )
        )
        terminals = {
            str(value.get("item", ""))
            for value in endpoints
            if value.get("item") and str(value.get("item", "")) != target
        }
        requirements_builder = getattr(
            self._planner,
            "external_requirements",
            None,
        )
        try:
            requirements = (
                requirements_builder(
                    catalog,
                    target,
                    target_rate,
                    terminal_items=terminals,
                )
                if target and callable(requirements_builder)
                else {}
            )
        except ValueError:
            requirements = {}
        if sketch_domain == "science-labs":
            requirements = {
                str(item): 1.0
                for item in sketch.strategy_preferences.get(
                    "science_items",
                    (),
                )
                if str(item)
            }
        relevant_sources = [
            Position.from_dict(value.get("position"))
            for value in endpoints
            if str(value.get("item", "")) in requirements
            and (
                sketch_domain == "science-labs"
                or float(value.get("available_rate_per_minute", -1)) != 0
            )
        ]
        center = scope.center
        if relevant_sources:
            if (
                mission.spec.constraints.get("mission_kind")
                == "legacy_catalog_campaign"
            ):
                radius = max(radius, 384)
            center, radius = self._scope_for_sources(
                relevant_sources,
                radius,
            )
            center = self._clamp_to_zone(
                center,
                radius,
                scope.zone_bounds,
            )
        if (
            mission.spec.constraints.get("mission_kind") == "legacy_catalog_campaign"
            and sketch_domain == "rail-deliveries"
            and scope.has_explicit_center
        ):
            center = Position(
                center.x,
                center.y - min(256, radius),
            )
            center = self._clamp_to_zone(
                center,
                radius,
                scope.zone_bounds,
            )
        return replace(scope, center=center, radius=radius)

    @staticmethod
    def _scope_for_sources(
        sources: list[Position],
        radius: int,
    ) -> tuple[Position, int]:
        minimum_x = min(value.x for value in sources)
        maximum_x = max(value.x for value in sources)
        source_span = maximum_x - minimum_x
        required_radius = math.ceil(((source_span + 304) / 2) / 32) * 32
        radius = min(384, max(radius, required_radius))
        minimum_y = min(value.y for value in sources)
        maximum_y = max(value.y for value in sources)
        if radius > 256:
            center_x = minimum_x + radius - 32
            center_y = maximum_y - radius + 32
        else:
            center_x = (minimum_x + maximum_x + 144) / 2
            center_y = (minimum_y + maximum_y) / 2
        return (
            Position(
                math.floor(center_x / 32) * 32,
                math.floor((center_y + 16) / 32) * 32,
            ),
            radius,
        )

    @staticmethod
    def _clamp_to_zone(
        center: Position,
        radius: int,
        bounds: dict[str, Any],
    ) -> Position:
        try:
            left = float(bounds["left_top_x"])
            top = float(bounds["left_top_y"])
            right = float(bounds["right_bottom_x"])
            bottom = float(bounds["right_bottom_y"])
            return Position(
                min(right - radius, max(left + radius, center.x)),
                min(bottom - radius, max(top + radius, center.y)),
            )
        except (KeyError, TypeError, ValueError):
            return center
