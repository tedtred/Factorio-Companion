from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from factorio_companion.capabilities.mining_policy import (
    mining_build_rates,
    mining_fluid_endpoints,
    mining_fluid_requirements,
    mining_resource_samples,
    select_mining_chest,
    select_mining_pole,
)
from factorio_companion.capabilities.site_support import (
    position_tile,
    site_blocked_tiles,
    site_water_tiles,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.domain.mission import MissionStage, MissionState
from factorio_companion.domain.planning import (
    FluidAllocation,
    PlanAction,
)
from factorio_companion.domain.technology import CapabilitySnapshot
from factorio_companion.contracts.models.topology import PlanSketch
from factorio_companion.domain.gameplay import FluidEndpoint
from factorio_companion.models import Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.fluid_allocations import allocate_fluid_endpoints


@dataclass
class MiningBuildWorkspace:
    owner_player: int
    mission_id: str
    stage_id: str
    occupied: set[tuple[int, int]] = field(default_factory=set)
    egress_tiles: set[tuple[int, int]] = field(default_factory=set)
    actions: list[PlanAction] = field(default_factory=list)
    previews: list[dict[str, Any]] = field(default_factory=list)
    required: Counter[str] = field(default_factory=Counter)
    endpoint_contracts: list[dict[str, Any]] = field(default_factory=list)
    drill_positions: list[Position] = field(default_factory=list)
    collection_power_targets: list[Position] = field(default_factory=list)
    source_buffers: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    belt_tiles: set[tuple[int, int]] = field(default_factory=set)
    belt_items: dict[tuple[int, int], str] = field(default_factory=dict)

    def reserve_footprint(self, position: Position, radius: int) -> None:
        center_x, center_y = position_tile(position)
        self.occupied.update(
            (x, y)
            for x in range(center_x - radius, center_x + radius + 1)
            for y in range(center_y - radius, center_y + radius + 1)
        )

    def add_build(
        self,
        entity: str,
        position: Position,
        direction: int,
        role: str,
        block_id: str,
        depends_on: tuple[str, ...] = (),
        *,
        belt_to_ground_type: str = "",
    ) -> str:
        action_id = f"build-{len(self.actions):04d}-{entity}"
        payload: dict[str, Any] = {
            "entity": entity,
            "item": entity,
            "position": position.to_dict(),
            "direction": direction,
            "owner_player": self.owner_player,
            "block_id": block_id,
        }
        if belt_to_ground_type:
            payload["belt_to_ground_type"] = belt_to_ground_type
        self.actions.append(
            PlanAction(
                action_id,
                "build",
                f"Build {entity} for {role}.",
                payload,
                depends_on=depends_on,
                preconditions=(
                    "approved_revision",
                    "reserved_area",
                    "reserved_item",
                ),
                idempotency_key=(f"{self.mission_id}:{self.stage_id}:{action_id}"),
            )
        )
        self.previews.append(
            {
                "name": entity,
                "position": position.to_dict(),
                "direction": direction,
                "role": role,
                "block_id": block_id,
                **(
                    {"belt_to_ground_type": belt_to_ground_type}
                    if belt_to_ground_type
                    else {}
                ),
            }
        )
        self.required[entity] += 1
        return action_id


@dataclass
class MiningPlanContext:
    mission: MissionState
    stage: MissionStage
    snapshot: WorldSnapshot
    catalog: PrototypeCatalog
    sketch: PlanSketch
    capabilities: CapabilitySnapshot
    chest_name: str
    pole_name: str
    site_context: dict[str, Any]
    samples_by_name: dict[str, list[dict[str, Any]]]
    pole_records: tuple[dict[str, Any], ...]
    producer_network_ids: set[int]
    live_pole_records: tuple[dict[str, Any], ...]
    resource_tiles_by_name: dict[str, set[tuple[int, int]]]
    water_tiles: set[tuple[int, int]]
    blocked: set[tuple[int, int]]
    blocker_types_by_tile: dict[tuple[int, int], set[str]]
    drill_clearance: set[tuple[int, int]]
    selection_origins: tuple[Position, ...]
    selection_center: Position
    build_rates: dict[str, float]
    fluid_requirements: dict[str, float]
    fluid_allocations: tuple[FluidAllocation, ...]
    used_fluid_endpoints: tuple[FluidEndpoint, ...]
    local_output_buffers: bool
    mining_productivity_multiplier: float
    zone: dict[str, Any]
    workspace: MiningBuildWorkspace

    def in_zone(self, position: Position) -> bool:
        return float(self.zone["left_top_x"]) <= position.x <= float(
            self.zone["right_bottom_x"]
        ) and float(self.zone["left_top_y"]) <= position.y <= float(
            self.zone["right_bottom_y"]
        )


def prepare_mining_context(
    mission: MissionState,
    stage: MissionStage,
    snapshot: WorldSnapshot,
    catalog: PrototypeCatalog,
    sketch: PlanSketch,
    capabilities: CapabilitySnapshot,
) -> MiningPlanContext:
    chest_name = select_mining_chest(
        capabilities,
        str(sketch.strategy_preferences.get("output_chest", "")),
    )
    pole_name = select_mining_pole(capabilities)
    if not chest_name or not pole_name:
        raise MissionStrategyRequired(
            "mining requires a currently placeable chest and electric pole"
        )
    site_context = snapshot.site_context or {}
    samples_by_name = mining_resource_samples(snapshot, sketch)
    pole_records = tuple(site_context.get("power_poles", []))
    producer_network_ids = {
        int(value.get("electric_network_id", 0) or 0)
        for value in site_context.get("power_producers", [])
        if int(value.get("electric_network_id", 0) or 0) > 0
    }
    live_pole_records = tuple(
        value
        for value in pole_records
        if (
            not producer_network_ids
            or int(value.get("electric_network_id", 0) or 0) in producer_network_ids
        )
    )
    if producer_network_ids and not live_pole_records:
        raise MissionStrategyRequired(
            "mining stage has no pole on a producer-backed electric network"
        )
    resource_tiles_by_name = {
        str(name): {
            position_tile(Position.from_dict(value.get("position"))) for value in values
        }
        for name, values in samples_by_name.items()
    }
    water_tiles = site_water_tiles(site_context)
    blocked = site_blocked_tiles(site_context) | water_tiles
    blocker_types_by_tile = _blocker_types_by_tile(site_context)
    drill_clearance = site_blocked_tiles(site_context, padding=1) | water_tiles
    selection_origins = tuple(
        Position.from_dict(value.get("position"))
        for value in live_pole_records
        if value.get("position")
    )
    configured_center = mission.spec.constraints.get("planning_center")
    selection_center = (
        Position.from_dict(configured_center)
        if isinstance(configured_center, Mapping)
        else Position.from_dict(site_context.get("center"))
    )
    if not selection_origins and isinstance(configured_center, Mapping):
        selection_origins = (selection_center,)
    build_rates = mining_build_rates(mission, stage, snapshot)
    fluid_requirements = mining_fluid_requirements(catalog, build_rates)
    fluid_endpoints = mining_fluid_endpoints(mission, snapshot)
    fluid_allocations = (
        allocate_fluid_endpoints(fluid_endpoints, fluid_requirements)
        if fluid_requirements
        else ()
    )
    local_output_buffers = bool(
        sketch.strategy_preferences.get("local_output_buffers", False)
    )
    if local_output_buffers and fluid_requirements:
        raise MissionStrategyRequired(
            "local mining output buffers do not support fluid-assisted ores"
        )
    allocated_endpoint_ids = {
        allocation.endpoint_id
        for allocation in fluid_allocations
        if allocation.allocated_rate_per_minute > 0
    }
    used_fluid_endpoints = tuple(
        endpoint
        for endpoint in fluid_endpoints
        if endpoint.id in allocated_endpoint_ids
    )
    productivity = 1.0 + max(
        0.0,
        float(
            capabilities.modifiers.get(
                "mining_drill_productivity_bonus",
                0.0,
            )
        ),
    )
    zone = dict(
        (mission.envelope.expansion_zones[0]).get("area")
        or mission.envelope.expansion_zones[0]
    )
    return MiningPlanContext(
        mission,
        stage,
        snapshot,
        catalog,
        sketch,
        capabilities,
        chest_name,
        pole_name,
        site_context,
        samples_by_name,
        pole_records,
        producer_network_ids,
        live_pole_records,
        resource_tiles_by_name,
        water_tiles,
        blocked,
        blocker_types_by_tile,
        drill_clearance,
        selection_origins,
        selection_center,
        build_rates,
        fluid_requirements,
        fluid_allocations,
        used_fluid_endpoints,
        local_output_buffers,
        productivity,
        zone,
        MiningBuildWorkspace(
            mission.spec.owner_player,
            mission.spec.id,
            stage.id,
        ),
    )


def _blocker_types_by_tile(
    context: dict[str, Any],
) -> dict[tuple[int, int], set[str]]:
    result: dict[tuple[int, int], set[str]] = {}
    for value in (
        *context.get("blockers", []),
        *context.get("power_poles", []),
    ):
        blocker_type = str(value.get("type") or value.get("name") or "entity")
        for tile in site_blocked_tiles({"blockers": [value]}):
            result.setdefault(tile, set()).add(blocker_type)
    return result
