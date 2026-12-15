from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.domain.mission import (
    MissionStage,
    MissionState,
)
from factorio_companion.domain.planning import (
    PlanAction,
    PlanRevision,
)
from factorio_companion.domain.technology import (
    CapabilitySnapshot,
)
from factorio_companion.geometry.routing import BeltRouteStep, bounded_path
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import PrototypeCatalog

FAST_INSERTER_CHEST_RATE = 75.0
BULK_INSERTER_CHEST_RATE = 120.0
TRANSPORT_BELT_SINGLE_LANE_RATE = 450.0
MINING_ENDPOINT_EGRESS_RUNWAY = 16
SMELTING_INPUT_APPROACH_RUNWAY = 12
SMELTING_OUTPUT_EGRESS_RUNWAY = 6
SMELTING_STEADY_STATE_BUFFER_TICKS = 7200


def select_chest_name(
    capabilities: CapabilitySnapshot,
    preferred: str = "",
) -> str:
    if preferred:
        return preferred if preferred in capabilities.entities else ""
    return next(
        (
            name
            for name in ("steel-chest", "iron-chest", "wooden-chest")
            if name in capabilities.entities
        ),
        "",
    )


def select_pole_name(capabilities: CapabilitySnapshot) -> str:
    return next(
        (
            name
            for name in (
                "substation",
                "medium-electric-pole",
                "small-electric-pole",
            )
            if name in capabilities.entities
        ),
        "",
    )


def is_clearable_natural_blocker(value: dict[str, Any]) -> bool:
    return (
        str(value.get("type", "")) in {"tree", "simple-entity"}
        and str(value.get("force", "neutral")) == "neutral"
    )


def planned_natural_clearances(
    plan: PlanRevision,
    context: dict[str, Any],
    catalog: PrototypeCatalog,
) -> tuple[dict[str, Any], ...]:
    occupied: set[tuple[int, int]] = set()
    for preview in plan.entity_previews:
        position = Position.from_dict(preview.get("position"))
        prototype = catalog.entities.get(str(preview.get("name", "")))
        if prototype is None:
            prototype = catalog.machines.get(str(preview.get("name", "")))
        width = max(1, int(getattr(prototype, "width", 1)))
        height = max(1, int(getattr(prototype, "height", 1)))
        if int(preview.get("direction", Direction.NORTH)) in {
            Direction.EAST,
            Direction.WEST,
        }:
            width, height = height, width
        center_x, center_y = position_tile(position)
        left = center_x - width // 2
        top = center_y - height // 2
        occupied.update(
            (x, y) for x in range(left, left + width) for y in range(top, top + height)
        )

    direction_vectors = {
        Direction.NORTH: (0, -1),
        Direction.EAST: (1, 0),
        Direction.SOUTH: (0, 1),
        Direction.WEST: (-1, 0),
    }
    for action in plan.actions:
        if action.type != "register_input":
            continue
        vector = direction_vectors.get(int(action.payload.get("egress_direction", -1)))
        if vector is None:
            continue
        position = Position.from_dict(action.payload.get("position"))
        occupied.update(
            position_tile(
                position.offset(
                    vector[0] * distance,
                    vector[1] * distance,
                )
            )
            for distance in range(1, 7)
        )

    clearances: list[dict[str, Any]] = []
    for blocker in context.get("blockers", ()):
        if not is_clearable_natural_blocker(blocker):
            continue
        if not occupied.intersection(site_blocked_tiles({"blockers": [blocker]})):
            continue
        position = Position.from_dict(blocker.get("position"))
        record = {
            "name": str(blocker.get("name", "")),
            "type": str(blocker.get("type", "")),
            "force": str(blocker.get("force", "neutral")),
            "position": position.to_dict(),
        }
        if blocker.get("unit_number") is not None:
            record["unit_number"] = int(blocker["unit_number"])
        clearances.append(record)
    return tuple(
        sorted(
            clearances,
            key=lambda value: (
                int(value.get("unit_number", 0)),
                str(value["name"]),
                float(value["position"]["y"]),
                float(value["position"]["x"]),
            ),
        )
    )


