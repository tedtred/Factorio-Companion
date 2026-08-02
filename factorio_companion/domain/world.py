from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CatalogIdentity:
    force: str
    capability_fingerprint: str
    game_version: str
    mod_versions: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if not self.force or not self.capability_fingerprint:
            raise ValueError("catalog force and capability fingerprint are required")


@dataclass(frozen=True, slots=True)
class CatalogSnapshot:
    identity: CatalogIdentity
    recipes_json: str
    machines_json: str
    items_json: str
    entities_json: str
    resources_json: str


@dataclass(frozen=True, slots=True)
class Metric:
    name: str
    value: float


@dataclass(frozen=True, slots=True)
class WorldObservation:
    tick: int
    force: str
    surface: str
    metrics: tuple[Metric, ...] = ()
