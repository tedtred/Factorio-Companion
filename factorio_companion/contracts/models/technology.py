from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class TechnologySpec:
    name: str
    researched: bool
    enabled: bool
    level: int = 0
    max_level: int = 0
    prerequisites: tuple[str, ...] = ()
    effects: tuple[dict[str, Any], ...] = ()
    science_ingredients: dict[str, float] = field(default_factory=dict)
    unit_count: float = 0.0
    unit_time: float = 0.0
    research_trigger: dict[str, Any] = field(default_factory=dict)
    military: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TechnologySpec:
        return cls(
            name=str(data.get("name", "")),
            researched=bool(data.get("researched", False)),
            enabled=bool(data.get("enabled", True)),
            level=int(data.get("level", 0)),
            max_level=int(data.get("max_level", 0)),
            prerequisites=tuple(str(value) for value in data.get("prerequisites", [])),
            effects=tuple(dict(value) for value in data.get("effects", [])),
            science_ingredients={
                str(name): float(value)
                for name, value in (data.get("science_ingredients") or {}).items()
            },
            unit_count=float(data.get("unit_count", 0)),
            unit_time=float(data.get("unit_time", 0)),
            research_trigger=dict(data.get("research_trigger") or {}),
            military=bool(data.get("military", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "researched": self.researched,
            "enabled": self.enabled,
            "level": self.level,
            "max_level": self.max_level,
            "prerequisites": list(self.prerequisites),
            "effects": [dict(value) for value in self.effects],
            "science_ingredients": {
                name: float(value) for name, value in self.science_ingredients.items()
            },
            "unit_count": float(self.unit_count),
            "unit_time": float(self.unit_time),
            "research_trigger": dict(self.research_trigger),
            "military": self.military,
        }


@dataclass(frozen=True)
class CapabilitySnapshot:
    force: str
    tick: int
    fingerprint: str
    recipes: tuple[str, ...] = ()
    machines: tuple[str, ...] = ()
    entities: tuple[str, ...] = ()
    surfaces: tuple[str, ...] = ()
    technologies: tuple[str, ...] = ()
    modifiers: dict[str, float] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        force: str,
        tick: int,
        *,
        recipes: tuple[str, ...] | list[str] = (),
        machines: tuple[str, ...] | list[str] = (),
        entities: tuple[str, ...] | list[str] = (),
        surfaces: tuple[str, ...] | list[str] = (),
        technologies: tuple[str, ...] | list[str] = (),
        modifiers: dict[str, float] | None = None,
    ) -> CapabilitySnapshot:
        canonical: dict[str, Any] = {
            "force": force,
            "recipes": sorted(set(recipes)),
            "machines": sorted(set(machines)),
            "entities": sorted(set(entities)),
            "surfaces": sorted(set(surfaces)),
            "technologies": sorted(set(technologies)),
            "modifiers": {
                str(name): float(value)
                for name, value in sorted((modifiers or {}).items())
            },
        }
        fingerprint = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return cls(
            force=force,
            tick=tick,
            fingerprint=fingerprint,
            recipes=tuple(canonical["recipes"]),
            machines=tuple(canonical["machines"]),
            entities=tuple(canonical["entities"]),
            surfaces=tuple(canonical["surfaces"]),
            technologies=tuple(canonical["technologies"]),
            modifiers=canonical["modifiers"],
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CapabilitySnapshot:
        snapshot = cls.create(
            force=str(data.get("force", "player")),
            tick=int(data.get("tick", 0)),
            recipes=[str(value) for value in data.get("recipes", [])],
            machines=[str(value) for value in data.get("machines", [])],
            entities=[str(value) for value in data.get("entities", [])],
            surfaces=[str(value) for value in data.get("surfaces", [])],
            technologies=[str(value) for value in data.get("technologies", [])],
            modifiers={
                str(name): float(value)
                for name, value in (data.get("modifiers") or {}).items()
            },
        )
        supplied = str(data.get("fingerprint", ""))
        if (
            supplied
            and not supplied.startswith("fc-cap-v1-")
            and supplied != snapshot.fingerprint
        ):
            raise ValueError("capability fingerprint does not match its contents")
        if not supplied:
            return snapshot
        return cls(
            **{
                **snapshot.__dict__,
                "fingerprint": supplied,
            }
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "force": self.force,
            "tick": self.tick,
            "fingerprint": self.fingerprint,
            "recipes": list(self.recipes),
            "machines": list(self.machines),
            "entities": list(self.entities),
            "surfaces": list(self.surfaces),
            "technologies": list(self.technologies),
            "modifiers": dict(self.modifiers),
        }


@dataclass(frozen=True)
class ResearchPlan:
    id: str
    mission_id: str
    technologies: tuple[str, ...]
    science_requirements: dict[str, float] = field(default_factory=dict)
    capability_fingerprint: str = ""
    status: str = "drafted"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ResearchPlan:
        return cls(
            id=str(data.get("id", "")),
            mission_id=str(data.get("mission_id", "")),
            technologies=tuple(str(value) for value in data.get("technologies", [])),
            science_requirements={
                str(name): float(value)
                for name, value in (data.get("science_requirements") or {}).items()
            },
            capability_fingerprint=str(data.get("capability_fingerprint", "")),
            status=str(data.get("status", "drafted")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "mission_id": self.mission_id,
            "technologies": list(self.technologies),
            "science_requirements": {
                name: float(value) for name, value in self.science_requirements.items()
            },
            "capability_fingerprint": self.capability_fingerprint,
            "status": self.status,
        }