def append_managed_fluid_outputs(
    actions: list[PlanAction],
    rates: dict[str, float],
    mission: MissionState,
    stage: MissionStage,
) -> list[dict[str, Any]]:
    contracts: list[dict[str, Any]] = []
    pipe_actions = tuple(
        action
        for action in actions
        if action.type == "build"
        and str(action.payload.get("entity", ""))
        in {"pipe", "pipe-to-ground", "storage-tank"}
        and action.payload.get("position")
        and action.payload.get("fluid")
    )
    for fluid, rate in sorted(rates.items()):
        if rate <= 0:
            continue
        candidates = [
            action
            for action in pipe_actions
            if str(action.payload.get("fluid", "")) == fluid
        ]
        if not candidates:
            raise MissionStrategyRequired(
                f"no approved {fluid} pipe can become a managed endpoint"
            )
        source = min(
            candidates,
            key=lambda action: (
                str(action.payload.get("entity", "")) != "pipe",
                float(action.payload["position"].get("y", 0)),
                float(action.payload["position"].get("x", 0)),
                action.id,
            ),
        )
        endpoint_id = f"fc-mission-fluid-{mission.spec.id}-{stage.id}-{fluid}"
        action_id = f"register-fluid-{fluid}"
        payload = {
            "endpoint_id": endpoint_id,
            "entity": str(source.payload["entity"]),
            "fluid": fluid,
            "rate_per_minute": float(rate),
            "position": dict(source.payload["position"]),
            "owner_player": mission.spec.owner_player,
            "block_id": f"managed-fluid-{fluid}",
        }
        actions.append(
            PlanAction(
                action_id,
                "register_fluid",
                f"Register managed {fluid} production output.",
                payload,
                depends_on=(source.id,),
                preconditions=(
                    "approved_revision",
                    "reserved_area",
                ),
                idempotency_key=(f"{mission.spec.id}:{stage.id}:{action_id}"),
            )
        )
        contracts.append(dict(payload))
    return contracts


def preview_area(plan: PlanRevision) -> float:
    positions = [
        Position.from_dict(preview.get("position"))
        for preview in plan.entity_previews
        if preview.get("position")
    ]
    if not positions:
        return 0.0
    return (
        max(position.x for position in positions)
        - min(position.x for position in positions)
        + 1
    ) * (
        max(position.y for position in positions)
        - min(position.y for position in positions)
        + 1
    )


def area_for_previews(previews: Iterable[dict[str, Any]]) -> float:
    positions = [
        Position.from_dict(preview.get("position"))
        for preview in previews
        if preview.get("position")
    ]
    if not positions:
        return 0.0
    return (
        max(position.x for position in positions)
        - min(position.x for position in positions)
        + 1
    ) * (
        max(position.y for position in positions)
        - min(position.y for position in positions)
        + 1
    )


def verify_production_rates(
    plan: PlanRevision,
    observation: dict[str, Any],
) -> dict[str, Any]:
    measured = observation.get("measured_rates") or {}
    targets = plan.verification.targets if plan.verification else ()
    deficient = {
        target.item: float(measured.get(target.item, 0))
        for target in targets
        if float(measured.get(target.item, 0)) < target.minimum_rate_per_minute
    }
    return {"ok": not deficient, "deficient": deficient}


def site_blocked_tiles(
    context: dict[str, Any],
    *,
    padding: int = 0,
) -> set[tuple[int, int]]:
    blocked: set[tuple[int, int]] = set()
    for value in (
        *context.get("blockers", []),
        *context.get("power_poles", []),
    ):
        position = Position.from_dict(value.get("position"))
        box = value.get("bounding_box") or {}
        left_top = box.get("left_top") or box.get("left-top")
        right_bottom = box.get("right_bottom") or box.get("right-bottom")
        if not isinstance(left_top, dict) or not isinstance(
            right_bottom,
            dict,
        ):
            center_x, center_y = position_tile(position)
            blocked.update(
                (x, y)
                for x in range(center_x - padding, center_x + padding + 1)
                for y in range(center_y - padding, center_y + padding + 1)
            )
            continue
        minimum_x = math.floor(float(left_top.get("x", position.x))) - padding
        minimum_y = math.floor(float(left_top.get("y", position.y))) - padding
        maximum_x = math.ceil(float(right_bottom.get("x", position.x))) - 1 + padding
        maximum_y = math.ceil(float(right_bottom.get("y", position.y))) - 1 + padding
        blocked.update(
            (x, y)
            for x in range(minimum_x, maximum_x + 1)
            for y in range(minimum_y, maximum_y + 1)
        )
    return blocked


