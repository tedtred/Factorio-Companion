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
    dependency_depths = {action.id: 0 for action in actions}
    remaining_dependencies = {action.id: len(action.depends_on) for action in actions}
    dependents: dict[str, list[str]] = defaultdict(list)
    for action in actions:
        for dependency in action.depends_on:
            dependents[dependency].append(action.id)
    ready_ids = sorted(
        action_id for action_id, count in remaining_dependencies.items() if count == 0
    )
    while ready_ids:
        next_ready_ids: list[str] = []
        for action_id in ready_ids:
            for dependent_id in sorted(dependents[action_id]):
                dependency_depths[dependent_id] = max(
                    dependency_depths[dependent_id],
                    dependency_depths[action_id] + 1,
                )
                remaining_dependencies[dependent_id] -= 1
                if remaining_dependencies[dependent_id] == 0:
                    next_ready_ids.append(dependent_id)
        ready_ids = sorted(next_ready_ids)

    positioned_actions = [
        action for action in actions if action.payload.get("position")
    ]
    missing_positions = [
        action.id for action in actions if not action.payload.get("position")
    ]
    if missing_positions:
        raise ValueError(
            "work-package actions require physical positions: "
            + ", ".join(sorted(missing_positions))
        )
    anchor_actions = [
        action
        for action in positioned_actions
        if action.type in {"build", "launch_rocket"} and action.payload.get("position")
    ]
    if not anchor_actions:
        anchor_actions = positioned_actions
    if not anchor_actions:
        return []
    positions = [
        Position.from_dict(action.payload.get("position")) for action in anchor_actions
    ]
    span_x = max(position.x for position in positions) - min(
        position.x for position in positions
    )
    span_y = max(position.y for position in positions) - min(
        position.y for position in positions
    )
    count = min(max(1, package_count), len(anchor_actions))
    block_groups: dict[str, list[PlanAction]] = defaultdict(list)
    unassigned: list[PlanAction] = []
    for action in positioned_actions:
        block_id = str(action.payload.get("block_id", ""))
        if block_id:
            block_groups[block_id].append(action)
        else:
            unassigned.append(action)

    if block_groups and len(block_groups) < count:
        block_groups = {}
        unassigned = []
    if block_groups:
        count = min(count, len(block_groups))
    groups: list[list[PlanAction]] = [[] for _ in range(count)]
    if block_groups:
        ordered_blocks = sorted(
            block_groups,
            key=lambda block_id: (
                sum(
                    (
                        Position.from_dict(action.payload["position"]).x
                        if span_x >= span_y
                        else Position.from_dict(action.payload["position"]).y
                    )
                    for action in block_groups[block_id]
                )
                / len(block_groups[block_id]),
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
                remaining_packages = count - package_index - 1
                minimum_end = start + 1
                maximum_end = len(ordered_blocks) - remaining_packages
                target_weight = prefix_weights[-1] * (package_index + 1) / count
                end = min(
                    range(minimum_end, maximum_end + 1),
                    key=lambda candidate: (
                        abs(prefix_weights[candidate] - target_weight),
                        candidate,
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
                    min(
                        (
                            position_distance(
                                position,
                                Position.from_dict(value.payload["position"]),
                            )
                            for value in groups[index]
                        ),
                        default=math.inf,
                    ),
                    index,
                ),
            )
            groups[package_index].append(action)
    else:
        positioned_actions.sort(
            key=lambda action: (
                Position.from_dict(action.payload["position"]).x
                if span_x >= span_y
                else Position.from_dict(action.payload["position"]).y,
                Position.from_dict(action.payload["position"]).y
                if span_x >= span_y
                else Position.from_dict(action.payload["position"]).x,
                action.id,
            )
        )
        for index in range(count):
            start = math.floor(index * len(positioned_actions) / count)
            end = math.floor((index + 1) * len(positioned_actions) / count)
            groups[index].extend(positioned_actions[start:end])

    packages: list[WorkPackage] = []
    dependent_counts: Counter[str] = Counter(
        dependency for action in positioned_actions for dependency in action.depends_on
    )
    for index, group in enumerate(groups, start=1):
        ordered: list[PlanAction] = []
        remaining = list(group)
        group_ids = {action.id for action in group}
        completed_ids: set[str] = set()
        cursor = origin
        preferred_external_dependencies: tuple[str, ...] = ()
        preferred_cohesion_key = ""

        def external_dependencies(action: PlanAction) -> tuple[str, ...]:
            return tuple(
                sorted(
                    dependency
                    for dependency in action.depends_on
                    if dependency not in group_ids
                )
            )

        def cohesion_key(action: PlanAction) -> str:
            return str(
                action.payload.get("flow_id")
                or action.payload.get("block_id")
                or ""
            )

        while remaining:
            ready = [
                action
                for action in remaining
                if all(
                    dependency not in group_ids or dependency in completed_ids
                    for dependency in action.depends_on
                )
            ]
            if not ready:
                raise ValueError(
                    f"package-{index} contains an unsatisfied dependency cycle"
                )
            ready.sort(
                key=lambda action: (
                    external_dependencies(action)
                    != preferred_external_dependencies,
                    bool(preferred_cohesion_key)
                    and cohesion_key(action) != preferred_cohesion_key,
                    dependency_depths[action.id],
                    sum(
                        dependency not in group_ids for dependency in action.depends_on
                    ),
                    -dependent_counts[action.id],
                    int(action.payload.get("graph_depth", 0)),
                    position_distance(
                        cursor, Position.from_dict(action.payload["position"])
                    ),
                    action.id,
                )
            )
            action = ready[0]
            remaining.remove(action)
            ordered.append(action)
            completed_ids.add(action.id)
            cursor = Position.from_dict(action.payload["position"])
            preferred_external_dependencies = external_dependencies(action)
            preferred_cohesion_key = cohesion_key(action)
        manifest: Counter[str] = Counter()
        for action in ordered:
            if action.type == "build":
                item = str(action.payload.get("item") or action.payload.get("entity"))
                manifest[item] += 1
            elif action.type == "fuel_train":
                item = str(action.payload.get("item") or "coal")
                manifest[item] += max(
                    1,
                    int(action.payload.get("count") or 100),
                )
        batches: list[tuple[str, ...]] = []
        current: list[str] = []
        current_counts: Counter[str] = Counter()
        current_external_dependencies: tuple[str, ...] = ()
        for action in ordered:
            external_dependencies = tuple(
                sorted(
                    dependency
                    for dependency in action.depends_on
                    if dependency not in group_ids
                )
            )
            if current and external_dependencies != current_external_dependencies:
                batches.append(tuple(current))
                current = []
                current_counts.clear()
            if not current:
                current_external_dependencies = external_dependencies
            item = str(action.payload.get("item") or action.payload.get("entity"))
            candidate_counts = current_counts.copy()
            if action.type == "build":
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
                current_external_dependencies = external_dependencies
            current.append(action.id)
            if action.type == "build":
                current_counts[item] += 1
            elif action.type == "fuel_train":
                current_counts[item] += max(
                    1,
                    int(action.payload.get("count") or 100),
                )
        if current:
            batches.append(tuple(current))
        packages.append(
            WorkPackage(
                id=f"package-{index}",
                action_ids=tuple(action.id for action in ordered),
                required_items=dict(manifest),
                supply_batches=tuple(batches),
            )
        )
    return packages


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
