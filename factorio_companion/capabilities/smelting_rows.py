from __future__ import annotations

import math
from dataclasses import dataclass

from factorio_companion.capabilities.site_support import (
    SMELTING_INPUT_APPROACH_RUNWAY,
    SMELTING_OUTPUT_EGRESS_RUNWAY,
    position_tile,
)
from factorio_companion.capabilities.smelting_actions import (
    SmeltingBuildWorkspace,
)
from factorio_companion.capabilities.smelting_layout import SmeltingLayout
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.models import Direction, Position


@dataclass(frozen=True)
class SmeltingRows:
    row_starts: dict[str, Position]
    common_input_x: float
    coal_trunk_x: float
    coal_row_ys: tuple[int, ...]
    coal_trunk_ys: tuple[int, ...]


def _emit_row_belts(
    layout: SmeltingLayout,
    workspace: SmeltingBuildWorkspace,
    output_item: str,
    row_start: Position,
    row_center_y: float,
    output_y: float,
) -> tuple[dict[int, str], dict[int, str], dict[int, str]]:
    draft = layout.draft
    input_item = draft.row_inputs[output_item]
    input_y = row_start.y
    coal_y = input_y - 1
    common_input_x = math.floor(layout.anchor_x) + 0.5 + draft.common_input_offset
    input_belts: dict[int, str] = {}
    for tile_x in range(math.floor(row_start.x), math.floor(common_input_x) + 1):
        input_belts[tile_x] = workspace.add_build(
            "transport-belt",
            Position(tile_x + 0.5, input_y),
            Direction.WEST,
            f"input-belt:{input_item}",
            f"smelting-{input_item}",
        )
    coal_belts: dict[int, str] = {}
    for tile_x in range(math.floor(row_start.x) - 1, math.floor(common_input_x) + 1):
        coal_belts[tile_x] = workspace.add_build(
            "transport-belt",
            Position(tile_x + 0.5, coal_y),
            Direction.WEST,
            "fuel-belt:coal",
            f"smelting-coal-row-{output_item}",
        )
    output_belts: dict[int, str] = {}
    if not draft.compact_direct_outputs:
        for lanes, collector_offset in zip(
            draft.output_lane_offsets[output_item],
            draft.output_collector_offsets[output_item],
            strict=True,
        ):
            for tile_x in range(
                math.floor(row_start.x + lanes[0]),
                math.floor(row_start.x + collector_offset) + 1,
            ):
                output_belts[tile_x] = workspace.add_build(
                    "transport-belt",
                    Position(tile_x + 0.5, output_y),
                    Direction.EAST,
                    f"output-belt:{output_item}",
                    f"smelting-output-{output_item}",
                )
    return input_belts, coal_belts, output_belts


def _emit_row_machines(
    layout: SmeltingLayout,
    workspace: SmeltingBuildWorkspace,
    output_item: str,
    row_center_y: float,
    input_belts: dict[int, str],
    coal_belts: dict[int, str],
    output_belts: dict[int, str],
) -> list[tuple[str, str, Position, int]]:
    draft = layout.draft
    base_x = math.floor(layout.anchor_x) + 0.5
    output_inserter_offset = 1 if draft.even_furnace else 2
    lane_offsets = tuple(
        offset for group in draft.output_lane_offsets[output_item] for offset in group
    )
    direct_output_inserters: list[tuple[str, str, Position, int]] = []
    for index, lane_offset in enumerate(lane_offsets):
        lane = Position(base_x + lane_offset, row_center_y)
        center = lane.offset(-0.5, -0.5) if draft.even_furnace else lane
        block_id = f"smelting-{output_item}-{index + 1:02d}"
        workspace.reserve_machine(center)
        furnace = workspace.add_build(
            draft.furnace_name,
            center,
            Direction.NORTH,
            f"furnace:{output_item}",
            block_id,
            recipe=output_item,
        )
        feed_belt = input_belts[math.floor(lane.x)]
        workspace.add_build(
            "inserter",
            lane.offset(0, -2),
            Direction.NORTH,
            f"feed:{draft.row_inputs[output_item]}",
            block_id,
            depends_on=(furnace, feed_belt),
        )
        fuel_belt = coal_belts[math.floor(lane.x - 1)]
        workspace.add_build(
            "long-handed-inserter",
            lane.offset(-1, -2),
            Direction.NORTH,
            "fuel:coal",
            block_id,
            depends_on=(furnace, fuel_belt),
        )
        dependencies = [furnace]
        if not draft.compact_direct_outputs:
            dependencies.append(output_belts[math.floor(lane.x)])
        inserter_position = lane.offset(0, output_inserter_offset)
        inserter_direction = Direction.NORTH
        direct_output_inserters.append(
            (
                workspace.add_build(
                    "inserter",
                    inserter_position,
                    inserter_direction,
                    f"output:{output_item}",
                    block_id,
                    depends_on=tuple(dependencies),
                ),
                "inserter",
                inserter_position,
                inserter_direction,
            )
        )
    return direct_output_inserters