def site_transport_discharge_tiles(
    context: dict[str, Any],
) -> set[tuple[int, int]]:
    discharge_tiles: set[tuple[int, int]] = set()
    direction_vectors = {
        Direction.NORTH: (0, -1),
        Direction.EAST: (1, 0),
        Direction.SOUTH: (0, 1),
        Direction.WEST: (-1, 0),
    }
    transport_types = {
        "linked-belt",
        "loader",
        "loader-1x1",
        "splitter",
        "transport-belt",
        "underground-belt",
    }
    for value in context.get("blockers", []):
        if str(value.get("type", "")) not in transport_types:
            continue
        occupied = site_blocked_tiles({"blockers": [value]})
        direction_value = value.get("direction")
        try:
            direction = int(direction_value)
        except (TypeError, ValueError):
            direction = -1
        vector = direction_vectors.get(direction)
        if vector is None:
            discharge_tiles.update(
                neighbor
                for tile_x, tile_y in occupied
                for neighbor in (
                    (tile_x + 1, tile_y),
                    (tile_x - 1, tile_y),
                    (tile_x, tile_y + 1),
                    (tile_x, tile_y - 1),
                )
            )
            continue
        discharge_tiles.update(
            (tile_x + vector[0], tile_y + vector[1]) for tile_x, tile_y in occupied
        )
    return discharge_tiles


def site_water_tiles(context: dict[str, Any]) -> set[tuple[int, int]]:
    rows = context.get("water_rows")
    if rows is not None:
        if not bool(context.get("water_coverage_complete", False)):
            raise MissionStrategyRequired(
                "the bounded water survey was truncated; inspect a smaller "
                "site before compiling fluid routes"
            )
        tiles: set[tuple[int, int]] = set()
        for row in rows:
            y = math.floor(float(row.get("y", 0)))
            start_x = math.floor(float(row.get("start_x", 0)))
            end_x = math.floor(float(row.get("end_x", start_x)))
            if end_x < start_x or end_x - start_x > 1024:
                raise MissionStrategyRequired(
                    "the bounded water survey contains an invalid row"
                )
            tiles.update((x, y) for x in range(start_x, end_x + 1))
        return tiles
    return {
        (
            math.floor(float(value.get("x", 0))),
            math.floor(float(value.get("y", 0))),
        )
        for value in context.get("water_samples", [])
    }


def resource_patch_blockers(
    context: dict[str, Any],
    *,
    connected_margin: int = 3,
    untouched_margin: int = 16,
) -> list[dict[str, Any]]:
    blockers: list[dict[str, Any]] = []
    endpoints_by_item: dict[str, list[Position]] = {}
    for endpoint in context.get("input_endpoints", []):
        item = str(endpoint.get("item", ""))
        position = endpoint.get("position")
        if not item or not position:
            continue
        endpoints_by_item.setdefault(item, []).append(Position.from_dict(position))

    for patch in context.get("resource_patch_clusters", []):
        bounds = patch.get("bounding_box") or {}
        try:
            raw_minimum_x = float(bounds["left_top_x"])
            raw_minimum_y = float(bounds["left_top_y"])
            raw_maximum_x = float(bounds["right_bottom_x"])
            raw_maximum_y = float(bounds["right_bottom_y"])
        except (KeyError, TypeError, ValueError):
            continue
        connected = any(
            max(
                max(
                    raw_minimum_x - endpoint.x,
                    0,
                    endpoint.x - raw_maximum_x,
                ),
                max(
                    raw_minimum_y - endpoint.y,
                    0,
                    endpoint.y - raw_maximum_y,
                ),
            )
            <= 24
            for endpoint in endpoints_by_item.get(str(patch.get("name", "")), ())
        )
        margin = connected_margin if connected else untouched_margin
        minimum_x = math.floor(raw_minimum_x) - margin
        minimum_y = math.floor(raw_minimum_y) - margin
        maximum_x = math.floor(raw_maximum_x) + margin
        maximum_y = math.floor(raw_maximum_y) + margin
        blockers.append(
            {
                "name": str(patch.get("name", "resource")),
                "type": "resource",
                "position": {
                    "x": (minimum_x + maximum_x + 1) / 2,
                    "y": (minimum_y + maximum_y + 1) / 2,
                },
                "bounding_box": {
                    "left_top": {
                        "x": minimum_x,
                        "y": minimum_y,
                    },
                    "right_bottom": {
                        "x": maximum_x + 1,
                        "y": maximum_y + 1,
                    },
                },
            }
        )
    return blockers


