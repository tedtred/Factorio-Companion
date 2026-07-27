from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .models import (
    BridgeEvent,
    BuildIntent,
    BuildPlan,
    Direction,
    EntityGhost,
    MapTag,
    MissingItem,
    Position,
    TileGhost,
    WorldSnapshot,
)


BLUE_SCIENCE_TECHS = [
    "automation",
    "logistics",
    "electronics",
    "steel-processing",
    "engine",
    "oil-processing",
    "sulfur-processing",
    "chemical-science-pack",
]


@dataclass(frozen=True)
class BlockSpec:
    name: str
    origin: Position
    description: str


class BlueSciencePlanner:
    def plan(self, event: BridgeEvent, snapshot: WorldSnapshot, intent: BuildIntent) -> BuildPlan:
        player = snapshot.player_for_event(event)
        if player is None:
            raise ValueError("cannot plan without a connected player snapshot")

        anchor = _snap_to_grid(player.position.offset(24, 0), 4)
        ghosts: list[EntityGhost] = []
        tiles: list[TileGhost] = []
        tags: list[MapTag] = []

        blocks = [
            BlockSpec("Power", anchor.offset(0, 0), "Steam power and starter poles"),
            BlockSpec("Smelting", anchor.offset(0, 20), "Iron, copper, and steel starter smelting"),
            BlockSpec("Mall", anchor.offset(34, 20), "Gears, belts, inserters, circuits, and pipes"),
            BlockSpec("Science", anchor.offset(0, 50), "Red/green science and labs"),
            BlockSpec("Oil", anchor.offset(48, 0), "Oil refining, sulfur, plastic, and engines"),
            BlockSpec("Blue Science", anchor.offset(48, 50), "Chemical science pack assemblers"),
            BlockSpec("Defense", anchor.offset(-16, 12), "Defensive walls and turrets only"),
        ]

        for block in blocks:
            tags.append(MapTag(f"FC: {block.name} - {block.description}", block.origin))

        ghosts.extend(_power_block(blocks[0].origin))
        ghosts.extend(_smelting_block(blocks[1].origin))
        ghosts.extend(_mall_block(blocks[2].origin))
        ghosts.extend(_science_block(blocks[3].origin))
        ghosts.extend(_oil_block(blocks[4].origin))
        ghosts.extend(_blue_science_block(blocks[5].origin))
        ghosts.extend(_defense_block(blocks[6].origin))
        tiles.extend(_concrete_outline(anchor.offset(-18, -4), width=92, height=76))

        researched = snapshot.researched_technologies(player.force)
        missing_techs = [tech for tech in BLUE_SCIENCE_TECHS if tech not in researched]
        missing_items = _estimate_missing_items(ghosts, player.inventory)
        plan_id = f"fc-blue-{event.id}"

        return BuildPlan(
            id=plan_id,
            title=intent.title,
            summary=(
                "Approval-gated modular starter base to reach blue science on Nauvis. "
                "The companion will place ghosts and map tags only; players and construction robots provide all materials."
            ),
            target_player=player.index,
            force=player.force,
            surface=player.surface,
            anchor=anchor,
            entity_ghosts=ghosts,
            tile_ghosts=tiles,
            tags=tags,
            missing_items=missing_items,
            prerequisites=missing_techs,
            risks=[
                "Oil patches may not be inside the planned oil block; move pumpjack ghosts to discovered crude oil.",
                "Assembler ghosts cannot carry recipe settings in this v1 executor; set recipes after construction.",
                "Enemy handling is defensive only; expansion attacks remain manual.",
            ],
            required_player_actions=[
                "Approve the plan in game before ghosts are placed.",
                "Move oil extraction ghosts if crude oil is not near the oil block.",
                "Set recipes on assemblers and chemical plants after they are built.",
                "Supply normal materials and construction coverage; the companion does not spawn items.",
            ],
        )


def _snap_to_grid(position: Position, grid: int) -> Position:
    return Position(round(position.x / grid) * grid, round(position.y / grid) * grid)


def _entity(name: str, origin: Position, dx: float, dy: float, direction: int = Direction.NORTH, role: str = "") -> EntityGhost:
    return EntityGhost(name=name, position=origin.offset(dx, dy), direction=direction, role=role)


def _line(
    name: str,
    origin: Position,
    start_x: float,
    start_y: float,
    count: int,
    step_x: float,
    step_y: float,
    direction: int = Direction.NORTH,
    role: str = "",
) -> list[EntityGhost]:
    return [_entity(name, origin, start_x + i * step_x, start_y + i * step_y, direction, role) for i in range(count)]


