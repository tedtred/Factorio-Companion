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
MAX_COUNT = 400
MAX_OPERATIONS = 12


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


Operation = PlaceOperation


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
        if kind != "place":
            raise OperationError(
                f"operation {index + 1} has unknown kind {kind!r}; "
                "the supported kind is place"
            )
        identifier = str(data.get("id") or f"step-{index + 1}")
        if identifier in seen:
            raise OperationError(f"duplicate operation id {identifier}")
        seen.add(identifier)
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
        "Draft an approval-gated plan as a chain of typed placement steps when no "
        "production planner fits the request. Name entities exactly as "
        "search_catalog returns them. Never give coordinates or directions: "
        "deterministic code picks every tile, wires power and validates the plan."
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
                        "op": {"type": "string", "enum": ["place"]},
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
                    },
                    "required": ["op", "id", "entity", "count", "near", "arrangement"],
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