def fanout_clearance(
    port: Position,
    direction: int,
    lateral_offset: int,
    forward_distance: int = 2,
) -> tuple[Position, ...]:
    offset_x, offset_y = {
        Direction.NORTH: (0, -1),
        Direction.EAST: (1, 0),
        Direction.SOUTH: (0, 1),
        Direction.WEST: (-1, 0),
    }[int(direction)]
    lateral_x, lateral_y = (
        (0, 1 if lateral_offset > 0 else -1)
        if offset_x
        else (1 if lateral_offset > 0 else -1, 0)
    )
    positions = [
        port.offset(
            offset_x * distance,
            offset_y * distance,
        )
        for distance in range(1, forward_distance + 1)
    ]
    positions.extend(
        port.offset(
            offset_x * forward_distance + lateral_x * distance,
            offset_y * forward_distance + lateral_y * distance,
        )
        for distance in range(1, abs(lateral_offset) + 1)
    )
    return tuple(positions)


def position_tile(position: Position) -> tuple[int, int]:
    return math.floor(position.x), math.floor(position.y)


def belt_route_suffix_ticks(
    route_steps: Iterable[BeltRouteStep],
    catalog: PrototypeCatalog,
) -> tuple[int, ...]:
    steps = tuple(route_steps)
    if not steps:
        return ()
    default_speed = 0.03125
    transport_belt = catalog.entities.get("transport-belt")
    if transport_belt is not None and transport_belt.belt_speed > 0:
        default_speed = transport_belt.belt_speed

    def speed(step: BeltRouteStep) -> float:
        entity = catalog.entities.get(step.entity)
        if entity is not None and entity.belt_speed > 0:
            return entity.belt_speed
        return default_speed

    speeds = tuple(speed(step) for step in steps)
    suffix = [0] * len(steps)
    suffix[-1] = math.ceil(1 / speeds[-1])
    for index in range(len(steps) - 2, -1, -1):
        left = steps[index].position
        right = steps[index + 1].position
        distance_tiles = max(
            abs(right.x - left.x),
            abs(right.y - left.y),
        )
        suffix[index] = suffix[index + 1] + math.ceil(
            distance_tiles / min(speeds[index], speeds[index + 1])
        )
    return tuple(suffix)


def bounded_outside_corridor_path(
    start: Position,
    goal: Position,
    blocked: set[tuple[int, int]],
    max_length: int,
) -> list[Position]:
    start_tile = position_tile(start)
    goal_tile = position_tile(goal)
    left = min(start_tile[0], goal_tile[0])
    right = max(start_tile[0], goal_tile[0])
    top = min(start_tile[1], goal_tile[1])
    bottom = max(start_tile[1], goal_tile[1])
    candidates: list[list[Position]] = []
    for offset in (12, 20, 28, 40, 56):
        waypoint_pairs = (
            (
                Position(left - offset, start_tile[1]),
                Position(left - offset, goal_tile[1]),
            ),
            (
                Position(right + offset, start_tile[1]),
                Position(right + offset, goal_tile[1]),
            ),
            (
                Position(start_tile[0], top - offset),
                Position(goal_tile[0], top - offset),
            ),
            (
                Position(start_tile[0], bottom + offset),
                Position(goal_tile[0], bottom + offset),
            ),
        )
        for first_goal, second_goal in waypoint_pairs:
            if (
                position_tile(first_goal) in blocked
                or position_tile(second_goal) in blocked
            ):
                continue
            first = bounded_path(start, first_goal, blocked, max_length)
            if not first:
                continue
            first_tiles = {position_tile(position) for position in first[:-1]}
            second = bounded_path(
                first_goal,
                second_goal,
                blocked | first_tiles,
                max_length,
            )
            if not second:
                continue
            second_tiles = {position_tile(position) for position in second[:-1]}
            third = bounded_path(
                second_goal,
                goal,
                blocked | first_tiles | second_tiles,
                max_length,
            )
            if not third:
                continue
            path = first + second[1:] + third[1:]
            if len(path) <= max_length:
                candidates.append(path)
    if not candidates:
        return []
    return min(
        candidates,
        key=lambda path: (
            len(path),
            tuple(
                (
                    position_tile(position)[1],
                    position_tile(position)[0],
                )
                for position in path
            ),
        ),
    )