def _power_block(origin: Position) -> list[EntityGhost]:
    ghosts = [
        _entity("offshore-pump", origin, 0, 0, Direction.EAST, "water"),
        _entity("boiler", origin, 3, 0, Direction.EAST, "power"),
        _entity("boiler", origin, 5, 0, Direction.EAST, "power"),
        _entity("steam-engine", origin, 8, -1, Direction.EAST, "power"),
        _entity("steam-engine", origin, 11, -1, Direction.EAST, "power"),
        _entity("steam-engine", origin, 8, 1, Direction.EAST, "power"),
        _entity("steam-engine", origin, 11, 1, Direction.EAST, "power"),
        _entity("small-electric-pole", origin, 4, -2, role="power-pole"),
        _entity("small-electric-pole", origin, 10, -2, role="power-pole"),
        _entity("small-electric-pole", origin, 14, 0, role="power-pole"),
    ]
    ghosts.extend(_line("pipe", origin, 1, 0, 2, 1, 0, role="water"))
    ghosts.extend(_line("transport-belt", origin, 2, 3, 8, 1, 0, Direction.EAST, "coal-feed"))
    ghosts.extend(_line("inserter", origin, 3, 2, 2, 2, 0, Direction.NORTH, "coal-feed"))
    return ghosts


def _smelting_block(origin: Position) -> list[EntityGhost]:
    ghosts: list[EntityGhost] = []
    for row, role in enumerate(["iron", "copper", "steel"]):
        y = row * 6
        ghosts.extend(_line("stone-furnace", origin, 0, y, 4, 2, 0, role=f"{role}-smelting"))
        ghosts.extend(_line("transport-belt", origin, -1, y - 2, 10, 1, 0, Direction.EAST, f"{role}-ore"))
        ghosts.extend(_line("transport-belt", origin, -1, y + 2, 10, 1, 0, Direction.EAST, f"{role}-plate"))
        ghosts.extend(_line("inserter", origin, 0, y - 1, 4, 2, 0, Direction.SOUTH, f"{role}-input"))
        ghosts.extend(_line("inserter", origin, 0, y + 1, 4, 2, 0, Direction.SOUTH, f"{role}-output"))
        ghosts.extend(_line("small-electric-pole", origin, 1, y + 3, 2, 4, 0, role="smelting-power"))
    return ghosts


