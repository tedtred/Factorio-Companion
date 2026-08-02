"""Validate and stage one compatibility subplan through protocol v2."""

from __future__ import annotations

from typing import Any, Protocol

from factorio_companion.contracts.errors import (
    MissionEngineError,
    TopologyValidationError,
)
from factorio_companion.contracts.models.planning import PlanRevision
from factorio_companion.contracts.models.topology import ValidationIssue


class MissionPlanPort(Protocol):
    def validate_plan(self, plan: PlanRevision) -> dict[str, Any]: ...

    def stage_plan(self, plan: PlanRevision) -> dict[str, Any]: ...


class PlanArtifactPort(Protocol):
    def save_plan(self, plan: PlanRevision) -> None: ...


class StageCompiledMissionPlan:
    def __init__(
        self,
        plans: MissionPlanPort,
        artifacts: PlanArtifactPort | None = None,
    ) -> None:
        self._plans = plans
        self._artifacts = artifacts

    def execute(self, plan: PlanRevision) -> None:
        validation = self._plans.validate_plan(plan)
        if validation.get("status") == "blocked":
            raise TopologyValidationError(
                ValidationIssue(
                    "factorio_validation_failed",
                    str(value),
                    repair_options=(
                        "choose_another_zone",
                        "reduce_rate",
                        "revise_logistics",
                    ),
                )
                for value in (
                    validation.get("errors")
                    or ("Factorio rejected the compiled plan.",)
                )
            )
        response = self._plans.stage_plan(plan)
        if str(response.get("status", "")) != "approved":
            raise MissionEngineError(
                "the compiled subplan did not fit the approved mission envelope"
            )
        if self._artifacts:
            self._artifacts.save_plan(plan)