def bind_explicit_power_connections(
    plan: PlanRevision,
    catalog: PrototypeCatalog,
    site_context: dict[str, Any],
) -> PlanRevision:
    pole_actions = {
        action.id: action
        for action in plan.actions
        if action.type == "build"
        and (entity := catalog.entities.get(str(action.payload.get("entity", ""))))
        is not None
        and entity.type == "electric-pole"
    }
    if not pole_actions:
        return plan

    pole_actions_by_position = {
        (
            round(Position.from_dict(action.payload.get("position")).x, 3),
            round(Position.from_dict(action.payload.get("position")).y, 3),
        ): action
        for action in pole_actions.values()
    }
    producer_network_ids = {
        int(value.get("electric_network_id", 0) or 0)
        for value in site_context.get("power_producers", [])
        if int(value.get("electric_network_id", 0) or 0) > 0
    }
    existing_poles = [
        (
            Position.from_dict(value.get("position")),
            str(value.get("name", "")),
            int(value.get("copper_connection_count", 0) or 0),
        )
        for value in site_context.get("power_poles", [])
        if not producer_network_ids
        or int(value.get("electric_network_id", 0) or 0) in producer_network_ids
    ]
    enriched_by_id: dict[str, PlanAction] = {}
    enriched: list[PlanAction] = []
    for action in plan.actions:
        pole_action = pole_actions.get(action.id)
        if pole_action is None:
            enriched.append(action)
            enriched_by_id[action.id] = action
            continue
        payload = dict(action.payload)
        position = Position.from_dict(payload.get("position"))
        pole_spec = catalog.entities.get(str(payload.get("entity", "")))
        wire_distance = max(
            1.0,
            float(pole_spec.max_wire_distance if pole_spec else 0),
        )
        parent_position: Position | None = None
        parent_entity = ""
        parent_action_id = ""
        explicit_parent = payload.get("power_parent_position")
        payload.pop("power_parent_position", None)
        payload.pop("power_parent_entity", None)
        payload.pop("power_parent_action_id", None)
        if explicit_parent:
            candidate_position = Position.from_dict(explicit_parent)
            candidate_action = pole_actions_by_position.get(
                (
                    round(candidate_position.x, 3),
                    round(candidate_position.y, 3),
                )
            )
            if (
                candidate_action is not None
                and candidate_action.id != action.id
                and distance_squared(candidate_position, position)
                <= wire_distance**2 + 1e-6
            ):
                parent_position = candidate_position
                parent_entity = str(candidate_action.payload.get("entity", ""))
                parent_action_id = candidate_action.id
        for dependency_id in action.depends_on:
            if parent_position is not None:
                break
            dependency = enriched_by_id.get(dependency_id)
            if dependency is None or dependency.id not in pole_actions:
                continue
            candidate = Position.from_dict(dependency.payload.get("position"))
            if distance_squared(candidate, position) <= wire_distance**2 + 1e-6:
                parent_position = candidate
                parent_entity = str(dependency.payload.get("entity", ""))
                parent_action_id = dependency.id
                break
        if parent_position is None:
            candidates = [
                (candidate, entity_name, connection_count)
                for candidate, entity_name, connection_count in existing_poles
                if distance_squared(candidate, position) <= wire_distance**2 + 1e-6
            ]
            if candidates:
                parent_position, parent_entity, _ = min(
                    candidates,
                    key=lambda value: (
                        value[2] >= 5,
                        value[2],
                        distance_squared(value[0], position),
                        value[0].y,
                        value[0].x,
                        value[1],
                    ),
                )
        if parent_position is not None:
            payload.update(
                {
                    "power_parent_position": parent_position.to_dict(),
                    "power_parent_entity": parent_entity,
                }
            )
            if parent_action_id:
                payload["power_parent_action_id"] = parent_action_id
        dependencies = action.depends_on
        if parent_action_id and parent_action_id not in dependencies:
            dependencies = (*dependencies, parent_action_id)
        updated = replace(
            action,
            payload=payload,
            depends_on=dependencies,
        )
        enriched.append(updated)
        enriched_by_id[action.id] = updated

    connected = {
        action.id
        for action in enriched
        if action.id in pole_actions
        and action.payload.get("power_parent_position")
        and not action.payload.get("power_parent_action_id")
    }
    changed = True
    while changed:
        changed = False
        for action in enriched:
            parent_id = str(action.payload.get("power_parent_action_id", ""))
            if (
                action.id in pole_actions
                and action.id not in connected
                and parent_id in connected
            ):
                connected.add(action.id)
                changed = True

    unconnected = {
        action.id
        for action in enriched
        if action.id in pole_actions and action.id not in connected
    }
    while connected and unconnected:
        options: list[
            tuple[
                float,
                float,
                float,
                str,
                float,
                float,
                str,
            ]
        ] = []
        for child_id in sorted(unconnected):
            child = enriched_by_id[child_id]
            child_position = Position.from_dict(child.payload.get("position"))
            child_spec = catalog.entities.get(str(child.payload.get("entity", "")))
            child_wire_distance = max(
                1.0,
                float(child_spec.max_wire_distance if child_spec is not None else 0),
            )
            for parent_id in sorted(connected):
                parent = enriched_by_id[parent_id]
                parent_position = Position.from_dict(parent.payload.get("position"))
                parent_spec = catalog.entities.get(
                    str(parent.payload.get("entity", ""))
                )
                parent_wire_distance = max(
                    1.0,
                    float(
                        parent_spec.max_wire_distance if parent_spec is not None else 0
                    ),
                )
                distance = distance_squared(
                    child_position,
                    parent_position,
                )
                if (
                    distance
                    > min(
                        child_wire_distance,
                        parent_wire_distance,
                    )
                    ** 2
                    + 1e-6
                ):
                    continue
                if _depends_on(enriched_by_id, parent_id, child_id):
                    # Wiring the child to a pole that already waits for it
                    # would make the build order circular.
                    continue
                options.append(
                    (
                        distance,
                        child_position.y,
                        child_position.x,
                        child_id,
                        parent_position.y,
                        parent_position.x,
                        parent_id,
                    )
                )
        if not options:
            break
        *_, child_id, _parent_y, _parent_x, parent_id = min(options)
        child = enriched_by_id[child_id]
        parent = enriched_by_id[parent_id]
        payload = {
            **child.payload,
            "power_parent_position": dict(parent.payload.get("position") or {}),
            "power_parent_entity": str(parent.payload.get("entity", "")),
            "power_parent_action_id": parent_id,
        }
        dependencies = child.depends_on
        if parent_id not in dependencies:
            dependencies = (*dependencies, parent_id)
        updated = replace(
            child,
            payload=payload,
            depends_on=dependencies,
        )
        enriched_by_id[child_id] = updated
        enriched = [updated if action.id == child_id else action for action in enriched]
        connected.add(child_id)
        unconnected.remove(child_id)
    return replace(
        plan,
        actions=tuple(enriched),
        work_packages=dependency_ordered_packages(
            plan.work_packages,
            enriched,
            catalog,
        ),
    )


