from __future__ import annotations

import time
from collections.abc import Callable

from factorio_companion.domain.capability import CapabilityQuote, CapabilityRequest
from factorio_companion.domain.planning import PlanRevision
from factorio_companion.ports.catalog import CatalogPort
from factorio_companion.ports.telemetry import TelemetryPort
from factorio_companion.ports.world import WorldPort

from .registry import CapabilityRegistry


class CapabilityPlanningService:
    def __init__(
        self,
        world: WorldPort,
        catalogs: CatalogPort,
        capabilities: CapabilityRegistry,
        telemetry: TelemetryPort | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._world = world
        self._catalogs = catalogs
        self._capabilities = capabilities
        self._telemetry = telemetry
        self._clock = clock

    def compile(
        self,
        request: CapabilityRequest,
    ) -> tuple[CapabilityQuote, PlanRevision]:
        identity = self._world.capability_identity(request.force)
        if identity.capability_fingerprint != request.capability_fingerprint:
            raise ValueError("capability request uses a stale fingerprint")
        catalog = self._catalogs.load(identity)
        if catalog is None:
            self._increment("catalog.cache.miss")
            catalog = self._catalogs.fetch(identity)
            self._catalogs.save(catalog)
        else:
            self._increment("catalog.cache.hit")
        observation = self._world.observe(request.force, request.surface)
        capability = self._capabilities.require(request, catalog)
        started = self._clock()
        quote = capability.quote(request, catalog, observation)
        if not quote.supported:
            raise ValueError(quote.blocker)
        plan = capability.compile(request, catalog, observation)
        if self._telemetry is not None:
            labels = (("capability", request.capability),)
            self._telemetry.increment("planner.compilations", labels=labels)
            self._telemetry.observe(
                "planner.compile.seconds",
                max(0.0, self._clock() - started),
                labels=labels,
            )
        if plan.capability_fingerprint != identity.capability_fingerprint:
            raise ValueError("compiled plan uses a stale capability fingerprint")
        return quote, plan

    def _increment(self, name: str) -> None:
        if self._telemetry is not None:
            self._telemetry.increment(name)
