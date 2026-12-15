"""The typed step vocabulary for composed operations.

A composed plan is a short chain of these steps. A step names *what* to build
and *where relative to something that already exists*. It never carries a
coordinate, a direction or a command: a deterministic placer chooses every
tile and Factorio validates the result before the player is asked to approve.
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

ANCHORS = ("depot", "player", "power")
ARRANGEMENTS = ("grid", "row", "column")
SIDES = ("north", "east", "south", "west")
MAX_COUNT = 400
MAX_OPERATIONS = 12
# The most a single defensive line may use, whatever the depot holds.
MAX_FORTIFY_WALLS = 400
MAX_FORTIFY_TURRETS = 40
AMMO_PER_TURRET = 10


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


Operation = PlaceOperation | FortifyOperation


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
        if kind not in {"place", "fortify"}:
            raise OperationError(
                f"operation {index + 1} has unknown kind {kind!r}; "
                "the supported kinds are place and fortify"
            )
        identifier = str(data.get("id") or f"step-{index + 1}")
        if identifier in seen:
            raise OperationError(f"duplicate operation id {identifier}")
        seen.add(identifier)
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
            operations.append(FortifyOperation(identifier, side, wall, turret))
            continue
        entity = str(data.get("entity", ""))
        if not entity:
            raise OperationError(f"operation {identifier} names no entity")
        try:
            count = int(data.get("count", 1))
        except (TypeError, ValueError) as exc:
            raise OperationError(f"operation {identifier} has no valid count") from exc
        if not 1 <= count <= MAX_COUNT:
            raise OperationError(
                f"operation {identifier} count must be between 1 and {MAX_COUNT}"
            )
        near = str(data.get("near") or "depot")
        if near not in ANCHORS and near not in seen:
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
        operations.append(PlaceOperation(identifier, entity, count, near, arrangement))
    return tuple(operations)


COMPOSE_OPERATIONS_TOOL: dict[str, Any] = {
    "type": "function",
    "name": "compose_operations",
    "description": (
        "Draft an approval-gated plan as a chain of typed steps when no "
        "production planner fits the request. A place step puts a count of one "
        "entity near an anchor. A fortify step runs a defensive line of walls, "
        "ammunition turrets or both along one side of the base; deterministic "
        "code measures the base, sizes the line to the depot's stock and loads "
        "the turrets. Name entities exactly as search_catalog returns them. "
        "Never give coordinates or directions: deterministic code picks every "
        "tile, wires power and validates the plan."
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
                    "anyOf": [
                        {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "op": {"type": "string", "enum": ["place"]},
                                "id": {"type": "string"},
                                "entity": {"type": "string"},
                                "count": {"type": "integer"},
                                "near": {
                                    "type": "string",
                                    "description": (
                                        "depot, player, power, or the id of an "
                                        "earlier step"
                                    ),
                                },
                                "arrangement": {
                                    "type": "string",
                                    "enum": list(ARRANGEMENTS),
                                },
                            },
                            "required": [
                                "op",
                                "id",
                                "entity",
                                "count",
                                "near",
                                "arrangement",
                            ],
                        },
                        {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "op": {"type": "string", "enum": ["fortify"]},
                                "id": {"type": "string"},
                                "side": {"type": "string", "enum": list(SIDES)},
                                "wall": {
                                    "type": "string",
                                    "description": (
                                        "Wall entity name; empty for no wall."
                                    ),
                                },
                                "turret": {
                                    "type": "string",
                                    "description": (
                                        "Ammunition turret entity name; empty "
                                        "for no turrets."
                                    ),
                                },
                            },
                            "required": ["op", "id", "side", "wall", "turret"],
                        },
                    ],
                },
            },
        },
        "required": ["reply", "title", "operations"],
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