def _depends_on(
    actions: dict[str, PlanAction],
    action_id: str,
    target_id: str,
) -> bool:
    """Whether ``action_id`` waits, directly or not, for ``target_id``."""

    pending = [action_id]
    seen: set[str] = set()
    while pending:
        current = pending.pop()
        if current == target_id:
            return True
        if current in seen:
            continue
        seen.add(current)
        action = actions.get(current)
        if action is not None:
            pending.extend(action.depends_on)
    return False


def dependency_ordered_packages(
    packages: Iterable[Any],
    actions: Iterable[PlanAction],
    catalog: PrototypeCatalog,
) -> tuple[Any, ...]:
    package_list = tuple(packages)
    action_list = tuple(actions)
    action_by_id = {action.id: action for action in action_list}
    action_ids_by_package = {
        package.id: list(package.action_ids) for package in package_list
    }
    package_by_action = {
        action_id: package.id
        for package in package_list
        for action_id in package.action_ids
    }
    pole_ids = {
        action.id
        for action in action_list
        if action.type == "build"
        and (entity := catalog.entities.get(str(action.payload.get("entity", ""))))
        is not None
        and entity.type == "electric-pole"
        and action.id in package_by_action
    }
    pole_neighbors: dict[str, set[str]] = {action_id: set() for action_id in pole_ids}
    for action_id in pole_ids:
        parent_id = str(
            action_by_id[action_id].payload.get(
                "power_parent_action_id",
                "",
            )
        )
        if parent_id in pole_ids:
            pole_neighbors[action_id].add(parent_id)
            pole_neighbors[parent_id].add(action_id)
    unseen = set(pole_ids)
    while unseen:
        pending = [min(unseen)]
        component: set[str] = set()
        while pending:
            action_id = pending.pop()
            if action_id in component:
                continue
            component.add(action_id)
            unseen.discard(action_id)
            pending.extend(
                sorted(
                    pole_neighbors[action_id] - component,
                    reverse=True,
                )
            )
        owners = {package_by_action[action_id] for action_id in component}
        if len(owners) <= 1:
            continue
        owner = min(
            owners,
            key=lambda package_id: (
                -sum(
                    package_by_action[action_id] == package_id
                    for action_id in component
                ),
                package_id,
            ),
        )
        for package_id, action_ids in action_ids_by_package.items():
            action_ids_by_package[package_id] = [
                action_id for action_id in action_ids if action_id not in component
            ]
        action_ids_by_package[owner].extend(
            action.id for action in action_list if action.id in component
        )
        for action_id in component:
            package_by_action[action_id] = owner

    _untangle_package_pairs(action_list, action_ids_by_package, package_by_action)

    result = []
    for package in package_list:
        package_action_ids = action_ids_by_package[package.id]
        if package.action_ids and not package_action_ids:
            # Every action moved to the package that owns its pole chain.
            continue
        package_ids = set(package_action_ids)
        emitted: set[str] = set()
        remaining = [
            action_by_id[action_id]
            for action_id in package_action_ids
            if action_id in action_by_id
        ]
        if len(remaining) != len(package_action_ids):
            raise ValueError(f"{package.id} references a missing plan action")
        ordered: list[PlanAction] = []
        while remaining:
            ready = next(
                (
                    action
                    for action in remaining
                    if all(
                        dependency not in package_ids or dependency in emitted
                        for dependency in action.depends_on
                    )
                ),
                None,
            )
            if ready is None:
                raise ValueError(
                    f"{package.id} contains an unsatisfied dependency cycle"
                )
            remaining.remove(ready)
            ordered.append(ready)
            emitted.add(ready.id)

        batches: list[tuple[str, ...]] = []
        current: list[str] = []
        current_counts: Counter[str] = Counter()
        current_has_external_dependencies = False
        for action in ordered:
            has_external_dependencies = any(
                dependency not in package_ids for dependency in action.depends_on
            )
            if (
                current
                and has_external_dependencies != current_has_external_dependencies
            ):
                batches.append(tuple(current))
                current = []
                current_counts.clear()
            if not current:
                current_has_external_dependencies = has_external_dependencies
            candidate_counts = current_counts.copy()
            item = str(action.payload.get("item") or action.payload.get("entity") or "")
            if action.type == "build" and item:
                candidate_counts[item] += 1
            elif action.type == "fuel_train":
                item = str(action.payload.get("item") or "coal")
                candidate_counts[item] += max(
                    1,
                    int(action.payload.get("count") or 100),
                )
            slots = sum(
                math.ceil(amount / catalog.stack_size(name))
                for name, amount in candidate_counts.items()
            )
            if current and slots > 40:
                batches.append(tuple(current))
                current = []
                current_counts.clear()
                current_has_external_dependencies = has_external_dependencies
            current.append(action.id)
            current_counts = candidate_counts
        if current:
            batches.append(tuple(current))
        required: Counter[str] = Counter()
        for action in ordered:
            item = str(action.payload.get("item") or action.payload.get("entity") or "")
            if action.type == "build" and item:
                required[item] += 1
            elif action.type == "fuel_train":
                required[str(action.payload.get("item") or "coal")] += max(
                    1,
                    int(action.payload.get("count") or 100),
                )
        result.append(
            replace(
                package,
                action_ids=tuple(action.id for action in ordered),
                required_items=dict(required),
                supply_batches=tuple(batches),
            )
        )

    package_id_by_action = {
        action_id: package.id for package in result for action_id in package.action_ids
    }
    package_dependencies = {package.id: set() for package in result}
    for action in action_list:
        action_package = package_id_by_action.get(action.id)
        if action_package is None:
            continue
        for dependency in action.depends_on:
            dependency_package = package_id_by_action.get(dependency)
            if dependency_package is not None and dependency_package != action_package:
                package_dependencies[action_package].add(dependency_package)
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(package_id: str) -> None:
        if package_id in visited:
            return
        if package_id in visiting:
            raise ValueError(f"work-package dependency cycle includes {package_id}")
        visiting.add(package_id)
        for dependency in sorted(package_dependencies[package_id]):
            visit(dependency)
        visiting.remove(package_id)
        visited.add(package_id)

    for package_id in sorted(package_dependencies):
        visit(package_id)
    return tuple(result)


