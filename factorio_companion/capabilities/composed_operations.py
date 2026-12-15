"""Compile a chain of typed placement steps into an approval-gated plan.

The steps come from the model or from the offline interpreter and say only
*what* to place and *near what*. Every tile here is chosen by the placer:
free ground inside the approved zone, electric poles picked by prototype type
from what the depot holds, and a wire run back to live power.

A fortify step names a side of the base. The line is measured from the
force's own buildings, sized to what the depot holds, and its turrets are
loaded with ammunition chosen by category from live prototypes.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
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
from factorio_companion.domain.gameplay import GoalSpec, InputEndpoint, RiskAssessment
from factorio_companion.domain.mission import MissionStage, MissionState
from factorio_companion.domain.planning import (
    PlanAction,
    PlanRevision,
    VerificationSpec,
)
from factorio_companion.domain.technology import CapabilitySnapshot
from factorio_companion.geometry.routing import (
    bounded_path,
    bounded_wire_path,
    direction_between,
    maximum_route_tiles,
)
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import EntitySpec, PrototypeCatalog
from factorio_companion.planning.compact.contracts import (
    reserved_endpoint_egress_tiles,
)
from factorio_companion.planning.packages import make_work_packages
from factorio_companion.toolbox.operations import (
    AMMO_PER_TURRET,
    CRAFTING_MACHINE_TYPES,
    MAX_FORTIFY_TURRETS,
    MAX_FORTIFY_WALLS,
    MAX_TRANSFER_BELTS,
    OUTPUT_ANCHOR,
    ROBOTS_PER_ROBOPORT,
    AddMachinesOperation,
    ConnectPowerOperation,
    FortifyOperation,
    Operation,
    OperationError,
    PlaceOperation,
    TransferOperation,
    parse_operations,
)
from factorio_companion.toolbox.placer import (
    BlockLayout,
    Footprint,
    PlacementError,
    Tile,
    cover_footprints_with_poles,
    cover_with_poles,
    extend_site,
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

# Existing defences do not count as the base when measuring its edge, so
# asking twice does not push the second line outside the first.
DEFENCE_TYPES = frozenset(
    {
        "ammo-turret",
        "artillery-turret",
        "electric-turret",
        "fluid-turret",
        "gate",
        "land-mine",
        "wall",
    }
)
# Tiles the line reaches past each end of the base.
FORTIFY_OVERHANG = 3
# Walking room between the turrets and the base.
FORTIFY_CLEARANCE = 3
# Free tiles between the wall and the turrets behind it.
FORTIFY_TURRET_GAP = 1
# One turret per this many tiles of line; a gun turret reaches further.
FORTIFY_TURRET_SPACING = 10
# A roboport's logistic area reaches 25 tiles in the base game. Two output
# chests this close together share one roboport.
ROBOPORT_COVER = 20


@dataclass
class _Draft:
    """What one compile has decided so far: tiles taken, poles live, actions."""

    capabilities: CapabilitySnapshot
    bounds: tuple[int, int, int, int]
    blocked: set[Tile]
    supply: dict[str, int]
    network: list[Tile]
    has_source: bool
    anchors: dict[str, Tile]
    own_entities: list[dict[str, Any]]
    actions: list[PlanAction] = field(default_factory=list)
    previews: list[dict[str, Any]] = field(default_factory=list)
    required: Counter[str] = field(default_factory=Counter)
    pole_spec: EntitySpec | None = None
    # The build action of each new pole, by tile, so a wire's child can wait
    # for the pole it really hangs from.
    pole_actions: dict[Tile, str] = field(default_factory=dict)
    # Roboports this plan builds: build action, position and centre tile.
    roboports: list[tuple[str, Position, Tile]] = field(default_factory=list)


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
            if isinstance(operation, FortifyOperation):
                for entity in operation.entities():
                    if entity not in self.catalog.entities:
                        reasons.append(f"{entity} is not a known entity")
                    elif entity not in capabilities.entities:
                        reasons.append(f"{entity} is not currently placeable")
                continue
            if (
                isinstance(operation, AddMachinesOperation)
                and operation.recipe not in self.catalog.recipes
            ):
                reasons.append(f"{operation.recipe} is not a known recipe")
            if (
                isinstance(operation, TransferOperation)
                and operation.item not in self.catalog.items
            ):
                reasons.append(f"{operation.item} is not a known item")
            if not isinstance(operation, PlaceOperation) and not operation.entity:
                continue  # resolved from what is already built
            if operation.entity not in self.catalog.entities:
                reasons.append(f"{operation.entity} is not a known entity")
            elif (
                not isinstance(operation, ConnectPowerOperation)
                and operation.entity not in capabilities.entities
            ):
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
        draft = self._draft(surface, capabilities)
        notes: list[str] = []
        steam_operations = [
            operation
            for operation in operations
            if isinstance(operation, PlaceOperation)
            and operation.entity in self.catalog.entities
            and self.catalog.entities[operation.entity].type in STEAM_TYPES
        ]
        steam_centre: Tile | None = None
        for index, operation in enumerate(operations):
            if isinstance(operation, FortifyOperation):
                draft.anchors[operation.id] = self._fortify(
                    draft, operation, surface, notes
                )
            elif isinstance(operation, ConnectPowerOperation):
                self._connect_power(draft, operation, operations[:index])
            elif isinstance(operation, TransferOperation):
                self._transfer(draft, operation)
            elif operation in steam_operations:
                # Boilers, engines and their pump are one connected machine,
                # so every steam step is laid out together at the first one.
                if steam_centre is None:
                    steam_centre = self._steam(
                        draft, steam_operations, draft.anchors[operation.near]
                    )
                draft.anchors[operation.id] = steam_centre
            elif not self._shares_roboport(draft, operation):
                self._place_block(draft, operation)
        if self.stage.verification.get("load_robots"):
            self._load_robots(draft, notes)

        short = {
            item: count - draft.supply.get(item, 0)
            for item, count in sorted(draft.required.items())
            if draft.supply.get(item, 0) < count
        }
        if short:
            listing = ", ".join(f"{count} more {item}" for item, count in short.items())
            raise PlacementError(f"the supply depot needs {listing}")

        depot = draft.anchors["depot"]
        packages = make_work_packages(
            draft.actions,
            self.catalog,
            Position(depot[0] + 0.5, depot[1] + 0.5),
            package_count=2,
        )
        summary = "; ".join(operation.describe() for operation in operations)
        detail = f"Build {summary} on free ground and connect power."
        if any(isinstance(value, FortifyOperation) for value in operations):
            counts = Counter(str(preview["name"]) for preview in draft.previews)
            built = ", ".join(
                f"{count} {name}" for name, count in sorted(counts.items())
            )
            detail = f"Build {summary}: {built}."
        if notes:
            detail += " " + " ".join(notes)
        quote = {
            "materials": dict(draft.required),
            "power_kw": 0.0,
            "area_tiles": area_for_previews(draft.previews),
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
            summary=detail,
            actions=tuple(draft.actions),
            entity_previews=tuple(draft.previews),
            required_items=dict(draft.required),
            acceptance_criteria=(
                "Every approved entity is built at its approved position.",
                "Entities that use electricity are inside a pole's supply area.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=Position.from_dict(draft.previews[0]["position"]),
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

    def _draft(self, surface: str, capabilities: CapabilitySnapshot) -> _Draft:
        context = self.snapshot.site_context or {}
        zone = self.mission.envelope.expansion_zones[0]
        bounds_data = dict(zone.get("area") or zone)
        bounds = (
            math.ceil(float(bounds_data["left_top_x"])),
            math.ceil(float(bounds_data["left_top_y"])),
            math.floor(float(bounds_data["right_bottom_x"])) - 1,
            math.floor(float(bounds_data["right_bottom_y"])) - 1,
        )
        # Only poles on a network that has a power source count as power. With
        # no source reported at all (older contexts) every pole is trusted.
        producers = context.get("power_producers")
        live_networks = {
            int(value.get("electric_network_id", 0) or 0) for value in producers or []
        } - {0}
        power_poles = [
            position_tile(Position.from_dict(value.get("position")))
            for value in context.get("power_poles", [])
            if not live_networks
            or int(value.get("electric_network_id", 0) or 0) in live_networks
        ]
        resource_tiles = {
            position_tile(Position.from_dict(value.get("position")))
            for values in context.get("resource_samples_by_name", {}).values()
            for value in values
        }
        depot = self._depot_tile(surface)
        return _Draft(
            capabilities=capabilities,
            bounds=bounds,
            blocked=site_blocked_tiles(context)
            | site_water_tiles(context)
            | resource_tiles,
            supply=self._supply(surface),
            network=list(power_poles),
            # A reported, empty source list means nothing makes electricity.
            has_source=producers is None or bool(producers),
            anchors={
                "depot": depot,
                "player": self._player_tile(depot),
                "power": min(
                    power_poles,
                    key=lambda tile: (tile_distance(tile, depot), tile[1], tile[0]),
                    default=depot,
                ),
            },
            own_entities=[
                value
                for value in context.get("blockers", [])
                if str(value.get("force") or "") == self.mission.spec.force
            ],
        )

    def _fortify(
        self,
        draft: _Draft,
        operation: FortifyOperation,
        surface: str,
        notes: list[str],
    ) -> Tile:
        """Lay a wall with turrets behind it along one side of the base.

        Returns the middle tile of the line. Tiles that are already occupied
        are left as gaps, so belts, rails and water crossing the line survive.
        """

        context = self.snapshot.site_context or {}
        blocked = draft.blocked
        bounds = draft.bounds
        supply = draft.supply
        wall = self.catalog.entities.get(operation.wall) if operation.wall else None
        turret = (
            self.catalog.entities.get(operation.turret) if operation.turret else None
        )
        if wall is not None and (wall.width, wall.height) != (1, 1):
            raise PlacementError(f"{wall.name} is not a one-tile wall")
        turret_size = max(turret.width, turret.height) if turret is not None else 0
        base_left, base_top, base_right, base_bottom = self._base_bounds(
            context, surface, bounds
        )
        left, top, right, bottom = bounds
        horizontal = operation.side in {"north", "south"}
        # ``depth`` counts tiles from the wall line toward the base.
        offset = (
            FORTIFY_CLEARANCE
            + turret_size
            + (FORTIFY_TURRET_GAP + 1 if wall is not None else 0)
        )
        if operation.side == "west":
            line, inward, limit = base_left - offset, 1, left
        elif operation.side == "east":
            line, inward, limit = base_right + offset, -1, right
        elif operation.side == "north":
            line, inward, limit = base_top - offset, 1, top
        else:
            line, inward, limit = base_bottom + offset, -1, bottom
        if (line - limit) * inward < 0:
            raise PlacementError(
                f"the {operation.side} edge of the base is too close to the edge "
                "of the approved zone for a defensive line"
            )
        start = (base_left if horizontal else base_top) - FORTIFY_OVERHANG
        end = (base_right if horizontal else base_bottom) + FORTIFY_OVERHANG
        start = max(start, left if horizontal else top)
        end = min(end, right if horizontal else bottom)
        wall_item = (wall.item or wall.name) if wall is not None else ""
        turret_item = (turret.item or turret.name) if turret is not None else ""
        length = end - start + 1
        if wall is not None:
            stock = min(MAX_FORTIFY_WALLS, supply.get(wall_item, 0))
            if stock < 1:
                raise PlacementError(f"the supply depot needs {wall_item}")
            if stock < length:
                # Not enough for the whole side: cover its middle.
                middle = (start + end) // 2
                start = middle - stock // 2
                end = start + stock - 1
                notes.append(
                    f"The depot's {stock} {wall_item} cover {stock} of the "
                    f"{length} tiles on that side."
                )
                length = stock

        def tile(along: int, depth: int) -> Tile:
            across = line + inward * depth
            return (along, across) if horizontal else (across, along)

        walls_built = 0
        if wall is not None:
            for along in range(start, end + 1):
                spot = tile(along, 0)
                if spot in blocked:
                    continue
                blocked.add(spot)
                self._add(
                    draft,
                    wall.name,
                    Position(spot[0] + 0.5, spot[1] + 0.5),
                    operation.id,
                    role="wall",
                )
                walls_built += 1
            if walls_built == 0:
                raise PlacementError(
                    f"every tile of the {operation.side} line is already occupied"
                )
        turret_ids: list[tuple[str, Position]] = []
        if turret is not None:
            stock = min(MAX_FORTIFY_TURRETS, supply.get(turret_item, 0))
            if stock < 1:
                raise PlacementError(f"the supply depot needs {turret_item}")
            wanted = max(2, math.ceil(length / FORTIFY_TURRET_SPACING))
            wanted = min(wanted, stock, max(1, length // (turret_size + 1)))
            first_depth = FORTIFY_TURRET_GAP + 1 if wall is not None else 0
            for index in range(wanted):
                centre = start + round((index + 0.5) * length / wanted)
                origin = self._turret_origin(
                    centre - turret_size // 2,
                    start,
                    end,
                    turret_size,
                    first_depth,
                    tile,
                    blocked,
                )
                if origin is None:
                    continue
                tiles = [
                    tile(origin + along, first_depth + depth)
                    for along in range(turret_size)
                    for depth in range(turret_size)
                ]
                blocked.update(tiles)
                position = Position(
                    min(x for x, _ in tiles) + turret_size / 2,
                    min(y for _, y in tiles) + turret_size / 2,
                )
                turret_ids.append(
                    (
                        self._add(
                            draft,
                            turret.name,
                            position,
                            operation.id,
                            role="turret",
                        ),
                        position,
                    )
                )
            if not turret_ids:
                raise PlacementError(
                    f"no free ground for a {turret.name} behind the "
                    f"{operation.side} line"
                )
            self._load_turrets(
                operation,
                turret,
                turret_ids,
                supply,
                draft.actions,
                draft.required,
                notes,
            )
        middle_along = (start + end) // 2
        return tile(middle_along, 0)

    @staticmethod
    def _turret_origin(
        preferred: int,
        start: int,
        end: int,
        size: int,
        first_depth: int,
        tile: Any,
        blocked: set[Tile],
    ) -> int | None:
        """The free slot along the line nearest the preferred one."""

        for shift in (0, 1, -1, 2, -2, 3, -3, 4, -4):
            origin = preferred + shift
            if origin < start or origin + size - 1 > end:
                continue
            if all(
                tile(origin + along, first_depth + depth) not in blocked
                for along in range(size)
                for depth in range(size)
            ):
                return origin
        return None

    def _load_turrets(
        self,
        operation: FortifyOperation,
        turret: EntitySpec,
        turrets: list[tuple[str, Position]],
        supply: dict[str, int],
        actions: list[PlanAction],
        required: Counter[str],
        notes: list[str],
    ) -> None:
        """Add one ammunition step per new turret, from what the depot holds."""

        fitting = [
            item.name
            for item in self.catalog.items.values()
            if item.ammo_category
            and item.ammo_category in turret.ammo_categories
            and supply.get(item.name, 0) > 0
        ]
        if not fitting:
            notes.append(
                f"The depot holds no ammunition for {turret.name}, so the "
                "turrets are built empty."
            )
            return
        ammo = min(fitting, key=lambda name: (-supply[name], name))
        share = min(AMMO_PER_TURRET, supply[ammo] // len(turrets))
        if share < 1:
            notes.append(
                f"The depot's {supply[ammo]} {ammo} do not cover "
                f"{len(turrets)} turrets, so they are built empty."
            )
            return
        for build_id, position in turrets:
            action_id = f"load-{len(actions):04d}-{turret.name}"
            actions.append(
                PlanAction(
                    action_id,
                    "load_ammo",
                    f"Load {share} {ammo} into {turret.name} for {operation.id}.",
                    {
                        "entity": turret.name,
                        "position": position.to_dict(),
                        "unit_number": 0,
                        "item": ammo,
                        "count": share,
                        "owner_player": self.mission.spec.owner_player,
                        "block_id": operation.id,
                    },
                    depends_on=(build_id,),
                    preconditions=("approved_revision", "reserved_item"),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            required[ammo] += share

    def _base_bounds(
        self,
        context: dict[str, Any],
        surface: str,
        bounds: tuple[int, int, int, int],
    ) -> tuple[int, int, int, int]:
        """The tile box around the force's own buildings in the approved zone."""

        force = self.mission.spec.force
        own = [
            value
            for value in context.get("blockers", [])
            if str(value.get("force") or "") == force
            and str(value.get("type") or "") not in DEFENCE_TYPES
        ]
        tiles = site_blocked_tiles(
            {"blockers": own, "power_poles": context.get("power_poles", [])}
        )
        for chest in self.snapshot.supply_chests.get(force, []):
            if str(chest.get("surface", surface)) == surface:
                tiles.add(position_tile(Position.from_dict(chest.get("position"))))
        left, top, right, bottom = bounds
        tiles = {(x, y) for x, y in tiles if left <= x <= right and top <= y <= bottom}
        if not tiles:
            raise PlacementError(
                "I can't see any of your buildings in the approved zone, so I "
                "can't tell where the base ends"
            )
        return (
            min(x for x, _ in tiles),
            min(y for _, y in tiles),
            max(x for x, _ in tiles),
            max(y for _, y in tiles),
        )

    def _steam(
        self,
        draft: _Draft,
        operations: list[PlaceOperation],
        near: Tile,
    ) -> Tile:
        """Place a whole steam block on a shore and return its centre tile."""

        context = self.snapshot.site_context or {}
        capabilities = draft.capabilities
        supply = draft.supply
        network = draft.network
        blocked = draft.blocked
        bounds = draft.bounds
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
                draft,
                placement.entity,
                placement.position,
                operation.id,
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
        pole_spec = self._pole(draft)
        if not network:
            # No grid to join yet: the first pole beside the engines starts one.
            seed = cover_with_poles(layout, pole_spec.supply_area_distance)[0]
            draft.pole_actions[seed] = self._add(
                draft,
                pole_spec.name,
                Position(seed[0] + 0.5, seed[1] + 0.5),
                operation.id,
                role="power",
            )
            network.append(seed)
            blocked.add(seed)
        self._wire(
            draft,
            cover_with_poles(layout, pole_spec.supply_area_distance),
            operation.id,
            operation.entity,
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

    def _connect_power(
        self,
        draft: _Draft,
        operation: ConnectPowerOperation,
        earlier: tuple[Operation, ...] = (),
    ) -> None:
        targets = [
            value
            for value in draft.own_entities
            if value.get("no_power")
            and (not operation.entity or value.get("name") == operation.entity)
        ]
        if not targets:
            # A model often adds this step after placing something, to be
            # safe. Steps that build already wire their own electricity, so
            # there is nothing left to connect and nothing to refuse.
            for built in earlier:
                if isinstance(built, ConnectPowerOperation | FortifyOperation):
                    continue
                if (
                    not operation.entity
                    or not built.entity
                    or built.entity == operation.entity
                ):
                    draft.anchors[operation.id] = draft.anchors[built.id]
                    return
            raise PlacementError(
                f"no {operation.entity or 'machine'} without power was "
                "found in the approved zone"
            )
        if not draft.network or not draft.has_source:
            raise PlacementError(
                "there is no working power source on any pole network in "
                "the approved zone to connect to"
            )
        pole_spec = self._pole(draft)
        cover = cover_footprints_with_poles(
            [_footprint(value) for value in targets],
            draft.blocked,
            draft.bounds,
            pole_spec.supply_area_distance,
        )
        draft.blocked |= set(cover)
        self._wire(
            draft,
            list(cover),
            operation.id,
            "unpowered machine",
            extras={
                tile: {
                    "must_power": [
                        {
                            "name": str(targets[index].get("name", "")),
                            "position": Position.from_dict(
                                targets[index].get("position")
                            ).to_dict(),
                        }
                        for index in indexes
                    ]
                }
                for tile, indexes in cover.items()
            },
        )
        draft.anchors[operation.id] = position_tile(
            Position.from_dict(targets[0].get("position"))
        )

    def _place_block(
        self,
        draft: _Draft,
        operation: PlaceOperation | AddMachinesOperation,
    ) -> None:
        line: list[Footprint] = []
        extra: dict[str, Any] = {}
        if isinstance(operation, AddMachinesOperation):
            entity, line, arrangement = self._machines_to_extend(draft, operation)
            near = (line[-1].left + line[-1].width // 2, line[-1].top)
            machine = self.catalog.machines.get(entity)
            powered = machine is None or machine.energy_source == "electric"
            margin = 1
            extra = {"recipe": operation.recipe, "requires_power": powered}
        else:
            entity = operation.entity
            near = self._anchor(draft, operation.near)
            arrangement = operation.arrangement
            powered = self.catalog.entities[entity].type in POWERED_TYPES
            margin = 2 if operation.near == "depot" else 1
        spec = self.catalog.entities[entity]
        if powered:
            self._pole(draft)
        if powered and not draft.network:
            raise PlacementError(
                f"{entity} needs electricity and there is no "
                "power pole in the approved zone to connect to"
            )
        layout = extend_site(
            line,
            operation.count,
            spec.width,
            spec.height,
            draft.blocked,
            draft.bounds,
            arrangement,
            pole_lanes=powered,
        ) or find_site(
            near,
            operation.count,
            spec.width,
            spec.height,
            draft.blocked,
            draft.bounds,
            arrangement,
            pole_lanes=powered,
            margin=margin,
        )
        draft.blocked |= layout.occupied() | set(layout.lane_tiles)
        left, top, right, bottom = layout.bounds
        draft.blocked |= {
            (x, y)
            for x in range(left - 1, right + 2)
            for y in range(top - 1, bottom + 2)
        }
        draft.anchors[operation.id] = ((left + right) // 2, (top + bottom) // 2)
        pole_ids: list[str] = []
        if powered:
            pole_ids = self._wire(
                draft,
                cover_with_poles(layout, self._pole(draft).supply_area_distance),
                operation.id,
                entity,
            )
        # Build from the far side back toward the depot, one after the
        # other, so the worker always has open ground behind it and never
        # walls itself into the middle of a dense block.
        depot = draft.anchors["depot"]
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
                    draft,
                    entity,
                    Position(center_x, center_y),
                    operation.id,
                    depends_on=previous,
                    extra=extra,
                ),
            )
            if spec.type == "roboport":
                draft.roboports.append(
                    (
                        previous[0],
                        Position(center_x, center_y),
                        (math.floor(center_x), math.floor(center_y)),
                    )
                )

    def _endpoints(self, draft: _Draft) -> list[InputEndpoint]:
        """The force's registered item chests, with their exit runs kept free.

        Nothing may be built on the run of tiles a later line needs to take
        items out of a registered chest.
        """

        force = self.mission.spec.force
        endpoints = [
            endpoint
            for value in self.snapshot.input_endpoints
            for endpoint in (
                value
                if isinstance(value, InputEndpoint)
                else InputEndpoint.from_dict(value),
            )
            if endpoint.force == force
        ]
        for endpoint in endpoints:
            draft.blocked |= reserved_endpoint_egress_tiles(endpoint)
        return endpoints

    def _stocked(
        self,
        draft: _Draft,
        prototype_type: str,
        label: str,
        accept: Any = None,
    ) -> EntitySpec:
        """The placeable one-tile prototype of a type the depot holds most of."""

        options = [
            spec
            for spec in self.catalog.entities.values()
            if spec.type == prototype_type
            and spec.name in draft.capabilities.entities
            and (spec.width, spec.height) == (1, 1)
            and (accept is None or accept(spec))
        ]
        stocked = [
            spec for spec in options if draft.supply.get(spec.item or spec.name, 0) > 0
        ]
        if not stocked:
            names = ", ".join(sorted(spec.name for spec in options)) or "none known"
            raise PlacementError(
                f"the supply depot holds no {label} (any of: {names})"
            )
        return min(
            stocked,
            key=lambda spec: (-draft.supply[spec.item or spec.name], spec.name),
        )

    def _transfer(self, draft: _Draft, operation: TransferOperation) -> None:
        """Belt an item from its registered input chest into a new chest.

        An inserter takes the item out of the input chest onto a belt. The
        belt runs to the new chest, where a second inserter unloads it. Both
        inserters are wired to live power.
        """

        chest = self.catalog.entities[operation.entity]
        if chest.type not in {"container", "logistic-container"} or (
            chest.width,
            chest.height,
        ) != (1, 1):
            raise PlacementError(f"{chest.name} is not a one-tile chest")
        sources = [
            endpoint
            for endpoint in self._endpoints(draft)
            if endpoint.item == operation.item
        ]
        if not sources:
            raise PlacementError(
                f"no chest is registered as an input for {operation.item}, so "
                "there is nothing to take it from"
            )
        belt = self._stocked(draft, "transport-belt", "transport belts")
        inserter = self._stocked(
            draft,
            "inserter",
            "electric inserters",
            lambda spec: spec.energy_source in {"", "electric"}
            and spec.inserter_reach < 1.6,
        )
        pole_spec = self._pole(draft)
        if not draft.network or not draft.has_source:
            raise PlacementError(
                "the inserters need electricity and there is no working power "
                "source on any pole network in the approved zone"
            )
        site = find_site(
            self._anchor(draft, operation.near),
            1,
            1,
            1,
            draft.blocked,
            draft.bounds,
            margin=2 if operation.near == "depot" else 1,
        )
        target = (site.footprints[0].left, site.footprints[0].top)
        vectors = ((1, 0), (0, 1), (-1, 0), (0, -1))
        left, top, right, bottom = draft.bounds

        def free(tile: Tile) -> bool:
            return (
                tile not in draft.blocked
                and left <= tile[0] <= right
                and top <= tile[1] <= bottom
            )

        route: tuple[Tile, list[Tile], Tile] | None = None
        for source in sorted(
            sources,
            key=lambda value: (
                tile_distance(position_tile(value.position), target),
                value.id,
            ),
        ):
            origin = position_tile(source.position)
            own_run = reserved_endpoint_egress_tiles(source)
            exits = [
                vector
                for vector in vectors
                if source.egress_inserter_position is None
                or position_tile(source.egress_inserter_position)
                == (origin[0] + vector[0], origin[1] + vector[1])
            ]
            for out in sorted(
                exits,
                key=lambda vector: tile_distance(
                    (origin[0] + 2 * vector[0], origin[1] + 2 * vector[1]), target
                ),
            ):
                take = (origin[0] + out[0], origin[1] + out[1])
                start = (origin[0] + 2 * out[0], origin[1] + 2 * out[1])
                blocked = draft.blocked - own_run
                if take in blocked or start in blocked:
                    continue
                for back in sorted(
                    vectors,
                    key=lambda vector: tile_distance(
                        (target[0] + 2 * vector[0], target[1] + 2 * vector[1]), start
                    ),
                ):
                    give = (target[0] + back[0], target[1] + back[1])
                    end = (target[0] + 2 * back[0], target[1] + 2 * back[1])
                    if not free(give) or (end in blocked and end != start):
                        continue
                    if give in {take, start} or end == take:
                        continue
                    path = [
                        position_tile(position)
                        for position in bounded_path(
                            Position(*start),
                            Position(*end),
                            blocked | {take, give, target},
                            min(
                                MAX_TRANSFER_BELTS,
                                maximum_route_tiles(Position(*start), Position(*end)),
                            ),
                            prefer_goal=True,
                        )
                    ]
                    if path and all(
                        left <= x <= right and top <= y <= bottom for x, y in path
                    ):
                        route = (take, path, give)
                        break
                if route is not None:
                    break
            if route is not None:
                break
        if route is None:
            raise PlacementError(
                f"no clear belt route runs from the {operation.item} input chest "
                f"to a new chest near the {operation.near}"
            )
        take, path, give = route
        origin = (
            take[0] - (path[0][0] - take[0]),
            take[1] - (path[0][1] - take[1]),
        )

        def centre(tile: Tile) -> Position:
            return Position(tile[0] + 0.5, tile[1] + 0.5)

        # An inserter's direction points at the tile it picks up from.
        previous = self._add(
            draft,
            inserter.name,
            centre(take),
            operation.id,
            role="source-inserter",
            direction=direction_between(take, origin),
            extra={"requires_power": True},
        )
        heading = direction_between(take, path[0])
        for index, tile in enumerate(path):
            if index + 1 < len(path):
                heading = direction_between(tile, path[index + 1])
            previous = self._add(
                draft,
                belt.name,
                centre(tile),
                operation.id,
                role="belt",
                direction=heading,
                depends_on=(previous,),
            )
        chest_id = self._add(
            draft, chest.name, centre(target), operation.id, depends_on=(previous,)
        )
        self._add(
            draft,
            inserter.name,
            centre(give),
            operation.id,
            role="buffer-inserter",
            direction=direction_between(give, path[-1]),
            depends_on=(chest_id,),
            extra={"requires_power": True},
        )
        draft.blocked |= {take, give, target, *path}
        cover = cover_footprints_with_poles(
            [Footprint(take[0], take[1], 1, 1), Footprint(give[0], give[1], 1, 1)],
            draft.blocked,
            draft.bounds,
            pole_spec.supply_area_distance,
        )
        draft.blocked |= set(cover)
        self._wire(draft, list(cover), operation.id, "transfer inserters")
        draft.anchors[operation.id] = target

    def _anchor(self, draft: _Draft, near: str) -> Tile:
        """The tile a step is placed beside."""

        if near in draft.anchors:
            return draft.anchors[near]
        if not near.startswith(OUTPUT_ANCHOR):
            raise PlacementError(f"there is nothing called {near} to build beside")
        item = near[len(OUTPUT_ANCHOR) :]
        endpoints = self._endpoints(draft)
        outputs = [endpoint for endpoint in endpoints if endpoint.item == item]
        if not outputs:
            raise PlacementError(
                f"no chest is registered as holding {item}, so there is no "
                "output to build beside"
            )
        mission_id = self.mission.spec.id
        chosen = min(
            outputs,
            key=lambda endpoint: (
                mission_id not in endpoint.id,
                endpoint.position.y,
                endpoint.position.x,
                endpoint.id,
            ),
        )
        draft.anchors[near] = position_tile(chosen.position)
        return draft.anchors[near]

    def _shares_roboport(
        self,
        draft: _Draft,
        operation: PlaceOperation | AddMachinesOperation,
    ) -> bool:
        """True when a roboport this plan already builds covers the step's chest."""

        if (
            not isinstance(operation, PlaceOperation)
            or not operation.near.startswith(OUTPUT_ANCHOR)
            or operation.entity not in self.catalog.entities
            or self.catalog.entities[operation.entity].type != "roboport"
        ):
            return False
        anchor = self._anchor(draft, operation.near)
        for _, _, tile in draft.roboports:
            if tile_distance(tile, anchor) <= ROBOPORT_COVER:
                draft.anchors[operation.id] = tile
                return True
        return False

    def _load_robots(self, draft: _Draft, notes: list[str]) -> None:
        """Share the depot's robots between the roboports this plan builds."""

        if not draft.roboports:
            return
        loaded: list[str] = []
        for spec in sorted(self.catalog.entities.values(), key=lambda v: v.name):
            limit = ROBOTS_PER_ROBOPORT.get(spec.type, 0)
            item = spec.item or spec.name
            share = min(limit, draft.supply.get(item, 0) // len(draft.roboports))
            if share < 1:
                continue
            for build_id, position, _ in draft.roboports:
                build = next(
                    action for action in draft.actions if action.id == build_id
                )
                entity = str(build.payload["entity"])
                action_id = f"load-{len(draft.actions):04d}-{item}"
                draft.actions.append(
                    PlanAction(
                        action_id,
                        "load_ammo",
                        f"Load {share} {item} into {entity}.",
                        {
                            "entity": entity,
                            "position": position.to_dict(),
                            "unit_number": 0,
                            "item": item,
                            "count": share,
                            "owner_player": self.mission.spec.owner_player,
                            "block_id": str(build.payload.get("block_id", "")),
                        },
                        depends_on=(build_id,),
                        preconditions=("approved_revision", "reserved_item"),
                        idempotency_key=(
                            f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                        ),
                    )
                )
                draft.required[item] += share
            loaded.append(f"{share} {item}")
        if loaded:
            notes.append(f"Each roboport is loaded with {' and '.join(loaded)}.")
        else:
            notes.append(
                "The depot holds no robots, so the roboport is built empty."
            )

    def _machines_to_extend(
        self,
        draft: _Draft,
        operation: AddMachinesOperation,
    ) -> tuple[str, list[Footprint], str]:
        """The machine to place, the line it joins and that line's direction."""

        existing = sorted(
            (
                value
                for value in draft.own_entities
                if str(value.get("recipe") or "") == operation.recipe
                and str(value.get("type", "")) in CRAFTING_MACHINE_TYPES
            ),
            key=lambda value: (
                Position.from_dict(value.get("position")).x,
                Position.from_dict(value.get("position")).y,
            ),
        )
        if not existing:
            raise PlacementError(
                f"no machine in the approved zone runs the recipe {operation.recipe}, "
                "so there is nothing to add to; ask for a production line instead"
            )
        names = Counter(str(value.get("name", "")) for value in existing)
        entity = operation.entity or min(names, key=lambda name: (-names[name], name))
        if entity not in self.catalog.entities:
            raise PlacementError(f"{entity} is not a known entity")
        if entity not in draft.capabilities.entities:
            raise PlacementError(f"{entity} is not currently placeable")
        machine = self.catalog.machines.get(entity)
        recipe = self.catalog.recipes.get(operation.recipe)
        if (
            machine is not None
            and recipe is not None
            and not set(recipe.all_categories) & set(machine.categories)
        ):
            raise PlacementError(f"{entity} cannot craft {operation.recipe}")
        line = [_footprint(value) for value in existing]
        stacked = len({footprint.left for footprint in line}) == 1 and len(line) > 1
        return entity, line, "column" if stacked else "row"

    def _wire(
        self,
        draft: _Draft,
        pending: list[Tile],
        block_id: str,
        label: str,
        *,
        extras: dict[Tile, dict[str, Any]] | None = None,
    ) -> list[str]:
        """Build poles on ``pending`` and chain them back to live power."""

        pole_spec = self._pole(draft)
        wire = max(2.0, pole_spec.max_wire_distance - 0.5)
        network = draft.network
        pole_ids: list[str] = []
        pending = list(pending)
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
            route_blocked = set(draft.blocked)
            route_blocked.discard(source)
            route_blocked.discard(target)
            path = pole_run(source, target, route_blocked, wire, draft.bounds)
            if not path:
                raise PlacementError(
                    f"no clear run for electric poles reaches the {label} "
                    "site from the existing power network"
                )
            previous = source
            for tile in path[1:]:
                if tile in network:
                    previous = tile
                    continue
                # Each pole depends on the pole its wire really comes from.
                # Chaining poles in creation order instead can contradict the
                # wiring and leave the work packages with a dependency cycle.
                parent_id = draft.pole_actions.get(previous, "")
                action_id = self._add(
                    draft,
                    pole_spec.name,
                    Position(tile[0] + 0.5, tile[1] + 0.5),
                    block_id,
                    role="power",
                    depends_on=(parent_id,) if parent_id else (),
                    extra={
                        "power_parent_position": Position(
                            previous[0] + 0.5, previous[1] + 0.5
                        ).to_dict(),
                        **((extras or {}).get(tile) or {}),
                    },
                )
                draft.pole_actions[tile] = action_id
                pole_ids.append(action_id)
                network.append(tile)
                draft.blocked.add(tile)
                previous = tile
        return pole_ids

    def _add(
        self,
        draft: _Draft,
        entity: str,
        position: Position,
        block_id: str,
        *,
        role: str = "placement",
        depends_on: tuple[str, ...] = (),
        extra: dict[str, Any] | None = None,
        direction: int = Direction.NORTH,
    ) -> str:
        action_id = f"build-{len(draft.actions):04d}-{entity}"
        spec = self.catalog.entities.get(entity)
        item = spec.item if spec is not None and spec.item else entity
        common = {
            "position": position.to_dict(),
            "direction": int(direction),
            "role": role,
            "block_id": block_id,
        }
        draft.actions.append(
            PlanAction(
                action_id,
                "build",
                f"Build {entity} for {block_id}.",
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
        draft.previews.append({"name": entity, **common})
        draft.required[item] += 1
        return action_id

    def _pole(self, draft: _Draft) -> EntitySpec:
        """The one-tile pole in the depot with the widest supply area."""

        if draft.pole_spec is not None:
            return draft.pole_spec
        poles = [
            spec
            for spec in self.catalog.entities.values()
            if spec.type == "electric-pole"
            and spec.width == 1
            and spec.height == 1
            and spec.supply_area_distance > 0
            and spec.name in draft.capabilities.entities
        ]
        if not poles:
            raise PlacementError("no electric pole is researched yet")
        stocked = [
            spec for spec in poles if draft.supply.get(spec.item or spec.name, 0) > 0
        ]
        if not stocked:
            names = ", ".join(sorted(spec.name for spec in poles))
            raise PlacementError(
                f"the supply depot holds no electric poles (any of: {names})"
            )
        draft.pole_spec = max(
            stocked,
            key=lambda spec: (spec.supply_area_distance, spec.max_wire_distance),
        )
        return draft.pole_spec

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


def _footprint(entity: dict[str, Any]) -> Footprint:
    """The tiles an existing entity covers, from its reported bounding box."""

    position = Position.from_dict(entity.get("position"))
    box = entity.get("bounding_box") or {}
    left_top = box.get("left_top") or box.get("left-top") or {}
    right_bottom = box.get("right_bottom") or box.get("right-bottom") or {}
    left = math.floor(float(left_top.get("x", position.x)))
    top = math.floor(float(left_top.get("y", position.y)))
    right = math.ceil(float(right_bottom.get("x", position.x + 0.5)))
    bottom = math.ceil(float(right_bottom.get("y", position.y + 0.5)))
    return Footprint(left, top, max(1, right - left), max(1, bottom - top))


def pole_run(
    source: Tile,
    target: Tile,
    blocked: set[Tile],
    wire: float,
    bounds: tuple[int, int, int, int],
) -> list[Tile]:
    """Pole tiles from ``source`` to ``target``, each within ``wire`` of the last.

    A long clear run is stepped along the straight line, which is quick and is
    what a player would build. Anything in the way falls back to the search.
    """

    left, top, right, bottom = bounds
    path = [source]
    while tile_distance(path[-1], target) > wire:
        here = path[-1]
        remaining = tile_distance(here, target)
        step = None
        for reach in (wire, wire - 1, wire - 2):
            if reach < 1:
                break
            ideal = (
                here[0] + (target[0] - here[0]) * reach / remaining,
                here[1] + (target[1] - here[1]) * reach / remaining,
            )
            candidates = sorted(
                (
                    (x, y)
                    for x in range(math.floor(ideal[0]) - 2, math.floor(ideal[0]) + 3)
                    for y in range(math.floor(ideal[1]) - 2, math.floor(ideal[1]) + 3)
                    if (x, y) not in blocked
                    and left <= x <= right
                    and top <= y <= bottom
                    and tile_distance((x, y), here) <= wire
                    and tile_distance((x, y), target) < remaining - 1
                ),
                key=lambda tile: (tile_distance(tile, target), tile[1], tile[0]),
            )
            if candidates:
                step = candidates[0]
                break
        if step is None:
            searched = bounded_wire_path(
                Position(source[0] + 0.5, source[1] + 0.5),
                Position(target[0] + 0.5, target[1] + 0.5),
                blocked,
                wire,
                bounds,
            )
            return [position_tile(position) for position in searched]
        path.append(step)
    path.append(target)
    return path
