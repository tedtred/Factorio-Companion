"""Deterministic power coverage and wire routing for rail outposts."""

from __future__ import annotations

import math

from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.geometry.routing import bounded_wire_path
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import PrototypeCatalog

from .assembly import RailPlanAssembly
from .routing import distance_squared, tile
from .types import RailPlanningError


def add_power_network(
    assembly: RailPlanAssembly,
    catalog: PrototypeCatalog,
) -> None:
    pole_spec = catalog.entities.get(assembly.pole_name)
    wire_distance = max(
        4.0,
        (pole_spec.max_wire_distance if pole_spec else 9.0) - 0.5,
    )
    network = list(assembly.existing_power)
    target_tiles = {tile(value[1]) for value in assembly.power_targets}
    occupied = (
        assembly.blocked_world
        | assembly.water
        | assembly.planned_tiles
        | assembly.planned_belts
    ) - target_tiles
    targets = list(assembly.power_targets)
    built: dict[tuple[int, int], str] = {}

    def add_pole(
        position: Position,
        block_id: str,
        dependency: str = "",
    ) -> str:
        pole_tile = tile(position)
        existing_action = built.get(pole_tile)
        if existing_action:
            return existing_action
        action_id = f"rail-build-{len(assembly.actions):05d}-{assembly.pole_name}"
        item = assembly.placement_item(assembly.pole_name)
        assembly.actions.append(
            PlanAction(
                action_id,
                "build",
                "Build electric pole for the rail outpost.",
                {
                    "entity": assembly.pole_name,
                    "item": item,
                    "position": position.to_dict(),
                    "direction": Direction.NORTH,
                    "owner_player": assembly.owner_player,
                    "block_id": block_id,
                },
                depends_on=(dependency,) if dependency else (),
                idempotency_key=(
                    f"{assembly.mission_id}:{assembly.stage_id}:{action_id}"
                ),
            )
        )
        assembly.previews.append(
            {
                "name": assembly.pole_name,
                "position": position.to_dict(),
                "direction": Direction.NORTH,
                "role": "rail-power",
                "block_id": block_id,
            }
        )
        assembly.required[item] += 1
        built[pole_tile] = action_id
        assembly.planned_tiles.add(pole_tile)
        occupied.add(pole_tile)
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
        if any(tile(point) == tile(target) for point in network):
            continue
        source = min(
            network,
            key=lambda point: (
                distance_squared(point, target),
                point.y,
                point.x,
            ),
        )
        path = bounded_wire_path(
            source,
            target,
            occupied,
            wire_distance,
            bounds,
        )
        if not path:
            raise RailPlanningError(
                f"no collision-free power wire path reaches {target.x:g},{target.y:g}"
            )
        previous = built.get(tile(source), "")
        for path_point in path[1:]:
            chosen = Position(
                math.floor(path_point.x) + 0.5,
                math.floor(path_point.y) + 0.5,
            )
            previous = add_pole(chosen, block_id, previous)