def _untangle_package_pairs(
    action_list: tuple[PlanAction, ...],
    action_ids_by_package: dict[str, list[str]],
    package_by_action: dict[str, str],
) -> None:
    """Move the few actions that make two packages wait on each other.

    Packages are cut by position, so a pair of linked actions (the two ends
    of an underground belt or pipe) can land on both sides of the cut while
    the rest of the dependencies run the other way. The side with fewer
    crossing dependencies gives up the actions it is waited on for, along
    with whatever they need from their own package.
    """
    action_by_id = {action.id: action for action in action_list}
    for _ in range(len(action_ids_by_package) * 4 + 4):
        crossings: dict[tuple[str, str], set[str]] = {}
        for action in action_list:
            owner = package_by_action.get(action.id)
            if owner is None:
                continue
            for dependency in action.depends_on:
                dependency_owner = package_by_action.get(dependency)
                if dependency_owner is not None and dependency_owner != owner:
                    crossings.setdefault((owner, dependency_owner), set()).add(
                        dependency
                    )
        mutual = sorted(
            (len(targets), pair)
            for pair, targets in crossings.items()
            if (pair[1], pair[0]) in crossings
        )
        if not mutual:
            return
        _, (owner, giver) = mutual[0]
        moving: set[str] = set()
        pending = sorted(crossings[(owner, giver)])
        while pending:
            action_id = pending.pop()
            if action_id in moving or package_by_action.get(action_id) != giver:
                continue
            moving.add(action_id)
            pending.extend(action_by_id[action_id].depends_on)
        action_ids_by_package[giver] = [
            action_id
            for action_id in action_ids_by_package[giver]
            if action_id not in moving
        ]
        action_ids_by_package[owner].extend(
            action.id for action in action_list if action.id in moving
        )
        for action_id in moving:
            package_by_action[action_id] = owner


