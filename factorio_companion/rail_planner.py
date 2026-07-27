from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, Iterable

from .copilot_models import (
    CapabilitySnapshot,
    GoalSpec,
    MissionStage,
    MissionState,
    PlanAction,
    PlanRevision,
    PlanSketch,
    RiskAssessment,
    RiskLevel,
    StrategyCandidate,
    VerificationSpec,
)
from .models import Direction, Position, WorldSnapshot
from .procedural_planner import (
    PrototypeCatalog,
    _bounded_path_to_any,
    _bounded_wire_path,
    _make_work_packages,
)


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
    required_entities = (
        "cargo-wagon",
        "electric-mining-drill",
        "fast-inserter",
        "locomotive",
        "straight-rail",
        "train-stop",
        "transport-belt",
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
                rate
                * self.mining_capacity_headroom
                / self._rate_per_drill(item)
            )
            if len(samples.get(item, [])) < required:
                reasons.append(
                    f"bounded survey has only {len(samples.get(item, []))} "
                    f"{item} samples for {required} drills"
                )
        if not context.get("power_poles"):
            reasons.append("rail outpost has no existing same-force power anchor")
        if not self._resource_patches():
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
        expected = {
            str(value.get("id", ""))
            for value in contracts.get("services", [])
        }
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
        patches = self._resource_patches()
        owner = next(
            (
                value
                for value in self.snapshot.players
                if value.index == self.mission.spec.owner_player
            ),
            self.snapshot.players[0] if self.snapshot.players else None,
        )
        center = owner.position if owner is not None else Position(0, 0)
        zone = self._mission_zone(sketch.surfaces[0])
        blocked_world = _site_blocked_tiles(context)
        water = _water_tiles(context)
        services = self._service_geometries(
            rates,
            patches,
            center,
            zone,
            blocked_world | water,
        )

        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        planned_tiles: set[tuple[int, int]] = set()
        planned_belts: set[tuple[int, int]] = set()
        service_contracts: list[dict[str, Any]] = []
        drill_contracts: list[dict[str, float]] = []
        endpoint_contracts: list[dict[str, Any]] = []
        power_targets: list[tuple[str, Position]] = []
        power_target_tiles: set[tuple[int, int]] = set()
        pole_spec = self.catalog.entities.get(pole_name)
        pole_supply_radius = max(
            2.5,
            pole_spec.supply_area_distance
            if pole_spec is not None
            else 3.5,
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

        rail_action_by_service_tile: dict[
            str, dict[tuple[int, int], str]
        ] = {}
        for service in services:
            block_id = service.service_id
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
            loading_cargo_centers = (
                loading_cargo,
                loading_cargo + 7,
            )
            train_positions = (
                (
                    "locomotive",
                    Position(service.line_x, loading_cargo - 7),
                    Direction.NORTH,
                ),
                (
                    "cargo-wagon",
                    Position(service.line_x, loading_cargo),
                    Direction.NORTH,
                ),
                (
                    "cargo-wagon",
                    Position(service.line_x, loading_cargo + 7),
                    Direction.NORTH,
                ),
                (
                    "locomotive",
                    Position(service.line_x, loading_cargo + 14),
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
            for cargo_index, cargo_y in enumerate(loading_cargo_centers):
                for side in (-1, 1):
                    feeder_x = service.line_x + side * 4.5
                    feeder_positions = [
                        Position(feeder_x, cargo_y + offset)
                        for offset in (
                            -3.5,
                            -2.5,
                            -1.5,
                            -0.5,
                            0.5,
                            1.5,
                            2.5,
                        )
                    ]
                    feeder_actions: dict[tuple[int, int], str] = {}
                    previous_belt = ""
                    for index, position in enumerate(feeder_positions):
                        direction = (
                            Direction.SOUTH
                            if cargo_index == 0
                            else Direction.NORTH
                        )
                        terminal_index = (
                            len(feeder_positions) - 1
                            if cargo_index == 0
                            else 0
                        )
                        if index == terminal_index:
                            direction = (
                                Direction.EAST
                                if side < 0
                                else Direction.WEST
                            )
                        action_id = add_build(
                            "transport-belt",
                            position,
                            direction,
                            f"{service.item}:loading-feeder",
                            block_id,
                            depends_on=(
                                (previous_belt,) if previous_belt else ()
                            ),
                            extra={"material_item": service.item},
                        )
                        feeder_actions[_tile(position)] = action_id
                        previous_belt = action_id
                        planned_belts.add(_tile(position))
                    entry_position = feeder_positions[
                        0 if cargo_index == 0 else -1
                    ]
                    approach_previous = feeder_actions[
                        _tile(entry_position)
                    ]
                    approach_length = 4 if cargo_index == 0 else 12
                    for distance in range(1, approach_length + 1):
                        approach_position = Position(
                            entry_position.x + side * distance,
                            entry_position.y,
                        )
                        approach_previous = add_build(
                            "transport-belt",
                            approach_position,
                            (
                                Direction.EAST
                                if side < 0
                                else Direction.WEST
                            ),
                            f"{service.item}:loading-approach",
                            block_id,
                            depends_on=(approach_previous,),
                            extra={"material_item": service.item},
                        )
                        planned_belts.add(_tile(approach_position))
                    entry_position = approach_position
                    loader_targets.append(entry_position)
                    for offset in (
                        -2.5,
                        -1.5,
                        -0.5,
                        0.5,
                        1.5,
                        2.5,
                    ):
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
                            (
                                Direction.WEST
                                if side < 0
                                else Direction.EAST
                            ),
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
                            (
                                Direction.WEST
                                if side < 0
                                else Direction.EAST
                            ),
                            f"{service.item}:loading-buffer-to-wagon",
                            block_id,
                            depends_on=(chest_action, *train_actions),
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
                blocked_world | planned_tiles | planned_belts | water,
            )
            for drill in selected_drills:
                _reserve_box(planned_tiles, drill, 1)
            station_power_tiles = {
                _tile(
                    Position(
                        service.line_x + side * 2.5,
                        cargo_y + offset_y,
                    )
                )
                for cargo_y in (
                    *loading_cargo_centers,
                    service.unloading_cargo_y,
                    service.unloading_cargo_y - 7,
                )
                for side in (-1, 1)
                for offset_y in (-3.5, 3.5)
            }
            for x, y in sorted(
                station_power_tiles,
                key=lambda tile: (tile[1], tile[0]),
            ):
                reserve_power_target(
                    block_id,
                    Position(x + 0.5, y + 0.5),
                    0,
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
                drill_outputs = {
                    _tile(drill.offset(dx, dy))
                    for dx, dy in (
                        (0, 2),
                        (2, 0),
                        (-2, 0),
                        (0, -2),
                    )
                }
                reserve_power_target(
                    block_id,
                    drill,
                    pole_supply_radius,
                    excluded=drill_outputs,
                )
            routing_targets = (
                loader_targets[2],
                loader_targets[0],
                loader_targets[1],
                loader_targets[3],
            )
            drills_by_x = sorted(
                selected_drills,
                key=lambda position: (position.x, -position.y),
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
                    group_start
                    + group_size
                    + (1 if index < larger_groups else 0)
                )
                spatial_groups.append(drills_by_x[group_start:group_end])
                group_start = group_end
            drill_groups = (
                spatial_groups[0],
                spatial_groups[1],
                spatial_groups[2],
                spatial_groups[3],
            )
            ordered_drill_groups = tuple(
                sorted(
                    drills,
                    key=lambda drill: (
                        -(
                            abs(drill.x - target.x)
                            + abs(drill.y - target.y)
                        ),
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
                {_tile(target)} for target in routing_targets
            ]
            for drill_index in range(
                1,
                max(len(drills) for drills in ordered_drill_groups) + 1,
            ):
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
                ):
                    if drill_index > len(ordered_drills):
                        continue
                    drill = ordered_drills[drill_index - 1]
                    route_candidates: list[
                        tuple[int, int, Position, int, list[Position]]
                    ] = []
                    for option_index, (direction, offset) in enumerate(
                        (
                            (Direction.SOUTH, (0, 2)),
                            (Direction.EAST, (2, 0)),
                            (Direction.WEST, (-2, 0)),
                            (Direction.NORTH, (0, -2)),
                        )
                    ):
                        output = drill.offset(*offset)
                        output_tile = _tile(output)
                        if output_tile in (
                            blocked_world
                            | planned_tiles
                            | planned_belts
                            | water
                        ):
                            continue
                        route = _bounded_path_to_any(
                            output,
                            network,
                            (
                                blocked_world
                                | planned_tiles
                                | planned_belts
                                | water
                                | network
                            )
                            - {output_tile},
                            8192,
                        )
                        if route:
                            route_candidates.append(
                                (
                                    len(route),
                                    option_index,
                                    output,
                                    direction,
                                    route,
                                )
                            )
                    if not route_candidates:
                        raise RailPlanningError(
                            f"could not route {service.item} drill "
                            f"{drill_index} to loading feeder {group_index}"
                        )
                    _, _, _, direction, route = min(route_candidates)
                    drill_action = add_build(
                        "electric-mining-drill",
                        drill,
                        direction,
                        f"{service.item}:mine",
                        block_id,
                    )
                    drill_contracts.append(drill.to_dict())
                    previous_belt = drill_action
                    for route_index, (current, following) in enumerate(
                        zip(route, route[1:]),
                        start=1,
                    ):
                        current_position = Position(
                            math.floor(current.x) + 0.5,
                            math.floor(current.y) + 0.5,
                        )
                        action_id = add_build(
                            "transport-belt",
                            current_position,
                            _direction_between(current, following),
                            f"{service.item}:mine-to-loader",
                            block_id,
                            depends_on=(previous_belt,),
                            extra={
                                "material_item": service.item,
                                "flow_id": (
                                    f"{service.service_id}-feeder-"
                                    f"{group_index}"
                                ),
                            },
                        )
                        previous_belt = action_id
                        planned_belts.add(_tile(current_position))
                        network.add(_tile(current_position))

            unloading_cargo = service.unloading_cargo_y
            unloading_cargo_centers = (
                unloading_cargo,
                unloading_cargo - 7,
            )
            endpoint_count = len(unloading_cargo_centers) * 8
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
                            depends_on=(chest_action, *train_actions),
                            extra={
                                "rail_service_id": service.service_id,
                                "rail_station_transfer": True,
                            },
                        )
                        endpoint_id = (
                            f"{self.mission.spec.id}-{self.stage.id}-"
                            f"{service.item}-output-wagon-{cargo_index}-"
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
                                "rate_per_minute": (
                                    service.target_rate / endpoint_count
                                ),
                            },
                            (chest_action,),
                        )
                        endpoint_contracts.append(
                            {
                                "endpoint_id": endpoint_id,
                                "item": service.item,
                                "rate_per_minute": (
                                    service.target_rate / endpoint_count
                                ),
                                "position": chest_position.to_dict(),
                            }
                        )
                        _reserve_point(planned_tiles, chest_position)
                        _reserve_point(planned_tiles, inserter_position)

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
                    "expected_cargo_wagons": 2,
                    "inactivity_ticks": 60,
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
        _bind_train_activation_dependencies(actions)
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
                required[self._placement_item("electric-mining-drill")]
                * 90.0
                + 2500.0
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
                f"{item}-delivery-per-minute": rate
                for item, rate in rates.items()
            },
            planner_version=self.id,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=3,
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

    def _resource_patches(self) -> dict[str, dict[str, Any]]:
        return {
            str(value.get("name", "")): dict(value)
            for value in (self.snapshot.site_context or {}).get(
                "resource_patches",
                [],
            )
            if str(value.get("name", "")) in self.supported_items
        }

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
        unloading_y = _odd_at_or_after(center.y + 35)
        for index, item in enumerate(self.supported_items, start=1):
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
            loading_y = _odd_at_or_after(patch_bottom + 15)
            candidates = [
                _odd_nearest(patch_center.x + offset)
                for offset in (
                    0,
                    -4,
                    4,
                    -8,
                    8,
                    -12,
                    12,
                    -16,
                    16,
                    -24,
                    24,
                    -32,
                    32,
                )
            ]
            line_x = next(
                (
                    candidate
                    for candidate in candidates
                    if all(abs(candidate - prior) >= 14 for prior in selected_x)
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
            if line_x is None:
                raise RailPlanningError(
                    f"no clear dedicated north-south rail corridor reaches {item}"
                )
            selected_x.append(line_x)
            service_id = f"{self.mission.spec.id}-{item}-shuttle"
            services.append(
                RailServiceGeometry(
                    service_id=service_id,
                    item=item,
                    target_rate=rates[item],
                    minimum_rate=rates[item] * 0.8,
                    line_x=line_x,
                    loading_stop_y=loading_y,
                    unloading_stop_y=unloading_y,
                    loading_station=(
                        f"FC {self.mission.spec.id} {item} Load"
                    ),
                    unloading_station=(
                        f"FC {self.mission.spec.id} {item} Unload"
                    ),
                )
            )
        return tuple(services)

    @staticmethod
    def _line_is_clear(
        line_x: int,
        loading_y: int,
        unloading_y: int,
        blocked: set[tuple[int, int]],
        zone: dict[str, Any],
    ) -> bool:
        for y in range(loading_y - 6, unloading_y + 7):
            position = Position(line_x, y)
            if not _position_in_zone(position, zone):
                return False
            if any(
                (x, y) in blocked
                for x in range(line_x - 1, line_x + 3)
            ):
                return False
        return True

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
            drill.mining_speed
            if drill is not None and drill.mining_speed > 0
            else 0.5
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


def _distance_squared(left: Position, right: Position) -> float:
    return (left.x - right.x) ** 2 + (left.y - right.y) ** 2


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
            action.id
            for action in block_actions
            if action.id not in upstream_ids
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


def _position_in_zone(position: Position, zone: dict[str, Any]) -> bool:
    return (
        float(zone["left_top_x"]) <= position.x <= float(zone["right_bottom_x"])
        and float(zone["left_top_y"]) <= position.y
        <= float(zone["right_bottom_y"])
    )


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
        max(value.x for value in positions)
        - min(value.x for value in positions)
        + 1
    ) * (
        max(value.y for value in positions)
        - min(value.y for value in positions)
        + 1
    )
