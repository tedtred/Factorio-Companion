from __future__ import annotations

from typing import Protocol

from factorio_companion.domain.capability import (
    CapabilityQuote,
    CapabilityRequest,
    VerificationResult,
)
from factorio_companion.domain.planning import PlanRevision
from factorio_companion.domain.world import CatalogSnapshot, WorldObservation


class Capability(Protocol):
    @property
    def capability_id(self) -> str: ...

    def supports(
        self,
        request: CapabilityRequest,
        catalog: CatalogSnapshot,
    ) -> bool: ...

    def quote(
        self,
        request: CapabilityRequest,
        catalog: CatalogSnapshot,
        observation: WorldObservation,
    ) -> CapabilityQuote: ...

    def compile(
        self,
        request: CapabilityRequest,
        catalog: CatalogSnapshot,
        observation: WorldObservation,
    ) -> PlanRevision: ...

    def verify(
        self,
        plan: PlanRevision,
        observation: WorldObservation,
    ) -> VerificationResult: ...
