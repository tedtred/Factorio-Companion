from __future__ import annotations

from collections.abc import Iterable

from factorio_companion.contracts.models.topology import ValidationIssue


class MissionEngineError(RuntimeError):
    """Base error reported by mission supervision and capability compilation."""


class MissionStrategyRequired(MissionEngineError):
    """The current deterministic inputs cannot produce a legal strategy."""


class TopologyValidationError(MissionEngineError):
    def __init__(self, issues: Iterable[ValidationIssue]) -> None:
        self.issues = tuple(issues)
        super().__init__(
            "; ".join(issue.message for issue in self.issues)
            or "the proposed topology could not be validated"
        )
