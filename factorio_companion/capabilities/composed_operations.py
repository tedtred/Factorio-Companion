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
    Footprint,
    PlacementError,
    Tile,
    cover_with_poles,
    find_site,
    tile_distance,
)
from factorio_companion.toolbox.steam import (
    BOILER_TYPE,
    ENGINE_TYPE,
    PUMP_TYPE,
    STEAM_TYPES,
    plan_steam_block,
    steam_counts,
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
        self._pole_actions: dict[Tile, str] = {}
        pole_spec: EntitySpec | None = None

        steam_operations = [
            operation
            for operation in operations
            if self.catalog.entities[operation.entity].type in STEAM_TYPES
        ]
        steam_centre: Tile | None = None

        for operation in operations:
            spec = self.catalog.entities[operation.entity]
            if spec.type in STEAM_TYPES:
                # Boilers, engines and their pump are one connected machine,
                # so every steam step is laid out together at the first one.
                if steam_centre is None:
                    steam_centre = self._steam(
                        steam_operations,
                        anchors[operation.near],
                        context,
                        capabilities,
                        supply,
                        network,
                        blocked,
                        bounds,
                        actions,
                        previews,
                        required,
                    )
                anchors[operation.id] = steam_centre
                continue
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
            # Build from the far side back toward the depot, one after the
            # other, so the worker always has open ground behind it and never
            # walls itself into the middle of a dense block.
            previous = tuple(pole_ids[-1:])
            for footprint in sorted(
                layout.footprints,
                key=lambda value: (
                    -tile_distance(
                        (math.floor(value.center[0]), math.floor(value.center[1])),
                        depot,
                    ),
                    value.top,
                    value.left,
                ),
            ):
                center_x, center_y = footprint.center
                previous = (
                    self._add(
                        actions,
                        previews,
                        required,
                        operation.entity,
                        Position(center_x, center_y),
                        operation,
                        depends_on=previous,
                    ),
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

    def _steam(
        self,
        operations: list[PlaceOperation],
        near: Tile,
        context: dict[str, Any],
        capabilities: CapabilitySnapshot,
        supply: dict[str, int],
        network: list[Tile],
        blocked: set[Tile],
        bounds: tuple[int, int, int, int],
        actions: list[PlanAction],
        previews: list[dict[str, Any]],
        required: Counter[str],
    ) -> Tile:
        """Place a whole steam block on a shore and return its centre tile."""

        operation = operations[0]
        requested: Counter[str] = Counter()
        named: dict[str, EntitySpec] = {}
        for value in operations:
            spec = self.catalog.entities[value.entity]
            named.setdefault(spec.type, spec)
            if spec.name != named[spec.type].name:
                raise PlacementError(
                    f"one steam block cannot mix {named[spec.type].name} and "
                    f"{spec.name}"
                )
            requested[spec.type] += value.count
        engines, boilers = steam_counts(requested)
        block = plan_steam_block(
            boiler=named.get(BOILER_TYPE)
            or self._of_type(BOILER_TYPE, capabilities, supply),
            engine=named.get(ENGINE_TYPE)
            or self._of_type(ENGINE_TYPE, capabilities, supply),
            pump=named.get(PUMP_TYPE)
            or self._of_type(PUMP_TYPE, capabilities, supply),
            pipe=self._of_type("pipe", capabilities, supply),
            engines=engines,
            boilers=boilers,
            pump_sites=context.get("offshore_pump_placements", []),
            near=near,
            blocked=blocked,
            water=site_water_tiles(context),
            bounds=bounds,
        )
        for placement in block.placements:
            self._add(
                actions,
                previews,
                required,
                placement.entity,
                placement.position,
                operation,
                role=placement.role,
                direction=placement.direction,
                extra={
                    "footprint": {
                        "width": placement.width,
                        "height": placement.height,
                    }
                },
            )
        blocked |= block.occupied
        layout = BlockLayout(
            tuple(Footprint(*footprint) for footprint in block.engine_footprints),
            frozenset(block.pole_tiles - blocked),
            block.bounds,
        )
        pole_spec = self._pole(capabilities, supply)
        if not network:
            # No grid to join yet: the first pole beside the engines starts one.
            seed = cover_with_poles(layout, pole_spec.supply_area_distance)[0]
            self._pole_actions[seed] = self._add(
                actions,
                previews,
                required,
                pole_spec.name,
                Position(seed[0] + 0.5, seed[1] + 0.5),
                operation,
                role="power",
            )
            network.append(seed)
            blocked.add(seed)
        self._power(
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
        left, top, right, bottom = block.bounds
        blocked |= {
            (x, y) for x in range(left, right + 1) for y in range(top, bottom + 1)
        }
        blocked |= block.guard_tiles
        return ((left + right) // 2, (top + bottom) // 2)

    def _of_type(
        self,
        prototype_type: str,
        capabilities: CapabilitySnapshot,
        supply: dict[str, int],
    ) -> EntitySpec:
        """The placeable prototype of a type, preferring what the depot holds."""

        options = [
            spec
            for spec in self.catalog.entities.values()
            if spec.type == prototype_type and spec.name in capabilities.entities
        ]
        if not options:
            raise PlacementError(
                f"a steam block needs a {prototype_type}, and none is researched yet"
            )
        return min(
            options,
            key=lambda spec: (supply.get(spec.item or spec.name, 0) <= 0, spec.name),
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
            if target in network:
                continue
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
            previous = source
            for position in path[1:]:
                tile = position_tile(position)
                if tile in network:
                    previous = tile
                    continue
                # Each pole depends on the pole its wire really comes from.
                # Chaining poles in creation order instead can contradict the
                # wiring and leave the work packages with a dependency cycle.
                parent_id = self._pole_actions.get(previous, "")
                action_id = self._add(
                    actions,
                    previews,
                    required,
                    pole_spec.name,
                    Position(tile[0] + 0.5, tile[1] + 0.5),
                    operation,
                    role="power",
                    depends_on=(parent_id,) if parent_id else (),
                    extra={
                        "power_parent_position": Position(
                            previous[0] + 0.5, previous[1] + 0.5
                        ).to_dict()
                    },
                )
                self._pole_actions[tile] = action_id
                pole_ids.append(action_id)
                network.append(tile)
                blocked.add(tile)
                previous = tile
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
        extra: dict[str, Any] | None = None,
        direction: int = Direction.NORTH,
    ) -> str:
        action_id = f"build-{len(actions):04d}-{entity}"
        spec = self.catalog.entities.get(entity)
        item = spec.item if spec is not None and spec.item else entity
        common = {
            "position": position.to_dict(),
            "direction": int(direction),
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
                    **(extra or {}),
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
