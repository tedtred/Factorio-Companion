from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.contracts.models.world import GoalSpec
from factorio_companion.geometry.routing import (
    belt_direction_offset,
    position_tile,
)
from factorio_companion.models import Position


@dataclass
class SolidLayoutState:
    goal: GoalSpec
    site_blocked: set[tuple[int, int]]
    actions: list[PlanAction] = field(default_factory=list)
    previews: list[dict[str, Any]] = field(default_factory=list)
    required: Counter[str] = field(default_factory=Counter)
    occupied: set[tuple[int, int]] = field(default_factory=set)
    underground_tunnels: set[tuple[int, int, int]] = field(default_factory=set)
    action_by_position: dict[tuple[int, int], str] = field(default_factory=dict)
    entity_by_position: dict[tuple[int, int], str] = field(default_factory=dict)
    action_ids_by_block: dict[str, list[str]] = field(
        default_factory=lambda: defaultdict(list)
    )
    belt_material_by_tile: dict[tuple[int, int], str] = field(default_factory=dict)
    belt_exit_materials: dict[tuple[int, int], set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )

    def add(
        self,
        entity: str,
        item: str,
        position: Position,
        direction: int,
        role: str,
        *,
        recipe: str = "",
        depends_on: Iterable[str] = (),
        block_id: str = "",
        flow_id: str = "",
        port_id: str = "",
        belt_to_ground_type: str = "",
        filter_item: str = "",
    ) -> str:
        position = Position(
            math.floor(position.x) + 0.5,
            math.floor(position.y) + 0.5,
        )
        key = position_tile(position)
        material_item = (
            role.split(":", 1)[1]
            if entity in {"transport-belt", "underground-belt"}
            and role.startswith(("input:", "route:"))
            and ":" in role
            else ""
        )
        belt_exit_tile: tuple[int, int] | None = None
        if entity == "transport-belt" and material_item:
            offset = belt_direction_offset(direction)
            if offset is not None:
                belt_exit_tile = (key[0] + offset[0], key[1] + offset[1])
                downstream_material = self.belt_material_by_tile.get(
                    belt_exit_tile,
                    "",
                )
                if downstream_material and downstream_material != material_item:
                    raise ValueError(
                        f"belt at {key[0]},{key[1]} carrying "
                        f"{material_item} points into {downstream_material}"
                    )
            incoming_materials = self.belt_exit_materials.get(key, set())
            if any(incoming != material_item for incoming in incoming_materials):
                raise ValueError(
                    f"belt at {key[0]},{key[1]} carrying "
                    f"{material_item} receives an incompatible belt"
                )
        if key in self.site_blocked:
            raise ValueError(f"existing structure blocks {entity} at {key[0]},{key[1]}")
        if key in self.occupied:
            if self.entity_by_position[key] != entity:
                existing_action = next(
                    (
                        action
                        for action in self.actions
                        if action.id == self.action_by_position.get(key)
                    ),
                    None,
                )
                existing_flow = (
                    existing_action.payload.get("flow_id") if existing_action else ""
                ) or "local"
                raise ValueError(
                    f"layout collision at {key[0]},{key[1]}: "
                    f"{self.entity_by_position[key]} ({existing_flow}) "
                    f"conflicts with {entity} ({flow_id or role})"
                )
            existing_action = next(
                action
                for action in self.actions
                if action.id == self.action_by_position[key]
            )
            existing_material = str(existing_action.payload.get("material_item", ""))
            if (
                entity == "transport-belt"
                and material_item
                and existing_material
                and material_item != existing_material
            ):
                raise ValueError(
                    f"belt tile {key[0]},{key[1]} mixes "
                    f"{existing_material} with {material_item}"
                )
            return self.action_by_position[key]
        action_id = f"build-{len(self.actions)}-{entity}"
        payload: dict[str, Any] = {
            "entity": entity,
            "item": item,
            "position": position.to_dict(),
            "direction": direction,
            "owner_player": self.goal.player_index,
        }
        if recipe:
            payload["recipe"] = recipe
        if block_id:
            payload["block_id"] = block_id
        if flow_id:
            payload["flow_id"] = flow_id
        if port_id:
            payload["port_id"] = port_id
        if material_item:
            payload["material_item"] = material_item
        if belt_to_ground_type:
            payload["belt_to_ground_type"] = belt_to_ground_type
        if filter_item:
            payload["filter_item"] = filter_item
        self.actions.append(
            PlanAction(
                id=action_id,
                type="build",
                description=(
                    f"Build {entity}" + (f" for {recipe}." if recipe else ".")
                ),
                payload=payload,
                preconditions=(
                    "approved_revision",
                    "reserved_area",
                    "reserved_item",
                ),
                depends_on=tuple(dict.fromkeys(depends_on)),
                idempotency_key=f"{self.goal.id}:{action_id}",
            )
        )
        self.previews.append(
            {
                "name": entity,
                "position": position.to_dict(),
                "direction": direction,
                "role": role,
                "block_id": block_id,
                "flow_id": flow_id,
                "port_id": port_id,
                **(
                    {"belt_to_ground_type": belt_to_ground_type}
                    if belt_to_ground_type
                    else {}
                ),
                **({"filter_item": filter_item} if filter_item else {}),
            }
        )
        self.required[item] += 1
        self.occupied.add(key)
        self.action_by_position[key] = action_id
        self.entity_by_position[key] = entity
        if entity == "transport-belt" and material_item:
            self.belt_material_by_tile[key] = material_item
            if belt_exit_tile is not None:
                self.belt_exit_materials[belt_exit_tile].add(material_item)
        if block_id:
            self.action_ids_by_block[block_id].append(action_id)
        return action_id
