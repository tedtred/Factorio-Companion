from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol


class PlanDocument(Protocol):
    @property
    def plan_id(self) -> str: ...

    @property
    def revision_hash(self) -> str: ...

    def to_wire(self) -> Mapping[str, object]: ...


class PlanPort(Protocol):
    def validate(self, plan: PlanDocument) -> tuple[str, ...]: ...

    def stage(self, plan: PlanDocument) -> str: ...

    def preview(self, plan_id: str, player_index: int) -> None: ...
