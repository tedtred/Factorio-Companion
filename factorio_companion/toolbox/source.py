"""Live game data for the toolbox, read through the bridge."""

from __future__ import annotations

from typing import Any, Protocol

from factorio_companion.domain.technology import CapabilitySnapshot, TechnologySpec
from factorio_companion.models import WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog

from .catalog_index import CatalogIndex


class ToolboxBridge(Protocol):
    def capabilities(self, force: str = "player") -> CapabilitySnapshot: ...

    def prototype_catalog(
        self, force: str = "player", page_size: int = 100
    ) -> dict[str, Any]: ...

    def technologies(
        self, force: str = "player", page_size: int = 100
    ) -> list[TechnologySpec]: ...

    def snapshot(self) -> WorldSnapshot: ...

    def observe(self, category: str, **parameters: Any) -> Any: ...


class BridgeCatalogSource:
    """Builds a ``CatalogIndex`` per force and reuses it until research or
    mods change the capability fingerprint."""

    def __init__(self, bridge: ToolboxBridge) -> None:
        self._bridge = bridge
        self._cache: dict[str, tuple[str, CatalogIndex]] = {}

    def index(self, force: str) -> CatalogIndex:
        fingerprint = self._bridge.capabilities(force).fingerprint
        cached = self._cache.get(force)
        if cached is not None and cached[0] == fingerprint:
            return cached[1]
        index = CatalogIndex(
            PrototypeCatalog.from_dict(self._bridge.prototype_catalog(force, 200)),
            self._bridge.technologies(force),
        )
        self._cache[force] = (fingerprint, index)
        return index

    def supply(self, force: str) -> dict[str, int]:
        totals: dict[str, int] = {}
        for chest in self._bridge.snapshot().supply_chests.get(force, []):
            for name, count in dict(chest.get("inventory") or {}).items():
                totals[str(name)] = totals.get(str(name), 0) + int(count)
        return totals

    def inputs(self, force: str) -> set[str]:
        """Items the force has a registered input chest for."""

        return {
            str(endpoint.get("item", ""))
            for endpoint in self._bridge.snapshot().input_endpoints
            if endpoint.get("item")
            and str(endpoint.get("force") or force) == force
        }

    def observe(self, category: str, force: str, surface: str) -> dict[str, Any]:
        observation = self._bridge.observe(category, force=force, surface=surface)
        return dict(observation.to_dict())