def distance_squared(left: Position, right: Position) -> float:
    return (left.x - right.x) ** 2 + (left.y - right.y) ** 2


def position_in_zone(position: Position, zone: dict[str, Any]) -> bool:
    bounds = dict(zone.get("area") or zone)
    try:
        return float(bounds["left_top_x"]) <= position.x <= float(
            bounds["right_bottom_x"]
        ) and float(bounds["left_top_y"]) <= position.y <= float(
            bounds["right_bottom_y"]
        )
    except (KeyError, TypeError, ValueError):
        return False


def approved_surface_zone(
    mission: MissionState,
    surface: str,
) -> dict[str, Any]:
    for zone in mission.envelope.expansion_zones:
        if str(zone.get("surface", "")) == surface:
            return dict(zone.get("area") or zone)
    raise MissionStrategyRequired(
        f"mission {mission.spec.id} has no approved {surface} expansion zone"
    )


def mission_zone_boundary_tiles(
    zone: dict[str, Any],
) -> set[tuple[int, int]]:
    """Return a closed routing barrier immediately outside an approved zone."""
    bounds = dict(zone.get("area") or zone)
    try:
        left = math.floor(float(bounds["left_top_x"])) - 1
        top = math.floor(float(bounds["left_top_y"])) - 1
        right = math.ceil(float(bounds["right_bottom_x"]))
        bottom = math.ceil(float(bounds["right_bottom_y"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("mission zone has invalid bounds") from exc
    if right <= left + 1 or bottom <= top + 1:
        raise ValueError("mission zone has non-positive area")
    return {
        *((x, top) for x in range(left, right + 1)),
        *((x, bottom) for x in range(left, right + 1)),
        *((left, y) for y in range(top + 1, bottom)),
        *((right, y) for y in range(top + 1, bottom)),
    }


def wire_chain_points(
    source: Position,
    destination: Position,
    forbidden: set[tuple[int, int]],
    wire_distance: float,
) -> tuple[Position, ...]:
    destination_tile = position_tile(destination)
    if destination_tile in forbidden:
        return ()
    current = Position(
        math.floor(source.x) + 0.5,
        math.floor(source.y) + 0.5,
    )
    destination = Position(
        destination_tile[0] + 0.5,
        destination_tile[1] + 0.5,
    )
    result: list[Position] = []
    visited = {position_tile(current)}
    jump = max(1, math.floor(wire_distance - 0.5))
    for _ in range(512):
        if math.sqrt(distance_squared(current, destination)) <= wire_distance:
            result.append(destination)
            return tuple(result)
        current_distance = math.sqrt(distance_squared(current, destination))
        candidates = []
        current_tile = position_tile(current)
        for offset_x in range(-jump, jump + 1):
            for offset_y in range(-jump, jump + 1):
                if offset_x == 0 and offset_y == 0:
                    continue
                candidate_tile = (
                    current_tile[0] + offset_x,
                    current_tile[1] + offset_y,
                )
                if candidate_tile in forbidden or candidate_tile in visited:
                    continue
                candidate = Position(
                    candidate_tile[0] + 0.5,
                    candidate_tile[1] + 0.5,
                )
                hop_distance = math.sqrt(distance_squared(current, candidate))
                if hop_distance > wire_distance:
                    continue
                remaining = math.sqrt(distance_squared(candidate, destination))
                if remaining >= current_distance - 0.25:
                    continue
                candidates.append(
                    (
                        remaining,
                        -hop_distance,
                        candidate.y,
                        candidate.x,
                        candidate,
                    )
                )
        if not candidates:
            return ()
        current = min(candidates)[-1]
        result.append(current)
        visited.add(position_tile(current))
    return ()