def _mall_block(origin: Position) -> list[EntityGhost]:
    ghosts = []
    recipes = [
        ("assembling-machine-1", "gears"),
        ("assembling-machine-1", "transport-belts"),
        ("assembling-machine-1", "inserters"),
        ("assembling-machine-1", "pipes"),
        ("assembling-machine-2", "electronic-circuits"),
        ("assembling-machine-2", "advanced-circuits"),
    ]
    for index, (name, role) in enumerate(recipes):
        x = (index % 3) * 5
        y = (index // 3) * 6
        ghosts.append(_entity(name, origin, x, y, role=role))
        ghosts.append(_entity("inserter", origin, x - 1, y, Direction.EAST, role=f"{role}-input"))
        ghosts.append(_entity("inserter", origin, x + 2, y, Direction.WEST, role=f"{role}-output"))
        ghosts.append(_entity("small-electric-pole", origin, x + 1, y + 2, role="mall-power"))
    ghosts.extend(_line("transport-belt", origin, -3, -2, 14, 1, 0, Direction.EAST, "mall-input-bus"))
    ghosts.extend(_line("transport-belt", origin, -3, 4, 14, 1, 0, Direction.EAST, "mall-output-bus"))
    ghosts.extend(_line("pipe", origin, 0, 12, 6, 1, 0, role="pipe-buffer"))
    return ghosts


def _science_block(origin: Position) -> list[EntityGhost]:
    ghosts = [
        _entity("assembling-machine-1", origin, 0, 0, role="automation-science"),
        _entity("assembling-machine-1", origin, 5, 0, role="logistic-science"),
        _entity("assembling-machine-1", origin, 10, 0, role="military-buffer"),
        _entity("lab", origin, 1, 8, role="lab"),
        _entity("lab", origin, 4, 8, role="lab"),
        _entity("lab", origin, 7, 8, role="lab"),
    ]
    ghosts.extend(_line("transport-belt", origin, -2, 3, 12, 1, 0, Direction.EAST, "science-output"))
    ghosts.extend(_line("transport-belt", origin, -2, 6, 12, 1, 0, Direction.EAST, "lab-feed"))
    ghosts.extend(_line("inserter", origin, 0, 2, 3, 5, 0, Direction.SOUTH, "science-output"))
    ghosts.extend(_line("inserter", origin, 1, 6, 4, 3, 0, Direction.SOUTH, "lab-input"))
    ghosts.extend(_line("small-electric-pole", origin, 2, 4, 4, 4, 0, role="science-power"))
    return ghosts


def _oil_block(origin: Position) -> list[EntityGhost]:
    ghosts = [
        _entity("pumpjack", origin, 0, 0, role="crude-oil-source"),
        _entity("oil-refinery", origin, 8, 0, Direction.EAST, "oil-processing"),
        _entity("chemical-plant", origin, 18, -4, Direction.EAST, "sulfur"),
        _entity("chemical-plant", origin, 18, 2, Direction.EAST, "plastic"),
        _entity("chemical-plant", origin, 18, 8, Direction.EAST, "sulfuric-acid"),
        _entity("assembling-machine-2", origin, 30, -2, role="engine-units"),
        _entity("assembling-machine-2", origin, 30, 4, role="advanced-circuits"),
        _entity("storage-tank", origin, 12, 8, role="petroleum-buffer"),
    ]
    ghosts.extend(_line("pipe", origin, 3, 0, 4, 1, 0, role="crude-pipe"))
    ghosts.extend(_line("pipe", origin, 13, -2, 4, 1, 0, role="petroleum-pipe"))
    ghosts.extend(_line("pipe", origin, 13, 4, 4, 1, 0, role="water-chemical-pipe"))
    ghosts.extend(_line("small-electric-pole", origin, 2, -3, 6, 4, 0, role="oil-power"))
    ghosts.extend(_line("transport-belt", origin, 24, -6, 10, 1, 0, Direction.EAST, "oil-solids-output"))
    ghosts.extend(_line("inserter", origin, 29, -4, 2, 0, 6, Direction.WEST, "machine-input"))
    return ghosts


def _blue_science_block(origin: Position) -> list[EntityGhost]:
    ghosts = []
    for index in range(2):
        x = index * 5
        ghosts.append(_entity("assembling-machine-2", origin, x, 0, role="chemical-science-pack"))
        ghosts.append(_entity("inserter", origin, x - 1, 0, Direction.EAST, "blue-science-input"))
        ghosts.append(_entity("inserter", origin, x + 2, 0, Direction.WEST, "blue-science-output"))
        ghosts.append(_entity("small-electric-pole", origin, x + 1, 2, role="blue-science-power"))
    ghosts.extend(_line("transport-belt", origin, -3, -2, 14, 1, 0, Direction.EAST, "blue-science-ingredients"))
    ghosts.extend(_line("transport-belt", origin, -3, 3, 14, 1, 0, Direction.EAST, "blue-science-output"))
    ghosts.extend(_line("pipe", origin, -3, 5, 14, 1, 0, role="sulfur-fluid-lane"))
    return ghosts


def _defense_block(origin: Position) -> list[EntityGhost]:
    ghosts: list[EntityGhost] = []
    ghosts.extend(_line("wall", origin, 0, 0, 10, 1, 0, role="defense-wall"))
    ghosts.extend(_line("wall", origin, 0, 8, 10, 1, 0, role="defense-wall"))
    ghosts.extend(_line("gun-turret", origin, 2, 4, 3, 3, 0, role="defense-turret"))
    ghosts.extend(_line("transport-belt", origin, 1, 6, 8, 1, 0, Direction.EAST, "ammo-feed"))
    ghosts.extend(_line("inserter", origin, 2, 5, 3, 3, 0, Direction.NORTH, "ammo-loader"))
    ghosts.extend(_line("small-electric-pole", origin, 2, 2, 3, 3, 0, role="defense-power"))
    return ghosts


def _concrete_outline(origin: Position, width: int, height: int) -> list[TileGhost]:
    tiles: list[TileGhost] = []
    for x in range(0, width, 4):
        tiles.append(TileGhost("stone-path", origin.offset(x, 0)))
        tiles.append(TileGhost("stone-path", origin.offset(x, height - 1)))
    for y in range(4, height - 1, 4):
        tiles.append(TileGhost("stone-path", origin.offset(0, y)))
        tiles.append(TileGhost("stone-path", origin.offset(width - 1, y)))
    return tiles


def _estimate_missing_items(ghosts: list[EntityGhost], inventory: dict[str, int]) -> list[MissingItem]:
    required = Counter(ghost.name for ghost in ghosts)
    missing: list[MissingItem] = []
    for name, count in sorted(required.items()):
        available = int(inventory.get(name, 0))
        if available < count:
            missing.append(MissingItem(name, count - available))
    return missing
