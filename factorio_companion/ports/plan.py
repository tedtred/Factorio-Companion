from __future__ import annotations

from typing import Protocol

from factorio_companion.domain.execution import ExecutionState
from factorio_companion.domain.planning import PlanRevision


class PlanPort(Protocol):
    def validate(
        self,
        plan: PlanRevision,
        execution: ExecutionState,
    ) -> tuple[str, ...]: ...

    def stage(
        self,
        plan: PlanRevision,
        execution: ExecutionState,
    ) -> tuple[str, ExecutionState]: ...

    def preview(self, plan_id: str, player_index: int) -> None: ...
