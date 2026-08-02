from __future__ import annotations

from typing import Protocol

from factorio_companion.domain.world import CatalogIdentity, WorldObservation


class WorldPort(Protocol):
    def capability_identity(self, force: str) -> CatalogIdentity: ...

    def observe(self, force: str, surface: str) -> WorldObservation: ...
