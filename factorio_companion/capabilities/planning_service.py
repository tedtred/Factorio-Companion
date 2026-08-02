from __future__ import annotations

from factorio_companion.domain.capability import CapabilityQuote, CapabilityRequest
from factorio_companion.domain.planning import PlanRevision
from factorio_companion.ports.catalog import CatalogPort
from factorio_companion.ports.world import WorldPort

from .registry import CapabilityRegistry


class CapabilityPlanningService:
    def __init__(
        self,
        world: WorldPort,
        catalogs: CatalogPort,
        capabilities: CapabilityRegistry,
    ) -> None:
        self._world = world
        self._catalogs = catalogs
        self._capabilities = capabilities

    def compile(
        self,
        request: CapabilityRequest,
    ) -> tuple[CapabilityQuote, PlanRevision]:
        identity = self._world.capability_identity(request.force)
        if identity.capability_fingerprint != request.capability_fingerprint:
            raise ValueError("capability request uses a stale fingerprint")
        catalog = self._catalogs.load(identity)
        if catalog is None:
            catalog = self._catalogs.fetch(identity)
            self._catalogs.save(catalog)
        observation = self._world.observe(request.force, request.surface)
        capability = self._capabilities.require(request, catalog)
        quote = capability.quote(request, catalog, observation)
        if not quote.supported:
            raise ValueError(quote.blocker)
        plan = capability.compile(request, catalog, observation)
        if plan.capability_fingerprint != identity.capability_fingerprint:
            raise ValueError("compiled plan uses a stale capability fingerprint")
        return quote, plan
