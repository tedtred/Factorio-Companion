"""Immutable contracts shared by fluid routing geometry phases."""

from __future__ import annotations

from dataclasses import dataclass

from factorio_companion.models import Position


@dataclass(frozen=True)
class FluidRouteRequest:
    id: str
    fluid: str
    source: Position
    target: Position
    source_dependency: str = ""
    target_dependency: str = ""
    block_id: str = ""
    source_clearance: tuple[Position, ...] = ()
    target_clearance: tuple[Position, ...] = ()


__all__ = ["FluidRouteRequest"]
