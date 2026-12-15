"""Compile a chain of typed placement steps into an approval-gated plan.

The steps come from the model or from the offline interpreter and say only
*what* to place and *near what*. Every tile here is chosen by the placer:
free ground inside the approved zone, electric poles picked by prototype type
from what the depot holds, and a wire run back to live power.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any

from factorio_companion.capabilities.site_support import (
    area_for_previews,
    position_tile,
    preview_area,
    site_blocked_tiles,
    site_water_tiles,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.domain.enums import RiskLevel
from factorio_companion.domain.gameplay import GoalSpec, RiskAssessment
from factorio_companion.domain.mission import MissionStage, MissionState
from factorio_companion.domain.planning import (
    PlanAction,
    PlanRevision,
    VerificationSpec,
)
from factorio_companion.domain.technology import CapabilitySnapshot
from factorio_companion.geometry.routing import bounded_wire_path
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import EntitySpec, PrototypeCatalog
from factorio_companion.planning.packages import make_work_packages
from factorio_companion.toolbox.operations import (
    OperationError,
    PlaceOperation,
    parse_operations,
)
from factorio_companion.toolbox.placer import (
    BlockLayout,
    PlacementError,
    Tile,
    cover_with_poles,
    find_site,
    tile_distance,
)

DOMAIN = "composed-operations"

# Prototype types that draw electricity. Mechanics, not names, so modded
# prototypes of these types get poles too.
POWERED_TYPES = frozenset(
    {
        "accumulator",
        "beacon",
        "electric-turret",
        "lamp",
        "radar",
        "roboport",
        "solar-panel",
    }
)


class ComposedOperationsCapabilityPlanner:
    id = "composed-operations-v1"

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
    ):
        self.mission = mission
        self.stage = stage
        self.snapshot = snapshot
        self.catalog = catalog
        self._compiled: dict[str, PlanRevision] = {}

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        if domain != DOMAIN:
            return False, (
                f"domain {domain or 'unspecified'} is not a composed operation",
            )
        reasons: list[str] = []
        try:
            operations = parse_operations(self.stage.verification.get("operations"))
        except OperationError as exc:
            return False, (str(exc),)
        for operation in operations:
            if operation.entity not in self.catalog.entities:
                reasons.append(f"{operation.entity} is not a known entity")
            elif operation.entity not in capabilities.entities:
                reasons.append(f"{operation.entity} is not currently placeable")
        return not reasons, tuple(reasons)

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
            area_tiles=preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=900.0 - len(plan.actions) / 1000.0,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def verify(
        self,
        plan: PlanRevision,
        observation: dict[str, Any],
    ) -> dict[str, Any]:
        del plan
        return {"ok": bool(observation.get("ok", False))}

    # -- planning ---------------------------------------------------------

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        try:
            plan = self._build(sketch, capabilities)
        except (OperationError, PlacementError) as exc:
            raise MissionStrategyRequired(str(exc)) from exc
        self._compiled[sketch.id] = plan
        return plan

    def _build(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        operations = parse_operations(self.stage.verification.get("operations"))
        surface = sketch.surfaces[0]
        context = self.snapshot.site_context or {}
        zone = self.mission.envelope.expansion_zones[0]
        bounds_data = dict(zone.get("area") or zone)
        bounds = (
            math.ceil(float(bounds_data["left_top_x"])),
            math.ceil(float(bounds_data["left_top_y"])),
            math.floor(float(bounds_data["right_bottom_x"])) - 1,
            math.floor(float(bounds_data["right_bottom_y"])) - 1,
        )
        power_poles = [
            position_tile(Position.from_dict(value.get("position")))
            for value in context.get("power_poles", [])
        ]
        resource_tiles = {
            position_tile(Position.from_dict(value.get("position")))
            for values in context.get("resource_samples_by_name", {}).values()
            for value in values
        }
        blocked = site_blocked_tiles(context) | site_water_tiles(context)
        blocked |= resource_tiles
        supply = self._supply(surface)
        depot = self._depot_tile(surface)
        anchors: dict[str, Tile] = {
            "depot": depot,
            "player": self._player_tile(depot),
            "power": min(
                power_poles,
                key=lambda tile: (tile_distance(tile, depot), tile[1], tile[0]),
                default=depot,
            ),
        }

        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        network = list(power_poles)
        pole_spec: EntitySpec | None = None

        for operation in operations:
            spec = self.catalog.entities[operation.entity]
            powered = spec.type in POWERED_TYPES
            if powered and pole_spec is None:
                pole_spec = self._pole(capabilities, supply)
            if powered and not network:
                raise PlacementError(
                    f"{operation.entity} needs electricity and there is no "
                    "power pole in the approved zone to connect to"
                )
            layout = find_site(
                anchors[operation.near],
                operation.count,
                spec.width,
                spec.height,
                blocked,
                bounds,
                operation.arrangement,
                pole_lanes=powered,
                margin=2 if operation.near == "depot" else 1,
            )
            blocked |= layout.occupied() | set(layout.lane_tiles)
            left, top, right, bottom = layout.bounds
            blocked |= {
                (x, y)
                for x in range(left - 1, right + 2)
                for y in range(top - 1, bottom + 2)
            }
            anchors[operation.id] = ((left + right) // 2, (top + bottom) // 2)
            pole_ids: list[str] = []
            if powered and pole_spec is not None:
                pole_ids = self._power(
                    layout,
                    pole_spec,
                    network,
                    blocked,
                    bounds,
                    operation,
                    actions,
                    previews,
                    required,
                )
            for footprint in layout.footprints:
                center_x, center_y = footprint.center
                self._add(
                    actions,
                    previews,
                    required,
                    operation.entity,
                    Position(center_x, center_y),
                    operation,
                    depends_on=tuple(pole_ids[-1:]),
                )

        short = {
            item: count - supply.get(item, 0)
            for item, count in sorted(required.items())
            if supply.get(item, 0) < count
        }
        if short:
            listing = ", ".join(f"{count} more {item}" for item, count in short.items())
            raise PlacementError(f"the supply depot needs {listing}")

        packages = make_work_packages(
            actions,
            self.catalog,
            Position(depot[0] + 0.5, depot[1] + 0.5),
            package_count=2,
        )
        summary = "; ".join(
            f"{operation.count} x {operation.entity}" for operation in operations
        )
        first = Position.from_dict(previews[0]["position"])
        quote = {
            "materials": dict(required),
            "power_kw": 0.0,
            "area_tiles": area_for_previews(previews),
        }
        return PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=GoalSpec(
                id=f"{self.mission.spec.id}-{self.stage.id}-goal",
                text=self.stage.objective,
                title=self.stage.objective,
                player_index=self.mission.spec.owner_player,
                force=self.mission.spec.force,
                surface=surface,
            ),
            title=self.stage.objective,
            summary=f"Place {summary} on free ground and connect power.",
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Every approved entity is built at its approved position.",
                "Entities that use electricity are inside a pole's supply area.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=first,
            planner_version=self.id,
            work_packages=tuple(packages),
            verification=VerificationSpec(
                "",
                0,
                0,
                warmup_ticks=0,
                window_ticks=0,
                deadline_ticks=3600,
                domain=DOMAIN,
            ),
            revision_schema=6,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )

    def _power(
        self,
        layout: BlockLayout,
        pole_spec: EntitySpec,
        network: list[Tile],
        blocked: set[Tile],
        bounds: tuple[int, int, int, int],
        operation: PlaceOperation,
        actions: list[PlanAction],
        previews: list[dict[str, Any]],
        required: Counter[str],
    ) -> list[str]:
        """Add poles that cover the block and chain them back to ``network``."""

        wire = max(2.0, pole_spec.max_wire_distance - 0.5)
        pole_ids: list[str] = []
        pending = cover_with_poles(layout, pole_spec.supply_area_distance)
        while pending:
            target = min(
                pending,
                key=lambda tile: (
                    min(tile_distance(tile, pole) for pole in network),
                    tile[1],
                    tile[0],
                ),
            )
            pending.remove(target)
            source = min(
                network,
                key=lambda tile: (tile_distance(tile, target), tile[1], tile[0]),
            )
            route_blocked = set(blocked)
            route_blocked.discard(source)
            route_blocked.discard(target)
            path = bounded_wire_path(
                Position(source[0] + 0.5, source[1] + 0.5),
                Position(target[0] + 0.5, target[1] + 0.5),
                route_blocked,
                wire,
                bounds,
            )
            if not path:
                raise PlacementError(
                    f"no clear run for electric poles reaches the {operation.entity} "
                    "site from the existing power network"
                )
            for position in path[1:]:
                tile = position_tile(position)
                if tile in network:
                    continue
                pole_ids.append(
                    self._add(
                        actions,
                        previews,
                        required,
                        pole_spec.name,
                        Position(tile[0] + 0.5, tile[1] + 0.5),
                        operation,
                        role="power",
                        depends_on=tuple(pole_ids[-1:]),
                    )
                )
                network.append(tile)
                blocked.add(tile)
        return pole_ids

    def _add(
        self,
        actions: list[PlanAction],
        previews: list[dict[str, Any]],
        required: Counter[str],
        entity: str,
        position: Position,
        operation: PlaceOperation,
        *,
        role: str = "placement",
        depends_on: tuple[str, ...] = (),
    ) -> str:
        action_id = f"build-{len(actions):04d}-{entity}"
        spec = self.catalog.entities.get(entity)
        item = spec.item if spec is not None and spec.item else entity
        common = {
            "position": position.to_dict(),
            "direction": Direction.NORTH,
            "role": role,
            "block_id": operation.id,
        }
        actions.append(
            PlanAction(
                action_id,
                "build",
                f"Build {entity} for {operation.id}.",
                {
                    "entity": entity,
                    "item": item,
                    "owner_player": self.mission.spec.owner_player,
                    **common,
                },
                depends_on=depends_on,
                preconditions=(
                    "approved_revision",
                    "reserved_area",
                    "reserved_item",
                ),
                idempotency_key=(f"{self.mission.spec.id}:{self.stage.id}:{action_id}"),
            )
        )
        previews.append({"name": entity, **common})
        required[item] += 1
        return action_id

    def _pole(
        self,
        capabilities: CapabilitySnapshot,
        supply: dict[str, int],
    ) -> EntitySpec:
        """The one-tile pole in the depot with the widest supply area."""

        poles = [
            spec
            for spec in self.catalog.entities.values()
            if spec.type == "electric-pole"
            and spec.width == 1
            and spec.height == 1
            and spec.supply_area_distance > 0
            and spec.name in capabilities.entities
        ]
        if not poles:
            raise PlacementError("no electric pole is researched yet")
        stocked = [spec for spec in poles if supply.get(spec.item or spec.name, 0) > 0]
        if not stocked:
            names = ", ".join(sorted(spec.name for spec in poles))
            raise PlacementError(
                f"the supply depot holds no electric poles (any of: {names})"
            )
        return max(
            stocked,
            key=lambda spec: (spec.supply_area_distance, spec.max_wire_distance),
        )

    def _supply(self, surface: str) -> dict[str, int]:
        totals: Counter[str] = Counter()
        for chest in self.snapshot.supply_chests.get(self.mission.spec.force, []):
            if str(chest.get("surface", surface)) != surface:
                continue
            for name, count in dict(chest.get("inventory") or {}).items():
                totals[str(name)] += int(count)
        return dict(totals)

    def _depot_tile(self, surface: str) -> Tile:
        chests = [
            chest
            for chest in self.snapshot.supply_chests.get(self.mission.spec.force, [])
            if str(chest.get("surface", surface)) == surface
        ]
        if not chests:
            raise PlacementError(
                "there is no supply depot on this surface to build from"
            )
        tiles = sorted(
            position_tile(Position.from_dict(chest.get("position"))) for chest in chests
        )
        return tiles[len(tiles) // 2]

    def _player_tile(self, fallback: Tile) -> Tile:
        for player in self.snapshot.players:
            if player.index == self.mission.spec.owner_player:
                return position_tile(player.position)
        return fallback
