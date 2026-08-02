"""Mutable transaction state used while assembling one immutable rail plan."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.models import Position

from .routing import distance_squared, tile
from .types import RailPlanningError, RailServiceGeometry


@dataclass
class RailPlanAssembly:
    mission_id: str
    stage_id: str
    owner_player: int
    placement_item: Callable[[str], str]
    context: dict[str, Any]
    blocked_world: set[tuple[int, int]]
    water: set[tuple[int, int]]
    services: tuple[RailServiceGeometry, ...]
    routing_services: tuple[RailServiceGeometry, ...]
    first_service_by_item: dict[str, str]
    service_routing_reservations: dict[str, set[tuple[int, int]]]
    all_service_routing_reservations: set[tuple[int, int]]
    pole_name: str
    pole_supply_radius: float
    existing_power: list[Position]
    actions: list[PlanAction] = field(default_factory=list)
    previews: list[dict[str, Any]] = field(default_factory=list)
    required: Counter[str] = field(default_factory=Counter)
    planned_tiles: set[tuple[int, int]] = field(default_factory=set)
    planned_belts: set[tuple[int, int]] = field(default_factory=set)
    non_ingress_belts: set[tuple[int, int]] = field(default_factory=set)
    underground_tunnels: set[tuple[int, int, int]] = field(default_factory=set)
    underground_endpoints: set[tuple[int, int, int]] = field(default_factory=set)
    service_contracts: list[dict[str, Any]] = field(default_factory=list)
    drill_contracts: list[dict[str, float]] = field(default_factory=list)
    endpoint_contracts: list[dict[str, Any]] = field(default_factory=list)
    power_targets: list[tuple[str, Position]] = field(default_factory=list)
    power_target_tiles: set[tuple[int, int]] = field(default_factory=set)
    rail_action_by_service_tile: dict[str, dict[tuple[int, int], str]] = field(
        default_factory=dict
    )

    def add_build(
        self,
        entity: str,
        position: Position,
        direction: int,
        role: str,
        block_id: str,
        *,
        depends_on: Iterable[str] = (),
        extra: dict[str, Any] | None = None,
    ) -> str:
        action_id = f"rail-build-{len(self.actions):05d}-{entity}"
        item = self.placement_item(entity)
        payload: dict[str, Any] = {
            "entity": entity,
            "item": item,
            "position": position.to_dict(),
            "direction": direction,
            "owner_player": self.owner_player,
            "block_id": block_id,
        }
        payload.update(extra or {})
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
                depends_on=tuple(depends_on),
                idempotency_key=f"{self.mission_id}:{self.stage_id}:{action_id}",
            )
        )
        self.previews.append(
            {
                "name": entity,
                "position": position.to_dict(),
                "direction": direction,
                "role": role,
                "block_id": block_id,
            }
        )
        self.required[item] += 1
        if entity == "underground-belt":
            self.non_ingress_belts.add(tile(position))
        return action_id

    def add_configuration(
        self,
        action_id: str,
        action_type: str,
        description: str,
        position: Position,
        block_id: str,
        payload: dict[str, Any],
        depends_on: Iterable[str],
    ) -> str:
        self.actions.append(
            PlanAction(
                action_id,
                action_type,
                description,
                {
                    **payload,
                    "position": position.to_dict(),
                    "owner_player": self.owner_player,
                    "block_id": block_id,
                },
                depends_on=tuple(depends_on),
                idempotency_key=f"{self.mission_id}:{self.stage_id}:{action_id}",
            )
        )
        return action_id

    def reserve_power_target(
        self,
        block_id: str,
        center: Position,
        radius: float,
        *,
        excluded: set[tuple[int, int]] | None = None,
    ) -> Position:
        maximum = math.floor(radius)
        unavailable = (
            self.blocked_world
            | self.water
            | self.planned_tiles
            | self.planned_belts
            | self.power_target_tiles
            | (
                self.all_service_routing_reservations
                - self.service_routing_reservations.get(block_id, set())
            )
            | (excluded or set())
        )
        candidates = [
            center.offset(dx, dy)
            for dx in range(-maximum, maximum + 1)
            for dy in range(-maximum, maximum + 1)
            if abs(dx) <= radius
            and abs(dy) <= radius
            and tile(center.offset(dx, dy)) not in unavailable
        ]
        if not candidates:
            raise RailPlanningError(
                "no collision-free power pole position covers "
                f"{center.x:g},{center.y:g}"
            )
        network_points = (
            *self.existing_power,
            *(value[1] for value in self.power_targets),
        )
        target = min(
            candidates,
            key=lambda position: (
                min(
                    (distance_squared(position, point) for point in network_points),
                    default=0,
                ),
                distance_squared(position, center),
                position.y,
                position.x,
            ),
        )
        self.power_targets.append((block_id, target))
        self.power_target_tiles.add(tile(target))
        self.planned_tiles.add(tile(target))
        return target
