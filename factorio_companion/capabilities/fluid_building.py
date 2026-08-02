from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from factorio_companion.capabilities.site_support import position_tile
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.models import Position


@dataclass
class FluidBuildWorkspace:
    owner_player: int
    mission_id: str
    stage_id: str
    blocked_world: set[tuple[int, int]]
    collision_label: str = "fluid layout"
    blocked_label: str = "existing structure blocks fluid layout"
    actions: list[PlanAction] = field(default_factory=list)
    previews: list[dict[str, Any]] = field(default_factory=list)
    required: Counter[str] = field(default_factory=Counter)
    occupied: set[tuple[int, int]] = field(default_factory=set)
    belt_tiles: set[tuple[int, int]] = field(default_factory=set)
    entity_at: dict[tuple[int, int], tuple[str, str]] = field(default_factory=dict)
    underground_types: dict[tuple[int, int], str] = field(default_factory=dict)

    def add_build(
        self,
        entity: str,
        position: Position,
        direction: int,
        role: str,
        block_id: str,
        *,
        recipe: str = "",
        defer_recipe: bool = False,
        depends_on: tuple[str, ...] = (),
        belt_to_ground_type: str = "",
    ) -> str:
        tile = position_tile(position)
        existing = self.entity_at.get(tile)
        if existing is not None:
            self._validate_existing(
                tile,
                existing,
                entity,
                role,
                belt_to_ground_type,
            )
            return existing[1]
        if tile in self.blocked_world or tile in self.occupied:
            raise MissionStrategyRequired(
                f"{self.blocked_label} at {tile[0]},{tile[1]}"
            )
        action_id = f"build-{len(self.actions):04d}-{entity}"
        payload: dict[str, Any] = {
            "entity": entity,
            "item": entity,
            "position": position.to_dict(),
            "direction": int(direction),
            "owner_player": self.owner_player,
            "block_id": block_id,
        }
        if recipe:
            payload["recipe"] = recipe
            if defer_recipe:
                payload["defer_recipe"] = True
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
                idempotency_key=f"{self.mission_id}:{self.stage_id}:{action_id}",
            )
        )
        self.previews.append(
            {
                "name": entity,
                "position": position.to_dict(),
                "direction": int(direction),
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
        self.entity_at[tile] = (entity, action_id)
        if entity in {"transport-belt", "underground-belt"}:
            self.belt_tiles.add(tile)
            if belt_to_ground_type:
                self.underground_types[tile] = belt_to_ground_type
        else:
            self.occupied.add(tile)
        return action_id

    def reserve_footprint(self, position: Position, radius: int) -> None:
        tile_x, tile_y = position_tile(position)
        self.occupied.update(
            (x, y)
            for x in range(tile_x - radius, tile_x + radius + 1)
            for y in range(tile_y - radius, tile_y + radius + 1)
        )

    def _validate_existing(
        self,
        tile: tuple[int, int],
        existing: tuple[str, str],
        entity: str,
        role: str,
        belt_to_ground_type: str,
    ) -> None:
        if existing[0] != entity:
            raise MissionStrategyRequired(
                f"{self.collision_label} collision at {tile[0]},{tile[1]}: "
                f"{existing[0]} from {existing[1]} conflicts with "
                f"{entity} for {role}"
            )
        if (
            entity == "underground-belt"
            and self.underground_types.get(tile, belt_to_ground_type)
            != belt_to_ground_type
        ):
            raise MissionStrategyRequired(
                f"{self.collision_label} tried to reuse an underground belt "
                f"with another endpoint type at {tile[0]},{tile[1]}"
            )
