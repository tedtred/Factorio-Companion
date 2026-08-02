from __future__ import annotations

from collections import Counter
from typing import Any

from factorio_companion.capabilities.site_support import position_tile
from factorio_companion.capabilities.smelting_layout import SmeltingLayout
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.models import Position
from factorio_companion.planning.catalog import PrototypeCatalog


class SmeltingBuildWorkspace:
    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        catalog: PrototypeCatalog,
        layout: SmeltingLayout,
    ) -> None:
        self.mission = mission
        self.stage = stage
        self.catalog = catalog
        self.layout = layout
        self.actions: list[PlanAction] = []
        self.previews: list[dict[str, Any]] = []
        self.required: Counter[str] = Counter()
        self.occupied: set[tuple[int, int]] = set()
        self.belt_tiles: set[tuple[int, int]] = set()
        self.belt_items: dict[tuple[int, int], str] = {}
        self.belt_directions: dict[tuple[int, int], int] = {}
        self.egress_tiles: set[tuple[int, int]] = set()
        self.protected_endpoint_egress: set[tuple[int, int]] = set()
        self.input_runway_items: dict[tuple[int, int], str] = {}
        self.entity_at: dict[tuple[int, int], tuple[str, str]] = {}
        self.underground_types: dict[tuple[int, int], str] = {}
        self.underground_tunnels = {
            (tile[0], tile[1], axis)
            for value in layout.draft.context.get("blockers", [])
            if str(value.get("name", "")) == "underground-belt"
            for tile in (position_tile(Position.from_dict(value.get("position"))),)
            for axis in (0, 1)
        }
        self.output_contracts: list[dict[str, Any]] = []

    def reserve_machine(self, position: Position) -> None:
        spec = self.layout.draft.furnace_spec
        tile_x, tile_y = position_tile(position)
        machine_left = tile_x - spec.width // 2
        machine_top = tile_y - spec.height // 2
        self.occupied.update(
            (x, y)
            for x in range(machine_left, machine_left + spec.width)
            for y in range(machine_top, machine_top + spec.height)
        )

    def add_build(
        self,
        entity: str,
        position: Position,
        direction: int,
        role: str,
        block_id: str,
        *,
        recipe: str = "",
        depends_on: tuple[str, ...] = (),
        belt_to_ground_type: str = "",
    ) -> str:
        tile = position_tile(position)
        belt_item = (
            role.split(":", 1)[1]
            if entity in {"transport-belt", "underground-belt"} and ":" in role
            else ""
        )
        if tile in self.egress_tiles:
            raise MissionStrategyRequired(
                "smelting layout occupies reserved output egress at "
                f"{tile[0]},{tile[1]}"
            )
        runway_item = self.input_runway_items.get(tile)
        if runway_item is not None and belt_item != runway_item:
            raise MissionStrategyRequired(
                "smelting layout occupies the "
                f"{runway_item} input runway at {tile[0]},{tile[1]} "
                f"with {entity} for {role}"
            )
        existing = self.entity_at.get(tile)
        if existing is not None:
            if existing[0] != entity:
                raise MissionStrategyRequired(
                    f"smelting layout collision at {tile[0]},{tile[1]}: "
                    f"{existing[0]} conflicts with {entity}"
                )
            if (
                entity in {"transport-belt", "underground-belt"}
                and self.belt_items.get(tile, belt_item) != belt_item
            ):
                raise MissionStrategyRequired(
                    f"smelting material belts collide at {tile[0]},{tile[1]}"
                )
            if (
                entity == "underground-belt"
                and self.underground_types.get(tile, belt_to_ground_type)
                != belt_to_ground_type
            ):
                raise MissionStrategyRequired(
                    f"smelting underground endpoints collide at {tile[0]},{tile[1]}"
                )
            return existing[1]
        if tile in self.layout.draft.blocked_world:
            raise MissionStrategyRequired(
                f"existing structure blocks smelting at {tile[0]},{tile[1]}"
            )
        action_id = f"build-{len(self.actions):04d}-{entity}"
        payload: dict[str, Any] = {
            "entity": entity,
            "item": entity,
            "position": position.to_dict(),
            "direction": direction,
            "owner_player": self.mission.spec.owner_player,
            "block_id": block_id,
        }
        if recipe:
            payload["recipe"] = recipe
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
                idempotency_key=(f"{self.mission.spec.id}:{self.stage.id}:{action_id}"),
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
        self.entity_at[tile] = (entity, action_id)
        if entity in {"transport-belt", "underground-belt"}:
            self.belt_tiles.add(tile)
            self.belt_items[tile] = belt_item
            self.belt_directions[tile] = direction
            if belt_to_ground_type:
                self.underground_types[tile] = belt_to_ground_type
        else:
            self.occupied.add(tile)
        return action_id
