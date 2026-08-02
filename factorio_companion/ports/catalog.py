from __future__ import annotations

from typing import Protocol

from factorio_companion.domain.world import CatalogIdentity, CatalogSnapshot


class CatalogPort(Protocol):
    def load(self, identity: CatalogIdentity) -> CatalogSnapshot | None: ...

    def save(self, snapshot: CatalogSnapshot) -> None: ...

    def fetch(self, identity: CatalogIdentity) -> CatalogSnapshot: ...


class CatalogSourcePort(Protocol):
    def fetch(self, identity: CatalogIdentity) -> CatalogSnapshot: ...