def _append_output_registration(
    workspace: SmeltingBuildWorkspace,
    output_item: str,
    collector_index: int,
    per_chest_rate: float,
    block_id: str,
    chest_position: Position,
    chest_action: str,
    source_entity: str,
    source_position: Position,
    source_direction: int,
) -> None:
    mission = workspace.mission
    stage = workspace.stage
    endpoint_id = (
        f"fc-mission-input-{mission.spec.id}-{stage.id}-{output_item}-"
        f"{collector_index + 1:02d}"
    )
    register_id = f"register-{output_item}-{collector_index + 1:02d}"
    egress_direction = Direction.SOUTH
    egress_inserter_position = chest_position.offset(0, 1)
    egress_belt_position = chest_position.offset(0, 2)
    payload = {
        "endpoint_id": endpoint_id,
        "entity": workspace.layout.draft.chest_name,
        "item": output_item,
        "rate_per_minute": per_chest_rate,
        "position": chest_position.to_dict(),
        "owner_player": mission.spec.owner_player,
        "block_id": block_id,
        "source_mode": "managed_output_buffer",
        "source_entity": source_entity,
        "source_position": source_position.to_dict(),
        "source_direction": source_direction,
        "egress_direction": egress_direction,
        "egress_inserter_position": egress_inserter_position.to_dict(),
        "egress_belt_position": egress_belt_position.to_dict(),
    }
    workspace.actions.append(
        PlanAction(
            register_id,
            "register_input",
            f"Register {output_item} smelting buffer.",
            payload,
            depends_on=(chest_action,),
            idempotency_key=f"{mission.spec.id}:{stage.id}:{register_id}",
        )
    )
    workspace.output_contracts.append(
        {
            key: value
            for key, value in payload.items()
            if key not in {"entity", "owner_player", "block_id"}
        }
    )


def _emit_collectors(
    layout: SmeltingLayout,
    workspace: SmeltingBuildWorkspace,
    output_item: str,
    row_center_y: float,
    output_y: float,
    output_belts: dict[int, str],
    direct_output_inserters: list[tuple[str, str, Position, int]],
) -> None:
    draft = layout.draft
    base_x = math.floor(layout.anchor_x) + 0.5
    output_belt_offset = (1 if draft.even_furnace else 2) + 1
    for collector_index, collector_offset in enumerate(
        draft.output_collector_offsets[output_item]
    ):
        collector_x = base_x + collector_offset
        per_chest_rate = draft.output_contract_rates[output_item][collector_index]
        block_id = f"smelting-{output_item}-buffer-{collector_index + 1:02d}"
        if draft.compact_direct_outputs:
            collector_inserter, source_entity, source_position, source_direction = (
                direct_output_inserters[collector_index]
            )
            chest_position = Position(collector_x, row_center_y + output_belt_offset)
        else:
            source_entity = draft.collector_inserter_name
            source_position = Position(collector_x, output_y + 1)
            source_direction = Direction.NORTH
            collector_inserter = workspace.add_build(
                source_entity,
                source_position,
                source_direction,
                f"collect:{output_item}",
                block_id,
                depends_on=(output_belts[math.floor(collector_x)],),
            )
            chest_position = Position(collector_x, output_y + 2)
        chest_action = workspace.add_build(
            draft.chest_name,
            chest_position,
            Direction.NORTH,
            f"buffer:{output_item}",
            block_id,
            depends_on=(collector_inserter,),
        )
        output_egress_tiles = {
            position_tile(chest_position.offset(0, distance))
            for distance in range(1, SMELTING_OUTPUT_EGRESS_RUNWAY + 1)
        }
        unavailable = output_egress_tiles & (
            draft.blocked_world
            | workspace.occupied
            | workspace.belt_tiles
            | workspace.egress_tiles
            | set(workspace.input_runway_items)
        )
        if unavailable:
            blocked_tile = min(unavailable)
            raise MissionStrategyRequired(
                "smelting output has no reserved egress runway at "
                f"{blocked_tile[0]},{blocked_tile[1]}"
            )
        workspace.egress_tiles.update(output_egress_tiles)
        if not draft.batch_production:
            _append_output_registration(
                workspace,
                output_item,
                collector_index,
                per_chest_rate,
                block_id,
                chest_position,
                chest_action,
                source_entity,
                source_position,
                source_direction,
            )


