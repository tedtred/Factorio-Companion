from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable

from factorio_companion.contracts.models.planning import (
    PlanAction,
    WorkPackage,
)
from factorio_companion.geometry.routing import position_distance
from factorio_companion.models import Position

from .catalog import PrototypeCatalog


def make_work_packages(
    actions: list[PlanAction],
    catalog: PrototypeCatalog,
    origin: Position,
    package_count: int,
) -> list[WorkPackage]:
    validate_action_dependencies(actions)
    dependency_depths = _dependency_depths(actions)
    groups = _partition_actions(actions, package_count)
    dependent_counts: Counter[str] = Counter(
        dependency for action in actions for dependency in action.depends_on
    )
    packages = []
    for index, group in enumerate(groups, start=1):
        ordered = _order_package_actions(
            group, index, origin, dependency_depths, dependent_counts
        )
        packages.append(WorkPackage(
            id=f"package-{index}",
            action_ids=tuple(action.id for action in ordered),
            required_items=dict(_package_manifest(ordered)),
            supply_batches=_supply_batches(ordered, catalog),
        ))
    return packages


def _dependency_depths(actions: list[PlanAction]) -> dict[str, int]:
    depths = {action.id: 0 for action in actions}
    remaining = {action.id: len(action.depends_on) for action in actions}
    dependents: dict[str, list[str]] = defaultdict(list)
    for action in actions:
        for dependency in action.depends_on:
            dependents[dependency].append(action.id)
    ready = sorted(action_id for action_id, count in remaining.items() if count == 0)
    while ready:
        next_ready = []
        for action_id in ready:
            for dependent_id in sorted(dependents[action_id]):
                depths[dependent_id] = max(
                    depths[dependent_id], depths[action_id] + 1
                )
                remaining[dependent_id] -= 1
                if remaining[dependent_id] == 0:
                    next_ready.append(dependent_id)
        ready = sorted(next_ready)
    return depths


def _partition_actions(
    actions: list[PlanAction], package_count: int
) -> list[list[PlanAction]]:
    positioned = [action for action in actions if action.payload.get("position")]
    missing = [action.id for action in actions if not action.payload.get("position")]
    if missing:
        raise ValueError(
            "work-package actions require physical positions: "
            + ", ".join(sorted(missing))
        )
    anchors = [
        action for action in positioned
        if action.type in {"build", "launch_rocket"}
        and action.payload.get("position")
    ] or positioned
    if not anchors:
        return []
    positions = [Position.from_dict(action.payload["position"]) for action in anchors]
    span_x = max(value.x for value in positions) - min(value.x for value in positions)
    span_y = max(value.y for value in positions) - min(value.y for value in positions)
    count = min(max(1, package_count), len(anchors))
    block_groups: dict[str, list[PlanAction]] = defaultdict(list)
    unassigned = []
    for action in positioned:
        block_id = str(action.payload.get("block_id", ""))
        (block_groups[block_id] if block_id else unassigned).append(action)
    if block_groups and len(block_groups) < count:
        block_groups = {}
        unassigned = []
    if not block_groups:
        return _partition_by_position(positioned, count, span_x >= span_y)
    count = min(count, len(block_groups))
    return _partition_by_block(
        block_groups, unassigned, count, span_x >= span_y
    )


def _partition_by_position(
    actions: list[PlanAction], count: int, horizontal: bool
) -> list[list[PlanAction]]:
    actions.sort(key=lambda action: (
        Position.from_dict(action.payload["position"]).x
        if horizontal else Position.from_dict(action.payload["position"]).y,
        Position.from_dict(action.payload["position"]).y
        if horizontal else Position.from_dict(action.payload["position"]).x,
        action.id,
    ))
    return [
        actions[
            math.floor(index * len(actions) / count):
            math.floor((index + 1) * len(actions) / count)
        ]
        for index in range(count)
    ]


def _partition_by_block(
    block_groups: dict[str, list[PlanAction]],
    unassigned: list[PlanAction],
    count: int,
    horizontal: bool,
) -> list[list[PlanAction]]:
    groups: list[list[PlanAction]] = [[] for _ in range(count)]
    ordered_blocks = sorted(
        block_groups,
        key=lambda block_id: (
            sum(
                Position.from_dict(action.payload["position"]).x
                if horizontal
                else Position.from_dict(action.payload["position"]).y
                for action in block_groups[block_id]
            ) / len(block_groups[block_id]),
            block_id,
        ),
    )
    prefix_weights = [0]
    for block_id in ordered_blocks:
        prefix_weights.append(prefix_weights[-1] + len(block_groups[block_id]))
    boundaries = [0]
    for package_index in range(count):
        start = boundaries[-1]
        if package_index == count - 1:
            end = len(ordered_blocks)
        else:
            maximum_end = len(ordered_blocks) - (count - package_index - 1)
            target = prefix_weights[-1] * (package_index + 1) / count
            end = min(
                range(start + 1, maximum_end + 1),
                key=lambda candidate: (
                    abs(prefix_weights[candidate] - target), candidate
                ),
            )
        boundaries.append(end)
        for block_id in ordered_blocks[start:end]:
            groups[package_index].extend(block_groups[block_id])
    for action in unassigned:
        position = Position.from_dict(action.payload["position"])
        package_index = min(
            range(count),
            key=lambda index: (
                min((
                    position_distance(
                        position, Position.from_dict(value.payload["position"])
                    )
                    for value in groups[index]
                ), default=math.inf),
                index,
            ),
        )
        groups[package_index].append(action)
    return groups


