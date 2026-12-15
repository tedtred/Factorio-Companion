"""The typed step vocabulary for composed operations.

A composed plan is a short chain of these steps. A step names *what* to build
and *where relative to something that already exists*. It never carries a
coordinate, a direction or a command: a deterministic placer chooses every
tile and Factorio validates the result before the player is asked to approve.

These kinds of step exist:

- ``place``: put a count of one self-contained entity near an anchor.
- ``add_machines``: put more crafting machines beside the ones that already
  run a recipe, with the same recipe set and electricity connected.
- ``connect_power``: run electric poles from live power to machines that have
  none.
- ``fortify``: run a wall and turret line along one side of the base.
- ``transfer``: belt an item from its registered input chest into a new chest
  near an anchor.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from factorio_companion.foreman_tools import reject_geometry_payload

# Prototype types that work once placed (and powered where they use power).
# This is a list of game mechanics, not of names, so modded prototypes of the
# same type are covered.
SELF_CONTAINED_TYPES = frozenset(
    {
        "accumulator",
        "ammo-turret",
        "beacon",
        "container",
        "electric-pole",
        "electric-turret",
        "gate",
        "lamp",
        "land-mine",
        "logistic-container",
        "radar",
        "roboport",
        "solar-panel",
        "wall",
    }
)

# Prototype types that craft a recipe, which add_machines can extend.
CRAFTING_MACHINE_TYPES = frozenset({"assembling-machine", "furnace"})

ANCHORS = ("depot", "player", "power")
# "output:<item>" anchors a step on the chest a production line leaves that
# item in, once the line has registered it.
OUTPUT_ANCHOR = "output:"
# Robots a new roboport is loaded with, by robot prototype type, when the
# depot holds them.
ROBOTS_PER_ROBOPORT = {"logistic-robot": 50, "construction-robot": 10}
ARRANGEMENTS = ("grid", "row", "column")
SIDES = ("north", "east", "south", "west")
MAX_COUNT = 400
MAX_OPERATIONS = 12
# The most a single defensive line may use, whatever the depot holds.
MAX_FORTIFY_WALLS = 400
MAX_FORTIFY_TURRETS = 40
AMMO_PER_TURRET = 10
# The longest belt one transfer step may lay.
MAX_TRANSFER_BELTS = 400


class OperationError(ValueError):
    """An operation chain is not valid. The message is safe to show the player."""


@dataclass(frozen=True)
class PlaceOperation:
    """Place ``count`` of one entity in a block near an anchor."""

    id: str
    entity: str
    count: int = 1
    near: str = "depot"
    arrangement: str = "grid"

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": "place",
            "id": self.id,
            "entity": self.entity,
            "count": self.count,
            "near": self.near,
            "arrangement": self.arrangement,
        }

    def describe(self) -> str:
        return f"{self.count} x {self.entity}"

    def entities(self) -> tuple[str, ...]:
        return (self.entity,)

    def material_budget(self) -> dict[str, int]:
        return {self.entity: self.count}


@dataclass(frozen=True)
class FortifyOperation:
    """Run a defensive line along one side of the base.

    The step names the side and what to build the line from. The planner
    measures the base, sizes the line to that and to what the depot holds,
    and loads the turrets with ammunition the depot has for them.
    """

    id: str
    side: str
    wall: str = ""
    turret: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": "fortify",
            "id": self.id,
            "side": self.side,
            "wall": self.wall,
            "turret": self.turret,
        }

    def describe(self) -> str:
        parts = [name for name in (self.wall, self.turret) if name]
        return f"a {' and '.join(parts)} line on the {self.side} side"

    def entities(self) -> tuple[str, ...]:
        return tuple(name for name in (self.wall, self.turret) if name)

    def material_budget(self) -> dict[str, int]:
        budget: dict[str, int] = {}
        if self.wall:
            budget[self.wall] = MAX_FORTIFY_WALLS
        if self.turret:
            budget[self.turret] = MAX_FORTIFY_TURRETS
        return budget


@dataclass(frozen=True)
class AddMachinesOperation:
    """Place ``count`` more machines beside the ones already running ``recipe``.

    ``entity`` is empty to match the machines that are already there.
    """

    id: str
    recipe: str
    count: int = 1
    entity: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": "add_machines",
            "id": self.id,
            "recipe": self.recipe,
            "count": self.count,
            "entity": self.entity,
        }

    def describe(self) -> str:
        machine = self.entity or "machines"
        return f"{self.count} more {machine} making {self.recipe}"


@dataclass(frozen=True)
class ConnectPowerOperation:
    """Run poles to machines without electricity.

    ``entity`` narrows it to one machine name; empty means every machine in
    the approved zone whose status is no power.
    """

    id: str
    entity: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"op": "connect_power", "id": self.id, "entity": self.entity}

    def describe(self) -> str:
        return f"electricity for {self.entity or 'machines'} without power"


@dataclass(frozen=True)
class TransferOperation:
    """Belt ``item`` from its registered input chest into a new chest.

    ``entity`` is the chest to build and ``near`` is where it goes. The
    planner picks the input chest, the belt route, both inserters and their
    electricity.
    """

    id: str
    item: str
    entity: str
    near: str = "depot"

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": "transfer",
            "id": self.id,
            "item": self.item,
            "entity": self.entity,
            "near": self.near,
        }

    def describe(self) -> str:
        return f"a belt carrying {self.item} into a new {self.entity}"

    def entities(self) -> tuple[str, ...]:
        return (self.entity,)


Operation = (
    PlaceOperation
    | AddMachinesOperation
    | ConnectPowerOperation
    | FortifyOperation
    | TransferOperation
)
KINDS = ("place", "add_machines", "connect_power", "fortify", "transfer")


def parse_operations(raw: Any) -> tuple[Operation, ...]:
    """Validate a model- or parser-supplied chain into typed operations."""

    if not isinstance(raw, list | tuple) or not raw:
        raise OperationError("a composed plan needs at least one operation")
    if len(raw) > MAX_OPERATIONS:
        raise OperationError(f"a composed plan can have at most {MAX_OPERATIONS} steps")
    operations: list[Operation] = []
    seen: set[str] = set()
    for index, value in enumerate(raw):
        if not isinstance(value, Mapping):
            raise OperationError(f"operation {index + 1} is not an object")
        data = dict(value)
        try:
            reject_geometry_payload(data)
        except ValueError as exc:
            raise OperationError(str(exc)) from exc
        kind = str(data.get("op", ""))
        if kind not in KINDS:
            raise OperationError(
                f"operation {index + 1} has unknown kind {kind!r}; "
                f"the supported kinds are {', '.join(KINDS)}"
            )
        identifier = str(data.get("id") or f"step-{index + 1}")
        if identifier in seen:
            raise OperationError(f"duplicate operation id {identifier}")
        if kind == "fortify":
            side = str(data.get("side", "")).strip().lower()
            if side not in SIDES:
                raise OperationError(
                    f"operation {identifier} side must be one of {', '.join(SIDES)}"
                )
            wall = str(data.get("wall") or "")
            turret = str(data.get("turret") or "")
            if not wall and not turret:
                raise OperationError(
                    f"operation {identifier} names neither a wall nor a turret"
                )
            seen.add(identifier)
            operations.append(FortifyOperation(identifier, side, wall, turret))
            continue
        entity = str(data.get("entity") or "")
        if kind == "transfer":
            item = str(data.get("item") or "")
            if not item:
                raise OperationError(f"operation {identifier} names no item to move")
            if not entity:
                raise OperationError(
                    f"operation {identifier} names no chest to move {item} into"
                )
            near = str(data.get("near") or "depot")
            if near not in ANCHORS and near not in seen:
                raise OperationError(
                    f"operation {identifier} is near {near!r}; use one of "
                    f"{', '.join(ANCHORS)} or the id of an earlier operation"
                )
            seen.add(identifier)
            operations.append(TransferOperation(identifier, item, entity, near))
            continue
        if kind == "connect_power":
            seen.add(identifier)
            operations.append(ConnectPowerOperation(identifier, entity))
            continue
        try:
            count = int(data.get("count", 1))
        except (TypeError, ValueError) as exc:
            raise OperationError(f"operation {identifier} has no valid count") from exc
        if not 1 <= count <= MAX_COUNT:
            raise OperationError(
                f"operation {identifier} count must be between 1 and {MAX_COUNT}"
            )
        if kind == "add_machines":
            recipe = str(data.get("recipe") or "")
            if not recipe:
                raise OperationError(
                    f"operation {identifier} names no recipe for the new machines"
                )
            seen.add(identifier)
            operations.append(AddMachinesOperation(identifier, recipe, count, entity))
            continue
        if not entity:
            raise OperationError(f"operation {identifier} names no entity")
        near = str(data.get("near") or "depot")
        if (
            near not in ANCHORS
            and near not in seen
            and not (near.startswith(OUTPUT_ANCHOR) and near != OUTPUT_ANCHOR)
        ):
            raise OperationError(
                f"operation {identifier} is near {near!r}; use one of "
                f"{', '.join(ANCHORS)} or the id of an earlier operation"
            )
        arrangement = str(data.get("arrangement") or "grid")
        if arrangement not in ARRANGEMENTS:
            raise OperationError(
                f"operation {identifier} arrangement must be one of "
                f"{', '.join(ARRANGEMENTS)}"
            )
        seen.add(identifier)
        operations.append(PlaceOperation(identifier, entity, count, near, arrangement))
    return tuple(operations)


COMPOSE_OPERATIONS_TOOL: dict[str, Any] = {
    "type": "function",
    "name": "compose_operations",
    "description": (
        "Draft an approval-gated plan as a chain of typed steps when no "
        "production planner fits the request. Name entities and recipes exactly as "
        "search_catalog or inspect_machines return them. Never give coordinates or "
        "directions: deterministic code picks every tile, wires power and validates "
        "the plan. Step kinds: place puts count of one self-contained entity near "
        "an anchor. add_machines puts count more crafting machines beside the "
        "machines that already run recipe, sets that recipe and connects "
        "electricity; it does not add belts or inserters, so say so in the reply. "
        "connect_power runs electric poles from live power to machines whose "
        "status is no_power; entity narrows it to one machine name, empty means "
        "all of them. It is only for machines that already exist: place, "
        "add_machines and transfer wire what they build, so never follow them "
        "with a connect_power step for the same thing. fortify runs a defensive line of walls, ammunition turrets "
        "or both along one side of the base; deterministic code measures the "
        "base, sizes the line to the depot's stock and loads the turrets. "
        "transfer belts item from the chest the player registered as its input "
        "into one new chest (entity) built near an anchor; deterministic code "
        "lays the belt, both inserters and their poles. Steam "
        "power is one machine: place steps for steam engines and boilers are "
        "built together on the nearest shore with one offshore pump and the "
        "water pipe added for you, two engines per boiler unless you say "
        "otherwise. Fill fields a kind does not use with an empty string or 0."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "reply": {"type": "string"},
            "title": {"type": "string"},
            "operations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "op": {"type": "string", "enum": list(KINDS)},
                        "id": {"type": "string"},
                        "entity": {"type": "string"},
                        "count": {"type": "integer"},
                        "near": {
                            "type": "string",
                            "description": (
                                "depot, player, power, or the id of an earlier step"
                            ),
                        },
                        "arrangement": {
                            "type": "string",
                            "enum": list(ARRANGEMENTS),
                        },
                        "item": {
                            "type": "string",
                            "description": (
                                "transfer only: the item to move; empty otherwise"
                            ),
                        },
                        "recipe": {
                            "type": "string",
                            "description": (
                                "add_machines only: the recipe the existing "
                                "machines run; empty otherwise"
                            ),
                        },
                        "side": {
                            "type": "string",
                            "description": (
                                "fortify only: north, east, south or west; "
                                "empty otherwise"
                            ),
                        },
                        "wall": {
                            "type": "string",
                            "description": (
                                "fortify only: wall entity name; empty for no wall"
                            ),
                        },
                        "turret": {
                            "type": "string",
                            "description": (
                                "fortify only: ammunition turret entity name; "
                                "empty for no turrets"
                            ),
                        },
                    },
                    "required": [
                        "op",
                        "id",
                        "entity",
                        "count",
                        "near",
                        "arrangement",
                        "item",
                        "recipe",
                        "side",
                        "wall",
                        "turret",
                    ],
                },
            },
        },
        "required": ["reply", "title", "operations"],
    },
    "strict": True,
}

KEEP_STOCKED_TOOL: dict[str, Any] = {
    "type": "function",
    "name": "keep_stocked",
    "description": (
        "Keep finished items ready in the supply depot: a standing stock level "
        "such as 'keep 200 red belts stocked', or a mall. Deterministic code "
        "reads the live depot stock itself. An item already at its level needs "
        "no work and the player is told so. An item below its level gets a "
        "production line whose output chest is registered as depot supply, and "
        "the work only counts as done once that many are in stock. Name items "
        "exactly as search_catalog returns them. Do not choose rates: they are "
        "derived from the stock level."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "title": {"type": "string"},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "item": {"type": "string"},
                        "count": {
                            "type": "integer",
                            "description": "How many to keep in stock.",
                        },
                    },
                    "required": ["item", "count"],
                },
            },
            "mall": {
                "type": "boolean",
                "description": (
                    "True when the player asks for a mall or a dedicated maker "
                    "to be set up: every item gets its own line even if the "
                    "depot already holds enough. False when they only ask "
                    "that a stock level be kept."
                ),
            },
            "robots": {
                "type": "boolean",
                "description": (
                    "True for a bot or robot mall: a roboport from the depot "
                    "is also placed and powered beside the depot. Loading "
                    "robots and logistic chests is left to the player."
                ),
            },
        },
        "required": ["title", "items", "mall", "robots"],
    },
    "strict": True,
}

REFUSE_TOOL: dict[str, Any] = {
    "type": "function",
    "name": "refuse",
    "description": (
        "Decline a request the companion cannot carry out, and name the exact "
        "missing ability, research or material. Use this instead of promising "
        "work that no tool can do."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "reply": {"type": "string"},
            "missing_capability": {"type": "string"},
        },
        "required": ["reply", "missing_capability"],
    },
    "strict": True,
}
