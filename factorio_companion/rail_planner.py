from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, Iterable

from factorio_companion.contracts.models.enums import (
    RiskLevel,
)
from factorio_companion.contracts.models.world import (
    GoalSpec,
    RiskAssessment,
)
from factorio_companion.contracts.models.technology import (
    CapabilitySnapshot,
)
from factorio_companion.contracts.models.mission import (
    MissionStage,
    MissionState,
)
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.contracts.models.planning import (
    PlanAction,
    PlanRevision,
    VerificationSpec,
)
from .models import Direction, Position, WorldSnapshot
from .geometry.routing import (
    BeltRouteStep,
    bounded_path_to_any as _bounded_path_to_any,
    bounded_path_with_underground as _bounded_path_with_underground,
    bounded_path_with_underground_to_any as _bounded_path_with_underground_to_any,
    bounded_wire_path as _bounded_wire_path,
    underground_tunnel_occupancy as _underground_tunnel_occupancy,
)
from .planning.catalog import PrototypeCatalog
from .planning.packages import make_work_packages as _make_work_packages


class RailPlanningError(ValueError):
    pass


@dataclass(frozen=True)
class RailServiceGeometry:
    service_id: str
    item: str
    target_rate: float
    minimum_rate: float
    line_x: int
    loading_stop_y: int
    unloading_stop_y: int
    loading_station: str
    unloading_station: str

    @property
    def loading_cargo_y(self) -> float:
        return self.loading_stop_y + 10

    @property
    def unloading_cargo_y(self) -> float:
        return self.unloading_stop_y - 10