def _order_package_actions(
    group: list[PlanAction],
    package_index: int,
    origin: Position,
    dependency_depths: dict[str, int],
    dependent_counts: Counter[str],
) -> list[PlanAction]:
    ordered = []
    remaining = list(group)
    group_ids = {action.id for action in group}
    completed_ids: set[str] = set()
    cursor = origin
    preferred_external: tuple[str, ...] = ()
    preferred_cohesion = ""
    while remaining:
        ready = [
            action for action in remaining
            if all(
                dependency not in group_ids or dependency in completed_ids
                for dependency in action.depends_on
            )
        ]
        if not ready:
            raise ValueError(
                f"package-{package_index} contains an unsatisfied dependency cycle"
            )
        ready.sort(key=lambda action: (
            _external_dependencies(action, group_ids) != preferred_external,
            bool(preferred_cohesion)
            and _cohesion_key(action) != preferred_cohesion,
            dependency_depths[action.id],
            sum(dependency not in group_ids for dependency in action.depends_on),
            -dependent_counts[action.id],
            int(action.payload.get("graph_depth", 0)),
            position_distance(cursor, Position.from_dict(action.payload["position"])),
            action.id,
        ))
        action = ready[0]
        remaining.remove(action)
        ordered.append(action)
        completed_ids.add(action.id)
        cursor = Position.from_dict(action.payload["position"])
        preferred_external = _external_dependencies(action, group_ids)
        preferred_cohesion = _cohesion_key(action)
    return ordered


def _external_dependencies(
    action: PlanAction, group_ids: set[str]
) -> tuple[str, ...]:
    return tuple(sorted(
        dependency for dependency in action.depends_on
        if dependency not in group_ids
    ))


def _cohesion_key(action: PlanAction) -> str:
    return str(action.payload.get("flow_id") or action.payload.get("block_id") or "")


def _package_manifest(actions: list[PlanAction]) -> Counter[str]:
    manifest: Counter[str] = Counter()
    for action in actions:
        if action.type == "build":
            item = str(action.payload.get("item") or action.payload.get("entity"))
            manifest[item] += 1
        elif action.type == "fuel_train":
            item = str(action.payload.get("item") or "coal")
            manifest[item] += max(1, int(action.payload.get("count") or 100))
    return manifest


def _supply_batches(
    actions: list[PlanAction], catalog: PrototypeCatalog
) -> tuple[tuple[str, ...], ...]:
    action_ids = {action.id for action in actions}
    batches = []
    current: list[str] = []
    counts: Counter[str] = Counter()
    current_external: tuple[str, ...] = ()
    for action in actions:
        external = _external_dependencies(action, action_ids)
        if current and external != current_external:
            batches.append(tuple(current))
            current = []
            counts.clear()
        if not current:
            current_external = external
        item = str(action.payload.get("item") or action.payload.get("entity"))
        candidate = counts.copy()
        if action.type == "build":
            candidate[item] += 1
        elif action.type == "fuel_train":
            item = str(action.payload.get("item") or "coal")
            candidate[item] += max(1, int(action.payload.get("count") or 100))
        slots = sum(
            math.ceil(amount / catalog.stack_size(name))
            for name, amount in candidate.items()
        )
        if current and slots > 40:
            batches.append(tuple(current))
            current = []
            counts.clear()
            current_external = external
        current.append(action.id)
        if action.type == "build":
            counts[item] += 1
        elif action.type == "fuel_train":
            counts[item] += max(1, int(action.payload.get("count") or 100))
    if current:
        batches.append(tuple(current))
    return tuple(batches)


def validate_action_dependencies(actions: Iterable[PlanAction]) -> None:
    action_list = list(actions)
    action_by_id = {action.id: action for action in action_list}
    if len(action_by_id) != len(action_list):
        raise ValueError("plan action IDs must be unique")
    missing = sorted(
        {
            dependency
            for action in action_by_id.values()
            for dependency in action.depends_on
            if dependency not in action_by_id
        }
    )
    if missing:
        raise ValueError(
            "plan action dependencies reference missing IDs: " + ", ".join(missing)
        )
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(action_id: str) -> None:
        if action_id in visited:
            return
        if action_id in visiting:
            raise ValueError(f"plan action dependency cycle includes {action_id}")
        visiting.add(action_id)
        for dependency in action_by_id[action_id].depends_on:
            visit(dependency)
        visiting.remove(action_id)
        visited.add(action_id)

    for action_id in sorted(action_by_id):
        visit(action_id)


def order_actions_by_dependencies(
    actions: Iterable[PlanAction],
) -> tuple[PlanAction, ...]:
    action_list = list(actions)
    validate_action_dependencies(action_list)
    original_index = {
        action.id: index for index, action in enumerate(action_list)
    }
    remaining = {
        action.id: len(action.depends_on) for action in action_list
    }
    dependents: dict[str, list[str]] = defaultdict(list)
    action_by_id = {action.id: action for action in action_list}
    for action in action_list:
        for dependency in action.depends_on:
            dependents[dependency].append(action.id)
    ready = sorted(
        (action.id for action in action_list if not action.depends_on),
        key=lambda action_id: (original_index[action_id], action_id),
    )
    ordered: list[PlanAction] = []
    while ready:
        action_id = ready.pop(0)
        ordered.append(action_by_id[action_id])
        for dependent_id in dependents[action_id]:
            remaining[dependent_id] -= 1
            if remaining[dependent_id] == 0:
                ready.append(dependent_id)
        ready.sort(key=lambda value: (original_index[value], value))
    if len(ordered) != len(action_list):
        raise ValueError("plan action dependency graph contains a cycle")
    return tuple(ordered)