def _emit_row(
    layout: SmeltingLayout,
    workspace: SmeltingBuildWorkspace,
    output_item: str,
) -> tuple[Position, str]:
    draft = layout.draft
    base_x = math.floor(layout.anchor_x) + 0.5
    common_input_x = base_x + draft.common_input_offset
    row_center_y = layout.row_y + draft.row_offsets[output_item]
    row_start = Position(base_x, row_center_y - 3)
    output_y = row_center_y + (1 if draft.even_furnace else 2) + 1
    input_belts, coal_belts, output_belts = _emit_row_belts(
        layout, workspace, output_item, row_start, row_center_y, output_y
    )
    direct_output_inserters = _emit_row_machines(
        layout,
        workspace,
        output_item,
        row_center_y,
        input_belts,
        coal_belts,
        output_belts,
    )
    _emit_collectors(
        layout,
        workspace,
        output_item,
        row_center_y,
        output_y,
        output_belts,
        direct_output_inserters,
    )
    return row_start, coal_belts[math.floor(common_input_x)]


def _reserve_input_runways(
    layout: SmeltingLayout,
    workspace: SmeltingBuildWorkspace,
    row_starts: dict[str, Position],
    common_input_x: float,
) -> None:
    for output_item in layout.draft.ordered_outputs:
        input_item = layout.draft.row_inputs[output_item]
        target = Position(common_input_x, row_starts[output_item].y)
        for distance in range(1, SMELTING_INPUT_APPROACH_RUNWAY + 1):
            for lateral in (-1, 0, 1):
                tile = position_tile(target.offset(lateral, distance))
                if tile in workspace.entity_at:
                    raise MissionStrategyRequired(
                        f"smelting {input_item} input runway is occupied at "
                        f"{tile[0]},{tile[1]}"
                    )
                workspace.input_runway_items[tile] = input_item


def _emit_coal_distribution(
    layout: SmeltingLayout,
    workspace: SmeltingBuildWorkspace,
    row_starts: dict[str, Position],
    common_input_x: float,
    coal_row_belt_actions: dict[str, str],
) -> tuple[float, tuple[int, ...], tuple[int, ...]]:
    draft = layout.draft
    coal_trunk_x = common_input_x + 2
    coal_row_ys = tuple(
        sorted(
            math.floor(row_starts[output_item].y) - 1
            for output_item in draft.ordered_outputs
        )
    )
    sources = [
        endpoint for endpoint in draft.relevant_endpoints if endpoint.item == "coal"
    ]
    if not sources:
        raise MissionStrategyRequired("smelting requires a registered coal endpoint")
    coal_source_y = sum(endpoint.position.y for endpoint in sources) / len(sources)
    flows_south = coal_source_y <= (coal_row_ys[0] + coal_row_ys[-1]) / 2
    trunk_ys = tuple(
        range(coal_row_ys[0], coal_row_ys[-1] + 1)
        if flows_south
        else range(coal_row_ys[-1], coal_row_ys[0] - 1, -1)
    )
    trunk_actions: dict[int, str] = {}
    previous = ""
    for trunk_y in trunk_ys:
        trunk_actions[trunk_y] = workspace.add_build(
            "transport-belt",
            Position(coal_trunk_x, trunk_y + 0.5),
            Direction.SOUTH if flows_south else Direction.NORTH,
            "coal-trunk:coal",
            "smelting-coal-trunk",
            depends_on=((previous,) if previous else ()),
        )
        previous = trunk_actions[trunk_y]
    for output_item in draft.ordered_outputs:
        coal_y = math.floor(row_starts[output_item].y) - 1
        workspace.add_build(
            "inserter",
            Position(common_input_x + 1, coal_y + 0.5),
            Direction.EAST,
            f"coal-feed:{output_item}",
            f"smelting-coal-feed-{output_item}",
            depends_on=(
                trunk_actions[coal_y],
                coal_row_belt_actions[output_item],
            ),
        )
    return coal_trunk_x, coal_row_ys, trunk_ys


def emit_smelting_rows(
    layout: SmeltingLayout,
    workspace: SmeltingBuildWorkspace,
) -> SmeltingRows:
    base_x = math.floor(layout.anchor_x) + 0.5
    common_input_x = base_x + layout.draft.common_input_offset
    row_starts: dict[str, Position] = {}
    coal_row_belt_actions: dict[str, str] = {}
    for output_item in layout.draft.ordered_outputs:
        row_start, coal_action = _emit_row(layout, workspace, output_item)
        row_starts[output_item] = row_start
        coal_row_belt_actions[output_item] = coal_action
    _reserve_input_runways(layout, workspace, row_starts, common_input_x)
    coal_trunk_x, coal_row_ys, coal_trunk_ys = _emit_coal_distribution(
        layout,
        workspace,
        row_starts,
        common_input_x,
        coal_row_belt_actions,
    )
    return SmeltingRows(
        row_starts,
        common_input_x,
        coal_trunk_x,
        coal_row_ys,
        coal_trunk_ys,
    )
