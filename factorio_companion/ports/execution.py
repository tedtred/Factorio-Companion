from __future__ import annotations

from typing import Protocol

from factorio_companion.domain.execution import ExecutionState, PackageProgress


class ExecutionPort(Protocol):
    def active(
        self,
        cursor: str = "",
        limit: int = 100,
    ) -> tuple[ExecutionState, ...]: ...

    def load(self, execution_id: str) -> ExecutionState | None: ...

    def stage(self, execution: ExecutionState) -> ExecutionState: ...

    def step_package(
        self,
        execution_id: str,
        package_id: str,
        maximum_actions: int = 1,
    ) -> tuple[ExecutionState, PackageProgress]: ...

    def cancel(self, execution_id: str, player_index: int) -> ExecutionState: ...