class RailOutpostCapabilityPlanner:
    """Compile two dedicated, bidirectional ore shuttle services.

    The model selects the resources, rates, and dedicated-rail strategy. This
    compiler owns every coordinate, entity, schedule, material, and acceptance
    contract.
    """

    id = "rail-outpost-v1"
    supported_items = ("copper-ore", "iron-ore")
    mining_capacity_headroom = 16 / 15
    output_endpoints_per_service = 32
    maximum_endpoint_rate = 120.0
    loading_departure_window_minutes = 2.0
    maximum_loading_departure_items = 6400
    minimum_parallel_line_spacing = 38
    required_entities = (
        "cargo-wagon",
        "electric-mining-drill",
        "fast-inserter",
        "locomotive",
        "straight-rail",
        "train-stop",
        "transport-belt",
        "underground-belt",
    )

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
        self._mining_productivity_bonus = 0.0
        self._selected_patches: dict[str, dict[str, Any]] = {}
        self._routing_order = "inside-out"

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        self._mining_productivity_bonus = max(
            0.0,
            float(
                capabilities.modifiers.get(
                    "mining_drill_productivity_bonus",
                    0.0,
                )
            ),
        )
        reasons: list[str] = []
        domain = str(sketch.strategy_preferences.get("domain", ""))
        if domain not in {self.id, "rail-deliveries", "rail-outpost"}:
            reasons.append(f"domain {domain or 'unspecified'} is not rail-deliveries")
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current rail outpost compiler supports Nauvis only")
        available = set(capabilities.entities)
        for entity in self.required_entities:
            if entity not in available:
                reasons.append(f"{entity} is not currently placeable")
        if not self._chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not self._pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        if "coal" not in self.catalog.items:
            reasons.append("coal is unavailable as deterministic train fuel")
        context = self.snapshot.site_context or {}
        samples = context.get("resource_samples_by_name", {})
        for item, rate in self._service_rates(sketch).items():
            required = math.ceil(
                rate * self.mining_capacity_headroom / self._rate_per_drill(item)
            )
            if len(samples.get(item, [])) < required:
                reasons.append(
                    f"bounded survey has only {len(samples.get(item, []))} "
                    f"{item} samples for {required} drills"
                )
        if not context.get("power_poles"):
            reasons.append("rail outpost has no existing same-force power anchor")
        if not self._resource_patch_candidates():
            reasons.append("bounded survey contains no iron and copper patches")
        return not reasons, tuple(reasons)

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._plan(sketch, capabilities)
        drill_count = plan.required_items.get(
            self._placement_item("electric-mining-drill"),
            0,
        )
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=drill_count * 90.0 + 2500.0,
            area_tiles=_preview_area(plan.entity_previews),
            throughput_headroom=1.0,
            risk=plan.risk,
            reasons=(
                "dedicated lines avoid unapproved changes to existing signals",
                "one cargo item per service prevents mixed trains",
            ),
            score=850.0 - len(plan.actions) / 1000.0,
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
        contracts = plan.verification.contracts if plan.verification else {}
        expected = {str(value.get("id", "")) for value in contracts.get("services", [])}
        observed = {
            str(value.get("id", ""))
            for value in observation.get("rail_services", [])
            if int(value.get("delivery_count", 0)) >= 2
        }
        return {
            "ok": expected.issubset(observed),
            "missing_services": sorted(expected - observed),
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        failures: list[RailPlanningError] = []
        for routing_order in (
            "inside-out",
            "first-service-outside",
            "outside-in",
        ):
            self._routing_order = routing_order
            try:
                return self._plan_variant(sketch, capabilities)
            except RailPlanningError as exc:
                failures.append(exc)
        self._routing_order = "inside-out"
        raise failures[-1]

    def _plan_variant(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        self._mining_productivity_bonus = max(
            0.0,
            float(
                capabilities.modifiers.get(
                    "mining_drill_productivity_bonus",
                    0.0,
                )
            ),
        )
        rates = self._service_rates(sketch)
        if set(rates) != set(self.supported_items):
            raise RailPlanningError(
                "the first rail outpost capability requires separate iron-ore "
                "and copper-ore services"
            )
        chest_name = self._chest_name(capabilities)
        pole_name = self._pole_name(capabilities)
        if not chest_name or not pole_name:
            raise RailPlanningError(
                "rail outpost requires a placeable chest and electric pole"
            )
        context = self.snapshot.site_context or {}
        owner = next(
            (
                value
                for value in self.snapshot.players
                if value.index == self.mission.spec.owner_player
            ),
            self.snapshot.players[0] if self.snapshot.players else None,
        )
        center = self._planning_center(owner)
        patches = self._select_resource_patches(rates, center)
        self._selected_patches = patches
        zone = self._surveyed_zone(
            self._mission_zone(sketch.surfaces[0]),
            context,
        )
        blocked_world = _site_blocked_tiles(context)
        blocked_world.update(_foreign_belt_egress_tiles(context))
        water = _water_tiles(context)
        services = self._service_geometries(
            rates,
            patches,
            center,
            zone,
            blocked_world | water,
        )
        routing_services = self._services_for_routing(services, patches)
        first_service_by_item: dict[str, str] = {}
        for service in routing_services:
            first_service_by_item.setdefault(service.item, service.service_id)
        service_routing_reservations = {
            service.service_id: self._service_routing_reservation(service)
            for service in services
        }
        all_service_routing_reservations = set().union(
            *service_routing_reservations.values()
        )

        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        planned_tiles: set[tuple[int, int]] = set()
        planned_belts: set[tuple[int, int]] = set()
        non_ingress_belts: set[tuple[int, int]] = set()
        underground_tunnels = _existing_underground_interference(
            context,
            max_span=5,
        )
        underground_endpoints = set(underground_tunnels)
        service_contracts: list[dict[str, Any]] = []
        drill_contracts: list[dict[str, float]] = []
        endpoint_contracts: list[dict[str, Any]] = []
        power_targets: list[tuple[str, Position]] = []
        power_target_tiles: set[tuple[int, int]] = set()
        pole_spec = self.catalog.entities.get(pole_name)
        pole_supply_radius = max(
            2.5,
            pole_spec.supply_area_distance if pole_spec is not None else 3.5,
        )
        existing_power = [
            Position.from_dict(value.get("position"))
            for value in context.get("power_poles", [])
        ]

        def add_build(
            entity: str,
            position: Position,
            direction: int,
            role: str,
            block_id: str,
            *,
            depends_on: Iterable[str] = (),
            extra: dict[str, Any] | None = None,
        ) -> str:
            action_id = f"rail-build-{len(actions):05d}-{entity}"
            item = self._placement_item(entity)
            payload: dict[str, Any] = {
                "entity": entity,
                "item": item,
                "position": position.to_dict(),
                "direction": direction,
                "owner_player": self.mission.spec.owner_player,
                "block_id": block_id,
            }
            payload.update(extra or {})
            actions.append(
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
                    depends_on=tuple(depends_on),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": direction,
                    "role": role,
                    "block_id": block_id,
                }
            )
            required[item] += 1
            if entity == "underground-belt":
                non_ingress_belts.add(_tile(position))
            return action_id

        def add_configuration(
            action_id: str,
            action_type: str,
            description: str,
            position: Position,
            block_id: str,
            payload: dict[str, Any],
            depends_on: Iterable[str],
        ) -> str:
            actions.append(
                PlanAction(
                    action_id,
                    action_type,
                    description,
                    {
                        **payload,
                        "position": position.to_dict(),
                        "owner_player": self.mission.spec.owner_player,
                        "block_id": block_id,
                    },
                    depends_on=tuple(depends_on),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            return action_id

        def reserve_power_target(
            block_id: str,
            center: Position,
            radius: float,
            *,
            excluded: set[tuple[int, int]] | None = None,
        ) -> Position:
            maximum = math.floor(radius)
            unavailable = (
                blocked_world
                | water
                | planned_tiles
                | planned_belts
                | power_target_tiles
                | (
                    all_service_routing_reservations
                    - service_routing_reservations.get(block_id, set())
                )
                | (excluded or set())
            )
            candidates = [
                center.offset(dx, dy)
                for dx in range(-maximum, maximum + 1)
                for dy in range(-maximum, maximum + 1)
                if abs(dx) <= radius
                and abs(dy) <= radius
                and _tile(center.offset(dx, dy)) not in unavailable
            ]
            if not candidates:
                raise RailPlanningError(
                    "no collision-free power pole position covers "
                    f"{center.x:g},{center.y:g}"
                )
            network_points = (
                *existing_power,
                *(value[1] for value in power_targets),
            )
            target = min(
                candidates,
                key=lambda position: (
                    min(
                        (
                            _distance_squared(position, point)
                            for point in network_points
                        ),
                        default=0,
                    ),
                    _distance_squared(position, center),
                    position.y,
                    position.x,
                ),
            )
            power_targets.append((block_id, target))
            power_target_tiles.add(_tile(target))
            planned_tiles.add(_tile(target))
            return target

        rail_action_by_service_tile: dict[str, dict[tuple[int, int], str]] = {}
        for service in routing_services:
            block_id = service.service_id
            other_service_reservations = (
                all_service_routing_reservations
                - service_routing_reservations[service.service_id]
            )
            rail_actions: dict[tuple[int, int], str] = {}
            first_y = service.loading_stop_y - 6
            last_y = service.unloading_stop_y + 6
            previous = ""
            for y in range(first_y, last_y + 1, 2):
                position = Position(service.line_x, y)
                action_id = add_build(
                    "straight-rail",
                    position,
                    Direction.NORTH,
                    f"{service.item}:dedicated-line",
                    block_id,
                    depends_on=(previous,) if previous else (),
                )
                rail_actions[(service.line_x, y)] = action_id
                previous = action_id
                planned_tiles.update(
                    (x, row)
                    for x in range(service.line_x - 1, service.line_x + 2)
                    for row in range(y - 1, y + 2)
                )
            rail_action_by_service_tile[service.service_id] = rail_actions

            loading_stop_position = Position(
                service.line_x + 2,
                service.loading_stop_y,
            )
            unloading_stop_position = Position(
                service.line_x - 2,
                service.unloading_stop_y,
            )
            loading_stop = add_build(
                "train-stop",
                loading_stop_position,
                Direction.NORTH,
                f"{service.item}:loading-stop",
                block_id,
                depends_on=tuple(rail_actions.values()),
            )
            unloading_stop = add_build(
                "train-stop",
                unloading_stop_position,
                Direction.SOUTH,
                f"{service.item}:unloading-stop",
                block_id,
                depends_on=tuple(rail_actions.values()),
            )
            _reserve_box(planned_tiles, loading_stop_position, 2)
            _reserve_box(planned_tiles, unloading_stop_position, 2)
            loading_name = add_configuration(
                f"{block_id}-name-loading",
                "set_station_name",
                f"Name the dedicated {service.item} loading stop.",
                loading_stop_position,
                block_id,
                {
                    "entity": "train-stop",
                    "station_name": service.loading_station,
                    "service_id": service.service_id,
                },
                (loading_stop,),
            )
            unloading_name = add_configuration(
                f"{block_id}-name-unloading",
                "set_station_name",
                f"Name the dedicated {service.item} unloading stop.",
                unloading_stop_position,
                block_id,
                {
                    "entity": "train-stop",
                    "station_name": service.unloading_station,
                    "service_id": service.service_id,
                },
                (unloading_stop,),
            )

            loading_cargo = service.loading_cargo_y
            loading_cargo_centers = tuple(
                loading_cargo + index * 7 for index in range(4)
            )
            unloading_cargo_centers = tuple(
                service.unloading_cargo_y - index * 7 for index in range(4)
            )
            loading_transfer_offsets = (
                -2.5,
                -1.5,
                0.5,
                1.5,
                2.5,
            )
            loading_pole_offset = -0.5
            station_power_consumers = {
                _tile(Position(service.line_x + side * offset_x, cargo_y + offset_y))
                for cargo_y in loading_cargo_centers
                for side in (-1, 1)
                for offset_x in (1.5, 3.5)
                for offset_y in loading_transfer_offsets
            } | {
                _tile(Position(service.line_x + side * 1.5, cargo_y + offset_y))
                for cargo_y in unloading_cargo_centers
                for side in (-1, 1)
                for offset_y in (-1.5, -0.5, 0.5, 1.5)
            }
            station_reserved_tiles = (
                station_power_consumers
                | {
                    _tile(Position(service.line_x + side * 2.5, cargo_y + offset_y))
                    for cargo_y in loading_cargo_centers
                    for side in (-1, 1)
                    for offset_y in loading_transfer_offsets
                }
                | {
                    _tile(Position(service.line_x + side * 2.5, cargo_y + offset_y))
                    for cargo_y in unloading_cargo_centers
                    for side in (-1, 1)
                    for offset_y in (-1.5, -0.5, 0.5, 1.5)
                }
            )
            for cargo_y in loading_cargo_centers:
                for side in (-1, 1):
                    pole_position = Position(
                        service.line_x + side * 2.5,
                        cargo_y + loading_pole_offset,
                    )
                    pole_tile = _tile(pole_position)
                    if pole_tile in (
                        blocked_world
                        | water
                        | planned_tiles
                        | planned_belts
                        | power_target_tiles
                        | other_service_reservations
                    ):
                        raise RailPlanningError(
                            "reserved loading-station power slot is blocked at "
                            f"{pole_position.x:g},{pole_position.y:g}"
                        )
                    power_targets.append((block_id, pole_position))
                    power_target_tiles.add(pole_tile)
                    planned_tiles.add(pole_tile)
            train_positions = (
                (
                    "locomotive",
                    Position(service.line_x, loading_cargo - 7),
                    Direction.NORTH,
                ),
                *(
                    (
                        "cargo-wagon",
                        Position(service.line_x, cargo_y),
                        Direction.NORTH,
                    )
                    for cargo_y in loading_cargo_centers
                ),
                (
                    "locomotive",
                    Position(
                        service.line_x,
                        loading_cargo_centers[-1] + 7,
                    ),
                    Direction.SOUTH,
                ),
            )
            train_actions: list[str] = []
            for entity, position, direction in train_positions:
                train_actions.append(
                    add_build(
                        entity,
                        position,
                        direction,
                        f"{service.item}:shuttle-train",
                        block_id,
                        depends_on=tuple(rail_actions.values()),
                        extra={
                            "rail_service_id": service.service_id,
                            "rail_carriage_role": entity,
                        },
                    )
                )
            fuel_action = add_configuration(
                f"{block_id}-fuel",
                "fuel_train",
                f"Fuel the dedicated {service.item} shuttle.",
                train_positions[0][1],
                block_id,
                {
                    "item": "coal",
                    "count": 100,
                    "expected_locomotives": 2,
                    "service_id": service.service_id,
                },
                tuple(train_actions),
            )
            required["coal"] += 100

            loader_targets: list[Position] = []
            feeder_actions_by_side: dict[
                int,
                dict[tuple[int, int], str],
            ] = {}
            patch_center = Position.from_dict(patches[service.item].get("center"))
            source_side = 1 if patch_center.x >= service.line_x else -1
            opposite_side = -source_side
            approach_direction = (
                Direction.WEST if source_side > 0 else Direction.EAST
            )
            branch_index = 0

            def add_loading_approach(
                entry_position: Position,
                dependency: str,
            ) -> None:
                nonlocal branch_index
                crossing_bias = (
                    2
                    if abs(entry_position.x - service.line_x) < 4
                    else 0
                )
                approach_length = 8 + branch_index * 2 + crossing_bias
                approach_previous = dependency
                approach_position = entry_position
                for distance in range(1, approach_length + 1):
                    approach_position = Position(
                        entry_position.x + source_side * distance,
                        entry_position.y,
                    )
                    approach_previous = add_build(
                        "transport-belt",
                        approach_position,
                        approach_direction,
                        f"{service.item}:loading-approach",
                        block_id,
                        depends_on=(approach_previous,),
                        extra={"material_item": service.item},
                    )
                    planned_belts.add(_tile(approach_position))
                loader_targets.append(approach_position)
                branch_index += 1

            for cargo_y in loading_cargo_centers:
                source_feeder_x = service.line_x + source_side * 4.5
                source_actions = feeder_actions_by_side.setdefault(
                    source_side,
                    {},
                )
                previous_belt = ""
                source_entry = Position(source_feeder_x, cargo_y - 2.5)
                for offset in range(6):
                    position = Position(
                        source_feeder_x,
                        source_entry.y + offset,
                    )
                    action_id = add_build(
                        "transport-belt",
                        position,
                        Direction.SOUTH,
                        f"{service.item}:loading-feeder",
                        block_id,
                        depends_on=(
                            (previous_belt,) if previous_belt else ()
                        ),
                        extra={"material_item": service.item},
                    )
                    source_actions[_tile(position)] = action_id
                    previous_belt = action_id
                    planned_belts.add(_tile(position))
                add_loading_approach(
                    source_entry,
                    source_actions[_tile(source_entry)],
                )

                opposite_feeder_x = (
                    service.line_x + opposite_side * 4.5
                )
                opposite_actions = feeder_actions_by_side.setdefault(
                    opposite_side,
                    {},
                )
                cross_y = cargo_y + 3.5
                previous_belt = ""
                for offset in range(7):
                    position = Position(
                        opposite_feeder_x,
                        cross_y - offset,
                    )
                    action_id = add_build(
                        "transport-belt",
                        position,
                        Direction.NORTH,
                        f"{service.item}:loading-feeder",
                        block_id,
                        depends_on=(
                            (previous_belt,) if previous_belt else ()
                        ),
                        extra={"material_item": service.item},
                    )
                    opposite_actions[_tile(position)] = action_id
                    previous_belt = action_id
                    planned_belts.add(_tile(position))

                connector_position = Position(
                    service.line_x + opposite_side * 3.5,
                    cross_y,
                )
                connector_action = add_build(
                    "transport-belt",
                    connector_position,
                    approach_direction,
                    f"{service.item}:loading-crossing",
                    block_id,
                    depends_on=(
                        opposite_actions[_tile(
                            Position(opposite_feeder_x, cross_y)
                        )],
                    ),
                    extra={"material_item": service.item},
                )
                output_position = Position(
                    service.line_x + opposite_side * 2.5,
                    cross_y,
                )
                output_action = add_build(
                    "underground-belt",
                    output_position,
                    approach_direction,
                    f"{service.item}:loading-crossing-output",
                    block_id,
                    depends_on=(connector_action,),
                    extra={
                        "belt_to_ground_type": "output",
                        "material_item": service.item,
                    },
                )
                input_position = Position(
                    service.line_x + source_side * 2.5,
                    cross_y,
                )
                input_action = add_build(
                    "underground-belt",
                    input_position,
                    approach_direction,
                    f"{service.item}:loading-crossing-input",
                    block_id,
                    depends_on=(output_action,),
                    extra={
                        "belt_to_ground_type": "input",
                        "material_item": service.item,
                    },
                )
                for position in (
                    connector_position,
                    output_position,
                    input_position,
                ):
                    planned_belts.add(_tile(position))
                minimum_x = math.floor(
                    min(input_position.x, output_position.x)
                )
                maximum_x = math.floor(
                    max(input_position.x, output_position.x)
                )
                underground_tunnels.update(
                    (x, math.floor(cross_y), 0)
                    for x in range(minimum_x, maximum_x + 1)
                )
                underground_endpoints.update(
                    (x, math.floor(cross_y), 0)
                    for x in range(minimum_x, maximum_x + 1)
                )
                add_loading_approach(input_position, input_action)

            for cargo_y in loading_cargo_centers:
                for side in (-1, 1):
                    feeder_x = service.line_x + side * 4.5
                    feeder_actions = feeder_actions_by_side[side]
                    for offset in loading_transfer_offsets:
                        chest_position = Position(
                            service.line_x + side * 2.5,
                            cargo_y + offset,
                        )
                        wagon_inserter = Position(
                            service.line_x + side * 1.5,
                            cargo_y + offset,
                        )
                        feeder_inserter = Position(
                            service.line_x + side * 3.5,
                            cargo_y + offset,
                        )
                        belt_position = Position(
                            feeder_x,
                            cargo_y + offset,
                        )
                        chest_action = add_build(
                            chest_name,
                            chest_position,
                            Direction.NORTH,
                            f"{service.item}:loading-buffer",
                            block_id,
                        )
                        add_build(
                            "fast-inserter",
                            feeder_inserter,
                            (Direction.WEST if side < 0 else Direction.EAST),
                            f"{service.item}:belt-to-loading-buffer",
                            block_id,
                            depends_on=(
                                chest_action,
                                feeder_actions[_tile(belt_position)],
                            ),
                        )
                        add_build(
                            "fast-inserter",
                            wagon_inserter,
                            (Direction.WEST if side < 0 else Direction.EAST),
                            f"{service.item}:loading-buffer-to-wagon",
                            block_id,
                            depends_on=(chest_action,),
                            extra={
                                "rail_service_id": service.service_id,
                                "rail_station_transfer": True,
                            },
                        )
                        _reserve_point(planned_tiles, chest_position)
                        _reserve_point(planned_tiles, feeder_inserter)
                        _reserve_point(planned_tiles, wagon_inserter)

            selected_drills = self._select_drills(
                service,
                context,
                blocked_world
                | planned_tiles
                | planned_belts
                | water
                | other_service_reservations,
            )
            for drill in selected_drills:
                _reserve_box(planned_tiles, drill, 1)
            drill_output_options: dict[
                tuple[int, int],
                tuple[tuple[int, tuple[int, int]], ...],
            ] = {}
            for drill in sorted(
                selected_drills,
                key=lambda position: (position.y, position.x),
            ):
                horizontal = (
                    (Direction.EAST, (2, 0))
                    if service.line_x >= drill.x
                    else (Direction.WEST, (-2, 0))
                )
                opposite = (
                    (Direction.WEST, (-2, 0))
                    if horizontal[0] == Direction.EAST
                    else (Direction.EAST, (2, 0))
                )
                candidates = (
                    horizontal,
                    (Direction.SOUTH, (0, 2)),
                    (Direction.NORTH, (0, -2)),
                    opposite,
                )
                unavailable = (
                    blocked_world
                    | planned_tiles
                    | planned_belts
                    | water
                    | other_service_reservations
                )
                assigned = next(
                    (
                        option
                        for option in candidates
                        if _tile(drill.offset(*option[1])) not in unavailable
                    ),
                    None,
                )
                if assigned is None:
                    raise RailPlanningError(
                        f"selected {service.item} drill at "
                        f"{drill.x:g},{drill.y:g} has no legal output tile"
                    )
                ordered_options = tuple(dict.fromkeys((assigned, *candidates)))
                drill_output_options[_tile(drill)] = ordered_options
                planned_tiles.add(_tile(drill.offset(*assigned[1])))
            for x, y in sorted(
                station_power_consumers,
                key=lambda tile: (tile[1], tile[0]),
            ):
                consumer = Position(x + 0.5, y + 0.5)
                if any(
                    abs(point.x - consumer.x) <= pole_supply_radius
                    and abs(point.y - consumer.y) <= pole_supply_radius
                    for point in (
                        *existing_power,
                        *(value[1] for value in power_targets),
                    )
                ):
                    continue
                reserve_power_target(
                    block_id,
                    consumer,
                    pole_supply_radius,
                    excluded=station_reserved_tiles,
                )
            use_outside_order = (
                self._routing_order == "outside-in"
                or (
                    self._routing_order == "first-service-outside"
                    and first_service_by_item[service.item]
                    == service.service_id
                )
            )
            if use_outside_order:
                routing_targets = tuple(
                    sorted(
                        loader_targets,
                        key=lambda target: (
                            -abs(target.x - service.line_x),
                            target.y,
                            target.x,
                        ),
                    )
                )
                drills_by_x = sorted(
                    selected_drills,
                    key=lambda position: (
                        -source_side * (position.x - service.line_x),
                        -position.y,
                        position.x,
                    ),
                )
            else:
                routing_targets = tuple(
                    sorted(
                        loader_targets,
                        key=lambda target: (
                            abs(target.x - service.line_x),
                            target.y,
                            target.x,
                        ),
                    )
                )
                drills_by_x = sorted(
                    selected_drills,
                    key=lambda position: (
                        source_side * (position.x - service.line_x),
                        -position.y,
                        position.x,
                    ),
                )
            group_count = len(routing_targets)
            group_size, larger_groups = divmod(
                len(drills_by_x),
                group_count,
            )
            spatial_groups: list[list[Position]] = []
            group_start = 0
            for index in range(group_count):
                group_end = (
                    group_start + group_size + (1 if index < larger_groups else 0)
                )
                spatial_groups.append(drills_by_x[group_start:group_end])
                group_start = group_end
            drill_groups = tuple(spatial_groups)
            ordered_drill_groups = tuple(
                sorted(
                    drills,
                    key=lambda drill: (
                        -(abs(drill.x - target.x) + abs(drill.y - target.y)),
                        drill.y,
                        drill.x,
                    ),
                )
                for drills, target in zip(
                    drill_groups,
                    routing_targets,
                )
            )
            group_networks = [
                {_tile(target): int(approach_direction)}
                for target in routing_targets
            ]
            planned_tiles.difference_update(
                {
                    _tile(
                        drill.offset(
                            *drill_output_options[_tile(drill)][0][1]
                        )
                    )
                    for drill in selected_drills
                }
            )
            group_records = tuple(
                (
                    group_index,
                    ordered_drills,
                    target,
                    network,
                )
                for group_index, (
                    ordered_drills,
                    target,
                    network,
                ) in enumerate(
                    zip(
                        ordered_drill_groups,
                        routing_targets,
                        group_networks,
                    ),
                    start=1,
                )
            )

            def plan_collection_backbone(
                group_index: int,
                ordered_drills: Iterable[Position],
                target: Position,
                network: dict[tuple[int, int], int],
                reserved_belts: set[tuple[int, int]],
                reserved_tunnels: set[tuple[int, int, int]],
                reserved_endpoints: set[tuple[int, int, int]],
            ) -> tuple[BeltRouteStep, ...]:
                drills = tuple(ordered_drills)
                minimum_drill_x = min(
                    _tile(drill)[0] - 1 for drill in drills
                )
                maximum_drill_x = max(
                    _tile(drill)[0] + 1 for drill in drills
                )
                minimum_drill_y = min(
                    _tile(drill)[1] for drill in drills
                )
                maximum_drill_y = max(
                    _tile(drill)[1] for drill in drills
                )
                group_center_x = (
                    minimum_drill_x + maximum_drill_x
                ) / 2
                target_side = 1 if target.x >= group_center_x else -1
                near_x = (
                    maximum_drill_x + 1
                    if target_side > 0
                    else minimum_drill_x - 1
                )
                far_x = (
                    minimum_drill_x - 1
                    if target_side > 0
                    else maximum_drill_x + 1
                )
                trunk_x_candidates = tuple(
                    dict.fromkeys(
                        (
                            near_x,
                            near_x + target_side,
                            far_x,
                            far_x - target_side,
                        )
                    )
                )
                target_is_south = target.y >= (
                    minimum_drill_y + maximum_drill_y
                ) / 2
                collection_endpoints = tuple(
                    pair
                    for margin in (3, 4, 2, 5, 6, 8)
                    for pair in (
                        (
                            minimum_drill_y - margin,
                            maximum_drill_y + margin,
                        )
                        if target_is_south
                        else (
                            maximum_drill_y + margin,
                            minimum_drill_y - margin,
                        ),
                        (
                            maximum_drill_y + margin,
                            minimum_drill_y - margin,
                        )
                        if target_is_south
                        else (
                            minimum_drill_y - margin,
                            maximum_drill_y + margin,
                        ),
                    )
                )
                candidates: list[
                    tuple[
                        int,
                        int,
                        int,
                        tuple[BeltRouteStep, ...],
                    ]
                ] = []
                diagnostics: list[str] = []
                for trunk_x in trunk_x_candidates:
                    trunk_blocked = (
                        blocked_world
                        | planned_tiles
                        | reserved_belts
                        | water
                        | other_service_reservations
                    )
                    for entry_y, exit_y in collection_endpoints:
                        entry_tile = (trunk_x, entry_y)
                        exit_tile = (trunk_x, exit_y)
                        if (
                            entry_tile in trunk_blocked
                            or exit_tile in trunk_blocked
                        ):
                            diagnostics.append(
                                f"x={trunk_x} exit={exit_y} "
                                "has a blocked endpoint"
                            )
                            continue
                        collection = _bounded_path_with_underground(
                            Position(
                                trunk_x + 0.5,
                                entry_y + 0.5,
                            ),
                            Position(
                                trunk_x + 0.5,
                                exit_y + 0.5,
                            ),
                            trunk_blocked - {entry_tile, exit_tile},
                            max(
                                64,
                                abs(exit_y - entry_y) + 64,
                            ),
                            max_span=5,
                            tunnel_occupancy=reserved_tunnels,
                            endpoint_occupancy=reserved_endpoints,
                        )
                        if collection is None or not _route_is_simple_and_new(
                            collection.steps,
                            reserved_belts,
                        ):
                            diagnostics.append(
                                f"x={trunk_x} exit={exit_y} "
                                "has no collection lane"
                            )
                            continue
                        collection_tiles = {
                            _tile(step.position)
                            for step in collection.steps
                        }
                        local_tunnels = (
                            reserved_tunnels
                            | _underground_tunnel_occupancy(
                                collection.steps
                            )
                        )
                        local_endpoints = (
                            reserved_endpoints
                            | _rail_underground_endpoint_occupancy(
                                collection.steps
                            )
                        )
                        routing_blocked = (
                            trunk_blocked
                            | set(network)
                            | (collection_tiles - {exit_tile})
                        )
                        route = _bounded_path_to_belt_network(
                            Position(
                                trunk_x + 0.5,
                                exit_y + 0.5,
                            ),
                            network,
                            routing_blocked - {exit_tile},
                            8192,
                            non_ingress=non_ingress_belts,
                        )
                        route_steps = tuple(
                            BeltRouteStep(position)
                            for position in route
                        )
                        if not route_steps and (
                            "underground-belt" in capabilities.entities
                            and "underground-belt" in self.catalog.items
                        ):
                            underground = (
                                _bounded_underground_path_to_belt_network(
                                    Position(
                                        trunk_x + 0.5,
                                        exit_y + 0.5,
                                    ),
                                    network,
                                    routing_blocked - {exit_tile},
                                    8192,
                                    max_span=5,
                                    tunnel_occupancy=local_tunnels,
                                    endpoint_occupancy=local_endpoints,
                                    non_ingress=non_ingress_belts,
                                )
                            )
                            if underground is not None:
                                route_steps = underground.steps
                        backbone = (
                            *collection.steps[:-1],
                            *route_steps,
                        )
                        if not route_steps or not _route_is_simple_and_new(
                            tuple(backbone),
                            reserved_belts,
                        ):
                            diagnostics.append(
                                f"x={trunk_x} exit={exit_y} has no route"
                            )
                            continue
                        candidates.append(
                            (
                                len(backbone),
                                trunk_x,
                                exit_y,
                                tuple(backbone),
                            )
                        )
                if not candidates:
                    raise RailPlanningError(
                        f"could not route {service.item} loading feeder "
                        f"{group_index} collection backbone: "
                        + "; ".join(diagnostics[:8])
                    )
                return min(
                    candidates,
                    key=lambda candidate: candidate[:3],
                )[3]

            reserved_backbone_belts = set(planned_belts)
            reserved_backbone_tunnels = set(underground_tunnels)
            reserved_backbone_endpoints = set(underground_endpoints)
            group_backbones: dict[
                int,
                tuple[BeltRouteStep, ...],
            ] = {}
            for group_index, ordered_drills, target, network in group_records:
                backbone = plan_collection_backbone(
                    group_index,
                    ordered_drills,
                    target,
                    network,
                    reserved_backbone_belts,
                    reserved_backbone_tunnels,
                    reserved_backbone_endpoints,
                )
                group_backbones[group_index] = backbone
                reserved_backbone_belts.update(
                    _tile(step.position) for step in backbone[:-1]
                )
                reserved_backbone_tunnels.update(
                    _underground_tunnel_occupancy(backbone)
                )
                reserved_backbone_endpoints.update(
                    _rail_underground_endpoint_occupancy(backbone)
                )
            service_network: dict[tuple[int, int], int] = {}
            for _, _, _, network in group_records:
                service_network.update(network)
            for backbone in group_backbones.values():
                for current, following in zip(backbone, backbone[1:]):
                    current_position = Position(
                        math.floor(current.position.x) + 0.5,
                        math.floor(current.position.y) + 0.5,
                    )
                    following_position = Position(
                        math.floor(following.position.x) + 0.5,
                        math.floor(following.position.y) + 0.5,
                    )
                    service_network[_tile(current_position)] = (
                        int(current.direction)
                        if current.direction is not None
                        else _direction_between(
                            current_position,
                            following_position,
                        )
                    )
            future_backbone_non_ingress = {
                _tile(step.position)
                for backbone in group_backbones.values()
                for step in backbone[:-1]
                if step.entity == "underground-belt"
            }
            future_backbone_tiles = set().union(
                *(
                    {
                        _tile(step.position)
                        for step in backbone[:-1]
                    }
                    for backbone in group_backbones.values()
                )
            )
            planned_tiles.update(future_backbone_tiles)
            for backbone in group_backbones.values():
                underground_tunnels.update(
                    _underground_tunnel_occupancy(backbone)
                )
                underground_endpoints.update(
                    _rail_underground_endpoint_occupancy(backbone)
                )

            for (
                group_index,
                ordered_drills,
                target,
                network,
            ) in group_records:
                backbone = group_backbones[group_index]
                planned_tiles.difference_update(
                    _tile(step.position) for step in backbone[:-1]
                )
                flow_id = (
                    f"{service.service_id}-feeder-{group_index}"
                )
                backbone_previous = ""
                for current, following in zip(
                    backbone,
                    backbone[1:],
                ):
                    current_position = Position(
                        math.floor(current.position.x) + 0.5,
                        math.floor(current.position.y) + 0.5,
                    )
                    following_position = Position(
                        math.floor(following.position.x) + 0.5,
                        math.floor(following.position.y) + 0.5,
                    )
                    belt_direction = (
                        int(current.direction)
                        if current.direction is not None
                        else _direction_between(
                            current_position,
                            following_position,
                        )
                    )
                    extra = {
                        "material_item": service.item,
                        "flow_id": flow_id,
                    }
                    if current.belt_to_ground_type:
                        extra["belt_to_ground_type"] = (
                            current.belt_to_ground_type
                        )
                    backbone_previous = add_build(
                        current.entity,
                        current_position,
                        belt_direction,
                        f"{service.item}:collection-backbone",
                        block_id,
                        depends_on=(
                            (backbone_previous,)
                            if backbone_previous
                            else ()
                        ),
                        extra=extra,
                    )
                    planned_belts.add(_tile(current_position))
                    network[_tile(current_position)] = belt_direction
                underground_tunnels.update(
                    _underground_tunnel_occupancy(backbone)
                )
                underground_endpoints.update(
                    _rail_underground_endpoint_occupancy(backbone)
                )

                for drill_index, drill in enumerate(
                    ordered_drills,
                    start=1,
                ):
                    output_options = drill_output_options[_tile(drill)]
                    route_candidates: list[
                        tuple[
                            int,
                            int,
                            Position,
                            int,
                            tuple[BeltRouteStep, ...],
                        ]
                    ] = []
                    for option_index, (direction, offset) in enumerate(output_options):
                        output = drill.offset(*offset)
                        output_tile = _tile(output)
                        routing_blocked = (
                            blocked_world
                            | planned_tiles
                            | planned_belts
                            | water
                            | set(network)
                            | other_service_reservations
                        )
                        if (
                            output_tile in routing_blocked
                            and output_tile not in network
                        ):
                            continue
                        route = _bounded_path_to_belt_network(
                            output,
                            network,
                            routing_blocked - {output_tile},
                            8192,
                            non_ingress=(
                                non_ingress_belts
                                | future_backbone_non_ingress
                            ),
                        )
                        if route and _route_is_simple_and_new(
                            tuple(BeltRouteStep(position) for position in route),
                            planned_belts,
                        ):
                            route_candidates.append(
                                (
                                    len(route),
                                    option_index,
                                    output,
                                    direction,
                                    tuple(
                                        BeltRouteStep(position) for position in route
                                    ),
                                )
                            )
                    if not route_candidates:
                        for option_index, (direction, offset) in enumerate(
                            output_options
                        ):
                            output = drill.offset(*offset)
                            output_tile = _tile(output)
                            if (
                                output_tile in service_network
                                and output_tile not in blocked_world
                                and output_tile not in water
                                and output_tile
                                not in other_service_reservations
                            ):
                                route_candidates.append(
                                    (
                                        1,
                                        option_index,
                                        output,
                                        direction,
                                        (BeltRouteStep(output),),
                                    )
                                )
                    if (
                        not route_candidates
                        and "underground-belt" in capabilities.entities
                        and "underground-belt" in self.catalog.items
                    ):
                        for option_index, (direction, offset) in enumerate(
                            output_options
                        ):
                            output = drill.offset(*offset)
                            output_tile = _tile(output)
                            routing_blocked = (
                                blocked_world
                                | planned_tiles
                                | planned_belts
                                | water
                                | set(network)
                                | other_service_reservations
                            )
                            if (
                                output_tile in routing_blocked
                                and output_tile not in network
                            ):
                                continue
                            underground = (
                                _bounded_underground_path_to_belt_network(
                                    output,
                                    network,
                                    routing_blocked - {output_tile},
                                    8192,
                                    max_span=5,
                                    tunnel_occupancy=underground_tunnels,
                                    endpoint_occupancy=underground_endpoints,
                                    non_ingress=(
                                        non_ingress_belts
                                        | future_backbone_non_ingress
                                    ),
                                )
                            )
                            if underground is None:
                                continue
                            if not _route_is_simple_and_new(
                                underground.steps,
                                planned_belts,
                            ):
                                continue
                            route_candidates.append(
                                (
                                    len(underground.steps),
                                    option_index,
                                    output,
                                    direction,
                                    underground.steps,
                                )
                            )
                    if not route_candidates:
                        for option_index, (direction, offset) in enumerate(
                            output_options
                        ):
                            output = drill.offset(*offset)
                            output_tile = _tile(output)
                            routing_blocked = (
                                blocked_world
                                | planned_tiles
                                | planned_belts
                                | water
                                | set(service_network)
                                | other_service_reservations
                            )
                            if (
                                output_tile in routing_blocked
                                and output_tile not in service_network
                            ):
                                continue
                            route = _bounded_path_to_belt_network(
                                output,
                                service_network,
                                routing_blocked - {output_tile},
                                8192,
                                non_ingress=(
                                    non_ingress_belts
                                    | future_backbone_non_ingress
                                ),
                            )
                            if route and _route_is_simple_and_new(
                                tuple(
                                    BeltRouteStep(position)
                                    for position in route
                                ),
                                planned_belts,
                            ):
                                route_candidates.append(
                                    (
                                        len(route),
                                        option_index,
                                        output,
                                        direction,
                                        tuple(
                                            BeltRouteStep(position)
                                            for position in route
                                        ),
                                    )
                                )
                    if (
                        not route_candidates
                        and "underground-belt" in capabilities.entities
                        and "underground-belt" in self.catalog.items
                    ):
                        for option_index, (direction, offset) in enumerate(
                            output_options
                        ):
                            output = drill.offset(*offset)
                            output_tile = _tile(output)
                            routing_blocked = (
                                blocked_world
                                | planned_tiles
                                | planned_belts
                                | water
                                | set(service_network)
                                | other_service_reservations
                            )
                            if (
                                output_tile in routing_blocked
                                and output_tile not in service_network
                            ):
                                continue
                            underground = (
                                _bounded_underground_path_to_belt_network(
                                    output,
                                    service_network,
                                    routing_blocked - {output_tile},
                                    8192,
                                    max_span=5,
                                    tunnel_occupancy=underground_tunnels,
                                    endpoint_occupancy=underground_endpoints,
                                    non_ingress=(
                                        non_ingress_belts
                                        | future_backbone_non_ingress
                                    ),
                                )
                            )
                            if underground is None:
                                continue
                            if not _route_is_simple_and_new(
                                underground.steps,
                                planned_belts,
                            ):
                                continue
                            route_candidates.append(
                                (
                                    len(underground.steps),
                                    option_index,
                                    output,
                                    direction,
                                    underground.steps,
                                )
                            )
                    if not route_candidates:
                        output_diagnostics = []
                        for direction, offset in output_options:
                            output_tile = _tile(drill.offset(*offset))
                            blockers = []
                            if output_tile in blocked_world:
                                blockers.append("world")
                            if output_tile in planned_tiles:
                                blockers.append("planned")
                            if output_tile in planned_belts:
                                blockers.append("belt")
                            if output_tile in water:
                                blockers.append("water")
                            if output_tile in network:
                                blockers.append("network")
                            if output_tile in future_backbone_tiles:
                                blockers.append("future-backbone")
                            output_diagnostics.append(
                                f"{output_tile[0]},{output_tile[1]}="
                                f"{'+'.join(blockers) or 'unroutable'}"
                                f"/{int(direction)}"
                            )
                        raise RailPlanningError(
                            f"could not route {service.item} drill "
                            f"{drill_index} at {drill.x:g},{drill.y:g} "
                            f"to loading feeder {group_index}: "
                            + "; ".join(output_diagnostics)
                        )
                    _, _, _, direction, route = min(route_candidates)
                    downstream_belt = ""
                    for current, following in reversed(
                        tuple(zip(route, route[1:]))
                    ):
                        current_position = Position(
                            math.floor(current.position.x) + 0.5,
                            math.floor(current.position.y) + 0.5,
                        )
                        following_position = Position(
                            math.floor(following.position.x) + 0.5,
                            math.floor(following.position.y) + 0.5,
                        )
                        belt_direction = (
                            int(current.direction)
                            if current.direction is not None
                            else _direction_between(
                                current_position,
                                following_position,
                            )
                        )
                        route_extra = {
                            "material_item": service.item,
                            "flow_id": flow_id,
                        }
                        if current.belt_to_ground_type:
                            route_extra["belt_to_ground_type"] = (
                                current.belt_to_ground_type
                            )
                        downstream_belt = add_build(
                            current.entity,
                            current_position,
                            belt_direction,
                            f"{service.item}:mine-to-loader",
                            block_id,
                            depends_on=(
                                (downstream_belt,)
                                if downstream_belt
                                else ()
                            ),
                            extra=route_extra,
                        )
                        planned_belts.add(_tile(current_position))
                        network[_tile(current_position)] = belt_direction
                        service_network[_tile(current_position)] = (
                            belt_direction
                        )
                    add_build(
                        "electric-mining-drill",
                        drill,
                        direction,
                        f"{service.item}:mine",
                        block_id,
                        depends_on=(
                            (downstream_belt,)
                            if downstream_belt
                            else ()
                        ),
                    )
                    drill_contracts.append(drill.to_dict())
                    underground_tunnels.update(
                        _underground_tunnel_occupancy(route)
                    )
                    underground_endpoints.update(
                        _rail_underground_endpoint_occupancy(route)
                    )

            for drill in sorted(
                selected_drills,
                key=lambda position: (position.y, position.x),
            ):
                if any(
                    abs(point.x - drill.x) <= pole_supply_radius
                    and abs(point.y - drill.y) <= pole_supply_radius
                    for point in (
                        *existing_power,
                        *(value[1] for value in power_targets),
                    )
                ):
                    continue
                reserve_power_target(
                    block_id,
                    drill,
                    pole_supply_radius,
                )

            endpoint_count = len(unloading_cargo_centers) * 8
            if endpoint_count != self.output_endpoints_per_service:
                raise RailPlanningError(
                    "rail unload geometry does not match its endpoint contract"
                )
            endpoint_rate = service.target_rate / endpoint_count
            if endpoint_rate > self.maximum_endpoint_rate + 1e-6:
                raise RailPlanningError(
                    f"{service.service_id} requires {endpoint_rate:g}/minute "
                    "from each managed chest; compile another service shard"
                )
            for side in (-1, 1):
                for cargo_index, cargo_y in enumerate(
                    unloading_cargo_centers,
                    start=1,
                ):
                    for index, offset in enumerate(
                        (-1.5, -0.5, 0.5, 1.5),
                        start=1,
                    ):
                        chest_position = Position(
                            service.line_x + side * 2.5,
                            cargo_y + offset,
                        )
                        inserter_position = Position(
                            service.line_x + side * 1.5,
                            cargo_y + offset,
                        )
                        chest_action = add_build(
                            chest_name,
                            chest_position,
                            Direction.NORTH,
                            f"{service.item}:managed-output",
                            block_id,
                        )
                        add_build(
                            "fast-inserter",
                            inserter_position,
                            Direction.EAST if side < 0 else Direction.WEST,
                            f"{service.item}:wagon-to-output",
                            block_id,
                            depends_on=(chest_action,),
                            extra={
                                "rail_service_id": service.service_id,
                                "rail_station_transfer": True,
                            },
                        )
                        endpoint_id = (
                            f"{service.service_id}-output-wagon-{cargo_index}-"
                            f"{'west' if side < 0 else 'east'}-{index}"
                        )
                        register_id = (
                            f"{service.service_id}-register-wagon-"
                            f"{cargo_index}-"
                            f"{'west' if side < 0 else 'east'}-{index}"
                        )
                        add_configuration(
                            register_id,
                            "register_input",
                            f"Register managed {service.item} rail output.",
                            chest_position,
                            block_id,
                            {
                                "endpoint_id": endpoint_id,
                                "entity": chest_name,
                                "item": service.item,
                                "rate_per_minute": endpoint_rate,
                            },
                            (chest_action,),
                        )
                        endpoint_contracts.append(
                            {
                                "endpoint_id": endpoint_id,
                                "item": service.item,
                                "rate_per_minute": endpoint_rate,
                                "position": chest_position.to_dict(),
                            }
                        )
                        _reserve_point(planned_tiles, chest_position)
                        _reserve_point(planned_tiles, inserter_position)

            loading_departure_items = min(
                self.maximum_loading_departure_items,
                max(
                    1,
                    math.ceil(
                        service.target_rate
                        * self.loading_departure_window_minutes
                    ),
                ),
            )
            configure_action = add_configuration(
                f"{block_id}-configure",
                "configure_train",
                f"Configure the dedicated {service.item} shuttle schedule.",
                train_positions[0][1],
                block_id,
                {
                    "service_id": service.service_id,
                    "item": service.item,
                    "target_rate_per_minute": service.target_rate,
                    "minimum_rate_per_minute": service.minimum_rate,
                    "loading_station": service.loading_station,
                    "unloading_station": service.unloading_station,
                    "expected_locomotives": 2,
                    "expected_cargo_wagons": 4,
                    "loading_wait_condition": "item_count",
                    "loading_item_count": loading_departure_items,
                    "unloading_wait_condition": "empty",
                },
                (
                    loading_name,
                    unloading_name,
                    fuel_action,
                    *train_actions,
                ),
            )
            service_contracts.append(
                {
                    "id": service.service_id,
                    "item": service.item,
                    "target_rate_per_minute": service.target_rate,
                    "minimum_rate_per_minute": service.minimum_rate,
                    "loading_station": service.loading_station,
                    "unloading_station": service.unloading_station,
                    "loading_wait_condition": "item_count",
                    "loading_item_count": loading_departure_items,
                    "unloading_wait_condition": "empty",
                    "configure_action_id": configure_action,
                }
            )

        self._add_power_network(
            services,
            actions,
            previews,
            required,
            planned_tiles | planned_belts,
            blocked_world | water,
            pole_name,
            power_targets,
        )
        _validate_unique_build_tiles(actions)
        _validate_underground_endpoint_clearance(actions, max_span=5)
        _validate_underground_side_ingress(actions)
        _bind_train_activation_dependencies(actions)
        _bind_rolling_stock_activation_dependencies(actions)
        self._require_positions_in_zone(previews, zone)
        power_anchor = Position.from_dict(context["power_poles"][0]["position"])
        packages = _make_work_packages(
            actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        verification = VerificationSpec(
            target_item="iron-ore",
            target_rate_per_minute=rates["iron-ore"],
            minimum_rate_per_minute=rates["iron-ore"] * 0.8,
            warmup_ticks=0,
            window_ticks=7200,
            deadline_ticks=43200,
            domain="rail-deliveries",
            contracts={
                "services": service_contracts,
                "mining_drills": drill_contracts,
                "endpoints": endpoint_contracts,
            },
        )
        quote = {
            "materials": dict(required),
            "power_kw": (
                required[self._placement_item("electric-mining-drill")] * 90.0 + 2500.0
            ),
            "area_tiles": _preview_area(previews),
        }
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Two dedicated ore shuttles with powered mining, bounded "
                "loading and unloading stations, physical trains, and measured "
                "delivery contracts."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "Iron and copper use separate dedicated cargo services.",
                "Every mine and station is powered and connected to its rail.",
                "Each service completes two loaded deliveries.",
                "Measured delivery throughput reaches 80% of its quote.",
                "Both physical workers commit construction actions.",
            ),
            risk=RiskAssessment(
                RiskLevel.MEDIUM,
                (
                    "constructs rolling stock and autonomous train schedules",
                    "uses only dedicated rail without changing existing signals",
                ),
            ),
            anchor=power_anchor,
            expected_metrics={
                f"{item}-delivery-per-minute": rate for item, rate in rates.items()
            },
            planner_version=self.id,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=6,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _service_rates(self, sketch: PlanSketch) -> dict[str, float]:
        rates = {
            str(item): float(rate)
            for item, rate in (
                self.stage.verification.get("output_rates") or {}
            ).items()
            if str(item) in self.supported_items and float(rate) > 0
        }
        for block in sketch.topology_blocks:
            item = block.target_item
            if item in self.supported_items and block.target_rate_per_minute > 0:
                rates[item] = block.target_rate_per_minute
        for item in self.supported_items:
            rates.setdefault(item, 900.0)
        return dict(sorted(rates.items()))

    def _planning_center(
        self,
        owner: Any,
    ) -> Position:
        configured = self.mission.spec.constraints.get("planning_center")
        if isinstance(configured, dict):
            return Position.from_dict(configured)
        return owner.position if owner is not None else Position(0, 0)

    def _resource_patch_candidates(
        self,
    ) -> dict[str, tuple[dict[str, Any], ...]]:
        context = self.snapshot.site_context or {}
        raw = context.get("resource_patch_clusters") or context.get(
            "resource_patches",
            [],
        )
        grouped: dict[str, list[dict[str, Any]]] = {
            item: [] for item in self.supported_items
        }
        for value in raw:
            name = str(value.get("name", ""))
            if name in grouped:
                grouped[name].append(dict(value))
        return {
            item: tuple(
                sorted(
                    values,
                    key=lambda value: (
                        float(value.get("minimum_y", 0)),
                        float(value.get("minimum_x", 0)),
                        str(value.get("id", "")),
                    ),
                )
            )
            for item, values in grouped.items()
            if values
        }

    def _select_resource_patches(
        self,
        rates: dict[str, float],
        center: Position,
    ) -> dict[str, dict[str, Any]]:
        candidates = self._resource_patch_candidates()
        selected: dict[str, dict[str, Any]] = {}
        for item in self.supported_items:
            required = math.ceil(
                rates[item] * self.mining_capacity_headroom / self._rate_per_drill(item)
            )
            available = list(candidates.get(item, ()))
            if not available:
                raise RailPlanningError(f"bounded survey is missing {item}")
            capable = [
                patch
                for patch in available
                if self._sample_count_in_patch(item, patch) >= required
            ]
            if not capable:
                raise RailPlanningError(
                    f"no surveyed {item} patch has {required} usable samples"
                )
            north = [
                patch
                for patch in capable
                if float(patch.get("maximum_y", math.inf)) < center.y + 20
            ]
            pool = north or capable
            selected[item] = min(
                pool,
                key=lambda patch: (
                    -self._patch_distance_squared(patch, center),
                    float(patch.get("minimum_y", 0)),
                    float(patch.get("minimum_x", 0)),
                    str(patch.get("id", "")),
                ),
            )
        return selected

    def _sample_count_in_patch(
        self,
        item: str,
        patch: dict[str, Any],
    ) -> int:
        return sum(
            1
            for value in (self.snapshot.site_context or {})
            .get(
                "resource_samples_by_name",
                {},
            )
            .get(item, [])
            if self._position_in_patch(
                Position.from_dict(value.get("position")),
                patch,
            )
        )

    @staticmethod
    def _patch_distance_squared(
        patch: dict[str, Any],
        center: Position,
    ) -> float:
        patch_center = Position.from_dict(patch.get("center"))
        return (patch_center.x - center.x) ** 2 + (patch_center.y - center.y) ** 2

    @staticmethod
    def _position_in_patch(
        position: Position,
        patch: dict[str, Any],
    ) -> bool:
        return float(patch.get("minimum_x", -math.inf)) <= position.x <= float(
            patch.get("maximum_x", math.inf)
        ) and float(patch.get("minimum_y", -math.inf)) <= position.y <= float(
            patch.get("maximum_y", math.inf)
        )

    def _service_geometries(
        self,
        rates: dict[str, float],
        patches: dict[str, dict[str, Any]],
        center: Position,
        zone: dict[str, Any],
        blocked: set[tuple[int, int]],
    ) -> tuple[RailServiceGeometry, ...]:
        selected_x: list[int] = []
        services: list[RailServiceGeometry] = []
        maximum_service_rate = (
            self.output_endpoints_per_service * self.maximum_endpoint_rate
        )
        for item in self.supported_items:
            patch = patches.get(item)
            if patch is None:
                raise RailPlanningError(f"bounded survey is missing {item}")
            patch_center = Position.from_dict(patch.get("center"))
            patch_bottom = float(
                patch.get(
                    "maximum_y",
                    patch_center.y,
                )
            )
            patch_top = float(
                patch.get(
                    "minimum_y",
                    patch_center.y,
                )
            )
            loading_candidates = tuple(
                dict.fromkeys(
                    _odd_at_or_after(value)
                    for value in (
                        patch_bottom + 15,
                        patch_top - 50,
                        patch_bottom + 63,
                        patch_top - 98,
                        patch_bottom + 111,
                        patch_top - 146,
                    )
                    if (
                        float(zone["left_top_y"]) + 7
                        <= value
                        <= float(zone["right_bottom_y"]) - 36
                    )
                )
            )
            unloading_candidates = tuple(
                dict.fromkeys(
                    _odd_at_or_after(center.y + offset)
                    for offset in (
                        35,
                        99,
                        163,
                        227,
                        -29,
                        291,
                    )
                    if (
                        float(zone["left_top_y"]) + 35
                        <= center.y + offset
                        <= float(zone["right_bottom_y"]) - 7
                    )
                )
            )
            if not loading_candidates or not unloading_candidates:
                raise RailPlanningError(
                    f"bounded rail survey has no station rows for {item}"
                )
            shard_count = max(
                1,
                math.ceil(rates[item] / maximum_service_rate),
            )
            shard_rate = rates[item] / shard_count
            patch_left = float(patch.get("minimum_x", patch_center.x))
            patch_right = float(patch.get("maximum_x", patch_center.x))
            if patch_center.x >= center.x:
                preferred_line_x = patch_right + 26
                secondary_line_x = patch_left - 26
            else:
                preferred_line_x = patch_left - 26
                secondary_line_x = patch_right + 26
            candidates = self._line_candidates(
                patch_center.x,
                zone,
                preferred_x=preferred_line_x,
                secondary_x=secondary_line_x,
            )
            for shard_index in range(1, shard_count + 1):
                geometry = next(
                    (
                        (candidate, loading_y, unloading_y)
                        for candidate in candidates
                        for loading_y in loading_candidates
                        for unloading_y in unloading_candidates
                        if unloading_y - loading_y >= 64
                        if all(
                            abs(candidate - prior)
                            >= self.minimum_parallel_line_spacing
                            for prior in selected_x
                        )
                        and self._line_is_clear(
                            candidate,
                            loading_y,
                            unloading_y,
                            blocked,
                            zone,
                        )
                    ),
                    None,
                )
                if geometry is None:
                    raise RailPlanningError(
                        "no clear dedicated north-south rail corridor reaches "
                        f"{item} service {shard_index}/{shard_count}"
                    )
                line_x, loading_y, unloading_y = geometry
                selected_x.append(line_x)
                suffix = (
                    f"-{shard_index:02d}"
                    if shard_count > 1
                    else ""
                )
                label = (
                    f" {shard_index:02d}"
                    if shard_count > 1
                    else ""
                )
                service_id = (
                    f"{self.mission.spec.id}-{item}-shuttle{suffix}"
                )
                services.append(
                    RailServiceGeometry(
                        service_id=service_id,
                        item=item,
                        target_rate=shard_rate,
                        minimum_rate=shard_rate * 0.8,
                        line_x=line_x,
                        loading_stop_y=loading_y,
                        unloading_stop_y=unloading_y,
                        loading_station=(
                            f"FC {self.mission.spec.id} {item} Load{label}"
                        ),
                        unloading_station=(
                            f"FC {self.mission.spec.id} {item} Unload{label}"
                        ),
                    )
                )
        return tuple(services)

    def _services_for_routing(
        self,
        services: Iterable[RailServiceGeometry],
        patches: dict[str, dict[str, Any]],
    ) -> tuple[RailServiceGeometry, ...]:
        item_order = {
            item: index for index, item in enumerate(self.supported_items)
        }
        return tuple(
            sorted(
                services,
                key=lambda service: (
                    item_order.get(service.item, len(item_order)),
                    -abs(
                        service.line_x
                        - Position.from_dict(
                            patches[service.item].get("center")
                        ).x
                    ),
                    service.service_id,
                ),
            )
        )

    @staticmethod
    def _line_candidates(
        patch_x: float,
        zone: dict[str, Any],
        *,
        preferred_x: float | None = None,
        secondary_x: float | None = None,
    ) -> tuple[int, ...]:
        # Source-facing loading branches reach 27 tiles from the
        # rail centerline. Keep the complete station inside the grant zone,
        # then search every remaining odd centerline deterministically.
        minimum_x = math.ceil(float(zone["left_top_x"]) + 28)
        maximum_x = math.floor(float(zone["right_bottom_x"]) - 28)
        available = [value for value in range(minimum_x, maximum_x + 1) if value % 2]
        preferred_x = patch_x if preferred_x is None else preferred_x
        outward = 1 if preferred_x >= patch_x else -1
        preferred_offsets = (
            0,
            *(value for distance in range(4, 133, 4)
              for value in (outward * distance, -outward * distance)),
        )
        preferred = [
            _odd_nearest(preferred_x + offset)
            for offset in preferred_offsets
        ]
        if secondary_x is not None:
            preferred.extend(
                _odd_nearest(secondary_x + offset)
                for offset in preferred_offsets
            )
        fallback = sorted(
            available,
            key=lambda value: (
                abs(value - preferred_x),
                abs(value - patch_x),
                value > preferred_x,
                value,
            ),
        )
        return tuple(
            dict.fromkeys(
                value
                for value in (*preferred, *fallback)
                if minimum_x <= value <= maximum_x
            )
        )

    @staticmethod
    def _line_is_clear(
        line_x: int,
        loading_y: int,
        unloading_y: int,
        blocked: set[tuple[int, int]],
        zone: dict[str, Any],
    ) -> bool:
        def area_is_clear(
            minimum_x: int,
            maximum_x: int,
            minimum_y: int,
            maximum_y: int,
        ) -> bool:
            return not any(
                (x, y) in blocked
                for x in range(minimum_x, maximum_x + 1)
                for y in range(minimum_y, maximum_y + 1)
            )

        for y in range(loading_y - 6, unloading_y + 7):
            position = Position(line_x, y)
            if not _position_in_zone(position, zone):
                return False
            if any((x, y) in blocked for x in range(line_x - 1, line_x + 2)):
                return False
        station_areas = (
            (line_x + 1, line_x + 3, loading_y - 1, loading_y + 1),
            (line_x - 28, line_x + 28, loading_y + 5, loading_y + 35),
            (line_x - 3, line_x - 1, unloading_y - 1, unloading_y + 1),
            (line_x - 4, line_x + 4, unloading_y - 34, unloading_y - 7),
        )
        for minimum_x, maximum_x, minimum_y, maximum_y in station_areas:
            corners = (
                Position(minimum_x, minimum_y),
                Position(maximum_x, minimum_y),
                Position(minimum_x, maximum_y),
                Position(maximum_x, maximum_y),
            )
            if not all(_position_in_zone(position, zone) for position in corners):
                return False
            if not area_is_clear(
                minimum_x,
                maximum_x,
                minimum_y,
                maximum_y,
            ):
                return False
        return True

    @staticmethod
    def _service_routing_reservation(
        service: RailServiceGeometry,
    ) -> set[tuple[int, int]]:
        areas = (
            (
                service.line_x - 2,
                service.line_x + 2,
                service.loading_stop_y - 6,
                service.unloading_stop_y + 6,
            ),
            (
                service.line_x - 18,
                service.line_x + 18,
                service.loading_stop_y + 5,
                service.loading_stop_y + 35,
            ),
            (
                service.line_x - 4,
                service.line_x + 4,
                service.unloading_stop_y - 34,
                service.unloading_stop_y + 3,
            ),
        )
        return {
            (x, y)
            for minimum_x, maximum_x, minimum_y, maximum_y in areas
            for x in range(minimum_x, maximum_x + 1)
            for y in range(minimum_y, maximum_y + 1)
        }

    def _select_drills(
        self,
        service: RailServiceGeometry,
        context: dict[str, Any],
        blocked: set[tuple[int, int]],
    ) -> list[Position]:
        required = math.ceil(
            service.target_rate
            * self.mining_capacity_headroom
            / self._rate_per_drill(service.item)
        )
        samples = [
            Position.from_dict(value.get("position"))
            for value in context.get("resource_samples_by_name", {}).get(
                service.item,
                [],
            )
            if bool(
                value.get("placeable_entities", {}).get(
                    "electric-mining-drill",
                    True,
                )
            )
            if (
                service.item not in self._selected_patches
                or self._position_in_patch(
                    Position.from_dict(value.get("position")),
                    self._selected_patches[service.item],
                )
            )
        ]
        candidates = sorted(
            {
                Position(
                    math.floor(position.x) + 0.5,
                    math.floor(position.y) + 0.5,
                )
                for position in samples
            },
            key=lambda position: (
                -position.y,
                abs(position.x - service.line_x),
                position.x,
            ),
        )
        selected: list[Position] = []
        for candidate in candidates:
            footprint = _box_tiles(candidate, 1)
            if footprint & blocked:
                continue
            if any(
                max(
                    abs(candidate.x - prior.x),
                    abs(candidate.y - prior.y),
                )
                < 5
                for prior in selected
            ):
                continue
            selected.append(candidate)
            if len(selected) >= required:
                return selected
        raise RailPlanningError(
            f"surveyed {service.item} patch cannot fit {required} "
            "non-overlapping electric mining drills"
        )

    def _rate_per_drill(self, item: str) -> float:
        drill = self.catalog.entities.get("electric-mining-drill")
        mining_speed = (
            drill.mining_speed if drill is not None and drill.mining_speed > 0 else 0.5
        )
        resource = self.catalog.resources.get(item)
        if resource is None:
            return 30.0
        amount = sum(
            product.amount * product.probability
            for product in resource.products
            if product.type == "item" and product.name == item
        )
        return (
            mining_speed
            / resource.mining_time
            * max(1.0, amount)
            * 60
            * (1.0 + self._mining_productivity_bonus)
        )

    def _add_power_network(
        self,
        services: tuple[RailServiceGeometry, ...],
        actions: list[PlanAction],
        previews: list[dict[str, Any]],
        required: Counter[str],
        planned_tiles: set[tuple[int, int]],
        blocked: set[tuple[int, int]],
        pole_name: str,
        power_targets: list[tuple[str, Position]],
    ) -> None:
        context = self.snapshot.site_context or {}
        pole_spec = self.catalog.entities.get(pole_name)
        wire_distance = max(
            4.0,
            (pole_spec.max_wire_distance if pole_spec else 9.0) - 0.5,
        )
        existing = [
            Position.from_dict(value.get("position"))
            for value in context.get("power_poles", [])
        ]
        network = list(existing)
        target_tiles = {_tile(value[1]) for value in power_targets}
        occupied = (blocked | planned_tiles) - target_tiles
        targets = list(power_targets)

        built: dict[tuple[int, int], str] = {}

        def add_pole(
            position: Position,
            block_id: str,
            dependency: str = "",
        ) -> str:
            tile = _tile(position)
            existing_action = built.get(tile)
            if existing_action:
                return existing_action
            action_id = f"rail-build-{len(actions):05d}-{pole_name}"
            item = self._placement_item(pole_name)
            actions.append(
                PlanAction(
                    action_id,
                    "build",
                    "Build electric pole for the rail outpost.",
                    {
                        "entity": pole_name,
                        "item": item,
                        "position": position.to_dict(),
                        "direction": Direction.NORTH,
                        "owner_player": self.mission.spec.owner_player,
                        "block_id": block_id,
                    },
                    depends_on=(dependency,) if dependency else (),
                    idempotency_key=(
                        f"{self.mission.spec.id}:{self.stage.id}:{action_id}"
                    ),
                )
            )
            previews.append(
                {
                    "name": pole_name,
                    "position": position.to_dict(),
                    "direction": Direction.NORTH,
                    "role": "rail-power",
                    "block_id": block_id,
                }
            )
            required[item] += 1
            built[tile] = action_id
            planned_tiles.add(tile)
            occupied.add(tile)
            network.append(position)
            return action_id

        path_points = [*network, *(value[1] for value in targets)]
        bounds = (
            math.floor(min(point.x for point in path_points)) - 32,
            math.floor(min(point.y for point in path_points)) - 32,
            math.ceil(max(point.x for point in path_points)) + 32,
            math.ceil(max(point.y for point in path_points)) + 32,
        )
        for block_id, target in sorted(
            targets,
            key=lambda value: (
                value[1].y,
                value[1].x,
                value[0],
            ),
        ):
            if any(_tile(point) == _tile(target) for point in network):
                continue
            source = min(
                network,
                key=lambda point: (
                    _distance_squared(point, target),
                    point.y,
                    point.x,
                ),
            )
            path = _bounded_wire_path(
                source,
                target,
                occupied,
                wire_distance,
                bounds,
            )
            if not path:
                raise RailPlanningError(
                    "no collision-free power wire path reaches "
                    f"{target.x:g},{target.y:g}"
                )
            previous = built.get(_tile(source), "")
            for path_point in path[1:]:
                chosen = Position(
                    math.floor(path_point.x) + 0.5,
                    math.floor(path_point.y) + 0.5,
                )
                previous = add_pole(chosen, block_id, previous)

    def _placement_item(self, entity: str) -> str:
        specification = self.catalog.entities.get(entity)
        return specification.item if specification else entity

    def _mission_zone(self, surface: str) -> dict[str, Any]:
        for value in self.mission.envelope.expansion_zones:
            if str(value.get("surface", "")) == surface:
                return dict(value.get("area") or value)
        raise RailPlanningError("mission has no approved rail expansion zone")

    @staticmethod
    def _surveyed_zone(
        zone: dict[str, Any],
        context: dict[str, Any],
    ) -> dict[str, Any]:
        center_data = context.get("center")
        radius = float(context.get("radius", 0) or 0)
        if not isinstance(center_data, dict) or radius <= 0:
            return zone
        center = Position.from_dict(center_data)
        surveyed = {
            **zone,
            "left_top_x": max(
                float(zone["left_top_x"]),
                center.x - radius + 1,
            ),
            "left_top_y": max(
                float(zone["left_top_y"]),
                center.y - radius + 1,
            ),
            "right_bottom_x": min(
                float(zone["right_bottom_x"]),
                center.x + radius - 1,
            ),
            "right_bottom_y": min(
                float(zone["right_bottom_y"]),
                center.y + radius - 1,
            ),
        }
        if (
            surveyed["right_bottom_x"] <= surveyed["left_top_x"]
            or surveyed["right_bottom_y"] <= surveyed["left_top_y"]
        ):
            raise RailPlanningError(
                "rail mission zone does not overlap the bounded site survey"
            )
        return surveyed

    @staticmethod
    def _require_positions_in_zone(
        previews: Iterable[dict[str, Any]],
        zone: dict[str, Any],
    ) -> None:
        outside = [
            Position.from_dict(value.get("position"))
            for value in previews
            if not _position_in_zone(
                Position.from_dict(value.get("position")),
                zone,
            )
        ]
        if outside:
            first = outside[0]
            raise RailPlanningError(
                f"compiled rail geometry leaves the approved zone at "
                f"{first.x:g},{first.y:g}"
            )

    @staticmethod
    def _chest_name(capabilities: CapabilitySnapshot) -> str:
        return next(
            (
                value
                for value in ("steel-chest", "iron-chest", "wooden-chest")
                if value in capabilities.entities
            ),
            "",
        )

    @staticmethod
    def _pole_name(capabilities: CapabilitySnapshot) -> str:
        return next(
            (
                value
                for value in (
                    "substation",
                    "medium-electric-pole",
                    "small-electric-pole",
                )
                if value in capabilities.entities
            ),
            "",
        )


def _odd_nearest(value: float) -> int:
    candidate = int(round(value))
    return candidate if candidate % 2 else candidate + 1


def _odd_at_or_after(value: float) -> int:
    candidate = math.ceil(value)
    return candidate if candidate % 2 else candidate + 1


def _tile(position: Position) -> tuple[int, int]:
    return math.floor(position.x), math.floor(position.y)


def _box_tiles(position: Position, radius: int) -> set[tuple[int, int]]:
    center_x, center_y = _tile(position)
    return {
        (x, y)
        for x in range(center_x - radius, center_x + radius + 1)
        for y in range(center_y - radius, center_y + radius + 1)
    }


def _reserve_box(
    occupied: set[tuple[int, int]],
    position: Position,
    radius: int,
) -> None:
    occupied.update(_box_tiles(position, radius))


def _reserve_point(
    occupied: set[tuple[int, int]],
    position: Position,
) -> None:
    occupied.add(_tile(position))


def _direction_between(left: Position, right: Position) -> int:
    left_tile = _tile(left)
    right_tile = _tile(right)
    if right_tile[0] > left_tile[0]:
        return Direction.EAST
    if right_tile[0] < left_tile[0]:
        return Direction.WEST
    if right_tile[1] > left_tile[1]:
        return Direction.SOUTH
    return Direction.NORTH


def _belt_network_ingress_candidates(
    network: dict[tuple[int, int], int],
    blocked: set[tuple[int, int]],
    start: Position,
    *,
    non_ingress: set[tuple[int, int]] | None = None,
) -> tuple[tuple[tuple[int, int], tuple[int, int]], ...]:
    vectors = (
        (0, -1),
        (1, 0),
        (0, 1),
        (-1, 0),
    )
    direction_vectors = {
        int(Direction.NORTH): (0, -1),
        int(Direction.EAST): (1, 0),
        int(Direction.SOUTH): (0, 1),
        int(Direction.WEST): (-1, 0),
    }
    start_tile = _tile(start)
    excluded_goals = non_ingress or set()
    candidates: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    for goal, direction in network.items():
        if goal in excluded_goals:
            continue
        outgoing = direction_vectors[int(direction)]
        forbidden = (goal[0] + outgoing[0], goal[1] + outgoing[1])
        for dx, dy in vectors:
            predecessor = (goal[0] + dx, goal[1] + dy)
            if predecessor == forbidden or predecessor in network:
                continue
            if predecessor in blocked and predecessor != start_tile:
                continue
            candidates.add((predecessor, goal))
    return tuple(
        sorted(
            candidates,
            key=lambda value: (
                abs(value[0][0] - start_tile[0])
                + abs(value[0][1] - start_tile[1]),
                value[0][1],
                value[0][0],
                value[1][1],
                value[1][0],
            ),
        )
    )


def _bounded_path_to_belt_network(
    start: Position,
    network: dict[tuple[int, int], int],
    blocked: set[tuple[int, int]],
    max_length: int,
    *,
    non_ingress: set[tuple[int, int]] | None = None,
) -> list[Position]:
    start_tile = _tile(start)
    if start_tile in network:
        return [Position(*start_tile)]
    candidates = _belt_network_ingress_candidates(
        network,
        blocked,
        start,
        non_ingress=non_ingress,
    )
    if not candidates:
        return []
    goals = {predecessor for predecessor, _ in candidates}
    path = _bounded_path_to_any(start, goals, blocked, max_length - 1)
    if not path:
        return []
    predecessor = _tile(path[-1])
    goal = next(
        goal
        for candidate, goal in candidates
        if candidate == predecessor
    )
    return [*path, Position(*goal)]


def _bounded_underground_path_to_belt_network(
    start: Position,
    network: dict[tuple[int, int], int],
    blocked: set[tuple[int, int]],
    max_length: int,
    *,
    max_span: int,
    tunnel_occupancy: set[tuple[int, int, int]],
    endpoint_occupancy: set[tuple[int, int, int]],
    maximum_candidates: int = 512,
    non_ingress: set[tuple[int, int]] | None = None,
):
    candidates = _belt_network_ingress_candidates(
        network,
        blocked,
        start,
        non_ingress=non_ingress,
    )[:maximum_candidates]
    goals_by_predecessor: dict[
        tuple[int, int],
        list[tuple[int, int]],
    ] = {}
    for predecessor, goal in candidates:
        goals_by_predecessor.setdefault(predecessor, []).append(goal)
    available = set(goals_by_predecessor)
    for _ in range(8):
        route = _bounded_path_with_underground_to_any(
            start,
            available,
            blocked - available,
            max_length - 1,
            max_span=max_span,
            tunnel_occupancy=tunnel_occupancy,
            endpoint_occupancy=endpoint_occupancy,
        )
        if route is None or not route.steps:
            return None
        predecessor = _tile(route.steps[-1].position)
        final_step = route.steps[-1]
        compatible = []
        for goal in goals_by_predecessor[predecessor]:
            ingress_direction = _direction_between(
                final_step.position,
                Position(*goal),
            )
            if (
                final_step.entity != "underground-belt"
                or final_step.direction == ingress_direction
            ):
                compatible.append((goal, ingress_direction))
        if not compatible:
            available.discard(predecessor)
            if not available:
                return None
            continue
        goal, ingress_direction = compatible[0]
        return type(route)(
            (
                *route.steps[:-1],
                replace(final_step, direction=ingress_direction),
                BeltRouteStep(Position(*goal)),
            )
        )
    return None


def _foreign_belt_egress_tiles(
    context: dict[str, Any],
) -> set[tuple[int, int]]:
    vectors = {
        int(Direction.NORTH): (0, -1),
        int(Direction.EAST): (1, 0),
        int(Direction.SOUTH): (0, 1),
        int(Direction.WEST): (-1, 0),
    }
    result: set[tuple[int, int]] = set()
    for blocker in context.get("blockers", []):
        entity_type = str(blocker.get("type", ""))
        if entity_type not in {
            "transport-belt",
            "underground-belt",
            "splitter",
        }:
            continue
        tile = _tile(Position.from_dict(blocker.get("position")))
        vector = vectors.get(int(blocker.get("direction", Direction.NORTH)))
        if vector is not None:
            result.add((tile[0] + vector[0], tile[1] + vector[1]))
        if entity_type == "splitter":
            result.update(
                {
                    (tile[0] + dx, tile[1] + dy)
                    for dx in range(-2, 3)
                    for dy in range(-2, 3)
                }
            )
    return result


def _existing_underground_interference(
    context: dict[str, Any],
    *,
    max_span: int,
) -> set[tuple[int, int, int]]:
    result: set[tuple[int, int, int]] = set()
    for blocker in context.get("blockers", []):
        if str(blocker.get("type", "")) != "underground-belt":
            continue
        tile = _tile(Position.from_dict(blocker.get("position")))
        direction = int(blocker.get("direction", Direction.NORTH))
        axis = 0 if direction in {int(Direction.EAST), int(Direction.WEST)} else 1
        for offset in range(-max_span, max_span + 1):
            if axis == 0:
                result.add((tile[0] + offset, tile[1], axis))
            else:
                result.add((tile[0], tile[1] + offset, axis))
    return result


def _rail_underground_occupancy(
    steps: Iterable[BeltRouteStep],
    *,
    max_span: int = 5,
) -> set[tuple[int, int, int]]:
    values = tuple(steps)
    return _underground_tunnel_occupancy(
        values
    ) | _rail_underground_endpoint_occupancy(values, max_span=max_span)


def _rail_underground_endpoint_occupancy(
    steps: Iterable[BeltRouteStep],
    *,
    max_span: int = 5,
) -> set[tuple[int, int, int]]:
    result: set[tuple[int, int, int]] = set()
    for step in steps:
        if step.entity != "underground-belt":
            continue
        tile = _tile(step.position)
        direction = int(
            step.direction
            if step.direction is not None
            else Direction.NORTH
        )
        axis = 0 if direction in {int(Direction.EAST), int(Direction.WEST)} else 1
        for offset in range(-max_span, max_span + 1):
            if axis == 0:
                result.add((tile[0] + offset, tile[1], axis))
            else:
                result.add((tile[0], tile[1] + offset, axis))
    return result


def _validate_underground_endpoint_clearance(
    actions: Iterable[PlanAction],
    *,
    max_span: int,
) -> None:
    endpoints = []
    for action in actions:
        if (
            action.type != "build"
            or action.payload.get("entity") != "underground-belt"
        ):
            continue
        direction = int(action.payload.get("direction", Direction.NORTH))
        axis = (
            0
            if direction in {int(Direction.EAST), int(Direction.WEST)}
            else 1
        )
        endpoints.append(
            (
                action.id,
                _tile(Position.from_dict(action.payload.get("position"))),
                direction,
                str(action.payload.get("belt_to_ground_type", "")),
                axis,
            )
        )

    def aligned(
        left: tuple[str, tuple[int, int], int, str, int],
        right: tuple[str, tuple[int, int], int, str, int],
    ) -> bool:
        if left[4] != right[4]:
            return False
        axis = left[4]
        return left[1][1 - axis] == right[1][1 - axis]

    def separation(
        left: tuple[str, tuple[int, int], int, str, int],
        right: tuple[str, tuple[int, int], int, str, int],
    ) -> int:
        return abs(left[1][left[4]] - right[1][left[4]])

    direction_vectors = {
        int(Direction.NORTH): (0, -1),
        int(Direction.EAST): (1, 0),
        int(Direction.SOUTH): (0, 1),
        int(Direction.WEST): (-1, 0),
    }

    def compatible_pair(
        left: tuple[str, tuple[int, int], int, str, int],
        right: tuple[str, tuple[int, int], int, str, int],
    ) -> bool:
        if (
            left[2] != right[2]
            or {left[3], right[3]} != {"input", "output"}
            or not aligned(left, right)
        ):
            return False
        entrance = left if left[3] == "input" else right
        exit_endpoint = right if entrance is left else left
        vector = direction_vectors[entrance[2]]
        distance = separation(entrance, exit_endpoint)
        return (
            2 <= distance <= max_span
            and exit_endpoint[1][0] - entrance[1][0]
            == vector[0] * distance
            and exit_endpoint[1][1] - entrance[1][1]
            == vector[1] * distance
        )

    partners: dict[str, str] = {}
    for endpoint in endpoints:
        compatible = [
            other
            for other in endpoints
            if other[0] != endpoint[0]
            and compatible_pair(endpoint, other)
        ]
        if len(compatible) != 1:
            raise RailPlanningError(
                f"underground endpoint {endpoint[0]} has "
                f"{len(compatible)} deterministic partners"
            )
        partners[endpoint[0]] = compatible[0][0]

    for index, endpoint in enumerate(endpoints):
        for other in endpoints[index + 1 :]:
            if (
                not aligned(endpoint, other)
                or separation(endpoint, other) > max_span
                or endpoint[2] == other[2]
            ):
                continue
            if (
                partners.get(endpoint[0]) == other[0]
                and partners.get(other[0]) == endpoint[0]
            ):
                continue
            raise RailPlanningError(
                "underground endpoint auto-pairing clearance conflict "
                f"between {endpoint[0]} and {other[0]}"
            )


def _distance_squared(left: Position, right: Position) -> float:
    return (left.x - right.x) ** 2 + (left.y - right.y) ** 2


def _validate_underground_side_ingress(
    actions: Iterable[PlanAction],
) -> None:
    belts: dict[tuple[int, int], PlanAction] = {}
    for action in actions:
        if action.type == "build" and action.payload.get("entity") in {
            "transport-belt",
            "underground-belt",
        }:
            belts[_tile(Position.from_dict(action.payload.get("position")))] = action
    vectors = {
        int(Direction.NORTH): (0, -1),
        int(Direction.EAST): (1, 0),
        int(Direction.SOUTH): (0, 1),
        int(Direction.WEST): (-1, 0),
    }
    for tile, source in belts.items():
        if (
            source.payload.get("entity") == "underground-belt"
            and source.payload.get("belt_to_ground_type") == "input"
        ):
            continue
        source_direction = int(
            source.payload.get("direction", Direction.NORTH)
        )
        vector = vectors[source_direction]
        target = belts.get((tile[0] + vector[0], tile[1] + vector[1]))
        if (
            target is not None
            and target.payload.get("entity") == "underground-belt"
            and int(target.payload.get("direction", Direction.NORTH))
            != source_direction
        ):
            raise RailPlanningError(
                "belt side-loads an underground endpoint between "
                f"{source.id} and {target.id}"
            )


def _route_is_simple_and_new(
    steps: tuple[BeltRouteStep, ...],
    planned_belts: set[tuple[int, int]],
) -> bool:
    tiles = tuple(_tile(step.position) for step in steps)
    return (
        len(tiles) == len(set(tiles))
        and not (set(tiles[:-1]) & planned_belts)
    )


def _validate_unique_build_tiles(actions: Iterable[PlanAction]) -> None:
    occupied: dict[tuple[int, int], str] = {}
    rolling_stock = {
        "artillery-wagon",
        "cargo-wagon",
        "fluid-wagon",
        "locomotive",
    }
    for action in actions:
        if action.type != "build":
            continue
        entity = str(action.payload.get("entity", ""))
        position = Position.from_dict(action.payload.get("position"))
        tile = _tile(position)
        existing = occupied.get(tile)
        if existing is None:
            occupied[tile] = entity
            continue
        if (
            existing == "straight-rail"
            and entity in rolling_stock
        ) or (
            entity == "straight-rail"
            and existing in rolling_stock
        ):
            continue
        raise RailPlanningError(
            f"planned collision between {existing} and {entity} at "
            f"{position.x:g},{position.y:g}"
        )


def _bind_train_activation_dependencies(
    actions: list[PlanAction],
) -> None:
    configurations = [
        (index, action)
        for index, action in enumerate(actions)
        if action.type == "configure_train"
    ]
    for index, configuration in configurations:
        block_id = str(configuration.payload.get("block_id", ""))
        block_actions = [
            action
            for action in actions
            if action.id != configuration.id
            and str(action.payload.get("block_id", "")) == block_id
        ]
        block_ids = {action.id for action in block_actions}
        upstream_ids = {
            dependency
            for action in block_actions
            for dependency in action.depends_on
            if dependency in block_ids
        }
        terminal_ids = tuple(
            action.id for action in block_actions if action.id not in upstream_ids
        )
        actions[index] = replace(
            configuration,
            depends_on=tuple(
                dict.fromkeys(
                    (
                        *configuration.depends_on,
                        *terminal_ids,
                    )
                )
            ),
        )


def _bind_rolling_stock_activation_dependencies(
    actions: list[PlanAction],
) -> None:
    rolling_stock = {
        "artillery-wagon",
        "cargo-wagon",
        "fluid-wagon",
        "locomotive",
    }
    block_ids = sorted(
        {
            str(action.payload.get("block_id", ""))
            for action in actions
            if action.type == "build"
            and action.payload.get("entity") in rolling_stock
        }
    )
    for block_id in block_ids:
        rolling_indexes = [
            index
            for index, action in enumerate(actions)
            if action.type == "build"
            and str(action.payload.get("block_id", "")) == block_id
            and action.payload.get("entity") in rolling_stock
        ]
        static_actions = [
            action
            for action in actions
            if action.type == "build"
            and str(action.payload.get("block_id", "")) == block_id
            and action.payload.get("entity") not in rolling_stock
        ]
        static_ids = {action.id for action in static_actions}
        upstream_ids = {
            dependency
            for action in static_actions
            for dependency in action.depends_on
            if dependency in static_ids
        }
        terminal_ids = tuple(
            action.id
            for action in static_actions
            if action.id not in upstream_ids
        )
        for index in rolling_indexes:
            action = actions[index]
            actions[index] = replace(
                action,
                depends_on=tuple(
                    dict.fromkeys((*action.depends_on, *terminal_ids))
                ),
            )


def _position_in_zone(position: Position, zone: dict[str, Any]) -> bool:
    return float(zone["left_top_x"]) <= position.x <= float(
        zone["right_bottom_x"]
    ) and float(zone["left_top_y"]) <= position.y <= float(zone["right_bottom_y"])


def _site_blocked_tiles(context: dict[str, Any]) -> set[tuple[int, int]]:
    blocked: set[tuple[int, int]] = set()
    for value in (*context.get("blockers", []), *context.get("power_poles", [])):
        position = Position.from_dict(value.get("position"))
        box = value.get("bounding_box") or {}
        left = box.get("left_top") or box.get("left-top")
        right = box.get("right_bottom") or box.get("right-bottom")
        if not isinstance(left, dict) or not isinstance(right, dict):
            blocked.add(_tile(position))
            continue
        blocked.update(
            (x, y)
            for x in range(
                math.floor(float(left.get("x", position.x))),
                math.ceil(float(right.get("x", position.x))),
            )
            for y in range(
                math.floor(float(left.get("y", position.y))),
                math.ceil(float(right.get("y", position.y))),
            )
        )
    return blocked


def _water_tiles(context: dict[str, Any]) -> set[tuple[int, int]]:
    rows = context.get("water_rows") or []
    if rows and not context.get("water_coverage_complete", False):
        raise RailPlanningError(
            "bounded water coverage was truncated; inspect a smaller rail zone"
        )
    return {
        (x, math.floor(float(row.get("y", 0))))
        for row in rows
        for x in range(
            math.floor(float(row.get("start_x", 0))),
            math.floor(float(row.get("end_x", -1))) + 1,
        )
    }


def _preview_area(previews: Iterable[dict[str, Any]]) -> float:
    positions = [
        Position.from_dict(value.get("position"))
        for value in previews
        if value.get("position")
    ]
    if not positions:
        return 0.0
    return (
        max(value.x for value in positions) - min(value.x for value in positions) + 1
    ) * (max(value.y for value in positions) - min(value.y for value in positions) + 1)
