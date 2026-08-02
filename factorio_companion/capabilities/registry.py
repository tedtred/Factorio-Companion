from __future__ import annotations

from factorio_companion.domain.world import CatalogSnapshot

from .contracts import Capability, CapabilityRequest


class CapabilityRegistry:
    def __init__(self, capabilities: tuple[Capability, ...] = ()) -> None:
        identifiers = tuple(value.capability_id for value in capabilities)
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("capability IDs must be unique")
        self._capabilities = {value.capability_id: value for value in capabilities}

    def all(self) -> tuple[Capability, ...]:
        return tuple(self._capabilities[key] for key in sorted(self._capabilities))

    def require(
        self,
        request: CapabilityRequest,
        catalog: CatalogSnapshot,
    ) -> Capability:
        capability = self._capabilities.get(request.capability)
        if capability is None:
            raise LookupError(f"unknown capability: {request.capability}")
        if not capability.supports(request, catalog):
            raise LookupError(
                f"capability {request.capability} does not support the request"
            )
        return capability
