from __future__ import annotations

from typing import Protocol

from factorio_companion.domain.capability import CapabilityQuote, CapabilityRequest
from factorio_companion.domain.planning import PlanRevision


class PlanningPort(Protocol):
    def compile(
        self,
        request: CapabilityRequest,
    ) -> tuple[CapabilityQuote, PlanRevision]: ...
