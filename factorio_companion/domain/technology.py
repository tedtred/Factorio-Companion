"""Canonical technology, capability snapshot, and research values."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from .immutable import FrozenMap
from .json_values import FrozenJsonObject, freeze_json_object


@dataclass(frozen=True)
class TechnologySpec:
    name: str
    researched: bool
    enabled: bool
    level: int = 0
    max_level: int = 0
    prerequisites: tuple[str, ...] = ()
    effects: tuple[FrozenJsonObject, ...] = ()
    science_ingredients: FrozenMap[str, float] = field(default_factory=FrozenMap)
    unit_count: float = 0.0
    unit_time: float = 0.0
    research_trigger: FrozenJsonObject = field(default_factory=FrozenJsonObject)
    military: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "effects",
            tuple(freeze_json_object(value) for value in self.effects),
        )
        object.__setattr__(
            self,
            "science_ingredients",
            FrozenMap(self.science_ingredients),
        )
        object.__setattr__(
            self,
            "research_trigger",
            freeze_json_object(self.research_trigger),
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> TechnologySpec:
        return cls(
            name=str(data.get("name", "")),
            researched=bool(data.get("researched", False)),
            enabled=bool(data.get("enabled", True)),
            level=_integer(data.get("level")),
            max_level=_integer(data.get("max_level")),
            prerequisites=tuple(
                str(value) for value in _sequence(data.get("prerequisites"))
            ),
            effects=tuple(
                freeze_json_object(value)
                for value in _mapping_sequence(data.get("effects"))
            ),
            science_ingredients=FrozenMap(
                (str(name), _number(value))
                for name, value in _mapping(
                    data.get("science_ingredients")
                ).items()
            ),
            unit_count=_number(data.get("unit_count")),
            unit_time=_number(data.get("unit_time")),
            research_trigger=freeze_json_object(
                _mapping(data.get("research_trigger"))
            ),
            military=bool(data.get("military", False)),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "researched": self.researched,
            "enabled": self.enabled,
            "level": self.level,
            "max_level": self.max_level,
            "prerequisites": list(self.prerequisites),
            "effects": [value.to_dict() for value in self.effects],
            "science_ingredients": {
                name: float(value) for name, value in self.science_ingredients.items()
            },
            "unit_count": float(self.unit_count),
            "unit_time": float(self.unit_time),
            "research_trigger": self.research_trigger.to_dict(),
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
    modifiers: FrozenMap[str, float] = field(default_factory=FrozenMap)

    def __post_init__(self) -> None:
        object.__setattr__(self, "modifiers", FrozenMap(self.modifiers))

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
        modifiers: Mapping[str, float] | None = None,
    ) -> CapabilitySnapshot:
        canonical: dict[str, object] = {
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
            recipes=tuple(sorted(set(recipes))),
            machines=tuple(sorted(set(machines))),
            entities=tuple(sorted(set(entities))),
            surfaces=tuple(sorted(set(surfaces))),
            technologies=tuple(sorted(set(technologies))),
            modifiers=FrozenMap(
                (str(name), float(value))
                for name, value in sorted((modifiers or {}).items())
            ),
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> CapabilitySnapshot:
        snapshot = cls.create(
            force=str(data.get("force", "player")),
            tick=_integer(data.get("tick")),
            recipes=[str(value) for value in _sequence(data.get("recipes"))],
            machines=[str(value) for value in _sequence(data.get("machines"))],
            entities=[str(value) for value in _sequence(data.get("entities"))],
            surfaces=[str(value) for value in _sequence(data.get("surfaces"))],
            technologies=[
                str(value) for value in _sequence(data.get("technologies"))
            ],
            modifiers=FrozenMap(
                (str(name), _number(value))
                for name, value in _mapping(data.get("modifiers")).items()
            ),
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
            force=snapshot.force,
            tick=snapshot.tick,
            fingerprint=supplied,
            recipes=snapshot.recipes,
            machines=snapshot.machines,
            entities=snapshot.entities,
            surfaces=snapshot.surfaces,
            technologies=snapshot.technologies,
            modifiers=snapshot.modifiers,
        )

    def to_dict(self) -> dict[str, object]:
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
    science_requirements: FrozenMap[str, float] = field(default_factory=FrozenMap)
    capability_fingerprint: str = ""
    status: str = "drafted"

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "science_requirements",
            FrozenMap(self.science_requirements),
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ResearchPlan:
        return cls(
            id=str(data.get("id", "")),
            mission_id=str(data.get("mission_id", "")),
            technologies=tuple(
                str(value) for value in _sequence(data.get("technologies"))
            ),
            science_requirements=FrozenMap(
                (str(name), _number(value))
                for name, value in _mapping(
                    data.get("science_requirements")
                ).items()
            ),
            capability_fingerprint=str(data.get("capability_fingerprint", "")),
            status=str(data.get("status", "drafted")),
        )

    def to_dict(self) -> dict[str, object]:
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


def _mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        return {}
    return {str(name): item for name, item in value.items()}


def _mapping_sequence(value: object) -> tuple[Mapping[str, object], ...]:
    return tuple(
        _mapping(item)
        for item in _sequence(value)
        if isinstance(item, Mapping)
    )


def _sequence(value: object) -> Sequence[object]:
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return value
    return ()


def _integer(value: object, default: int = 0) -> int:
    if value is None:
        return default
    if isinstance(value, bool | int | float | str):
        return int(value)
    raise TypeError("expected an integer-compatible JSON value")


def _number(value: object, default: float = 0.0) -> float:
    if value is None:
        return default
    if isinstance(value, bool | int | float | str):
        return float(value)
    raise TypeError("expected a numeric JSON value")
