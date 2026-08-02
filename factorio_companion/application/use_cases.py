from __future__ import annotations

from dataclasses import dataclass

from factorio_companion.domain.capability import CapabilityQuote, CapabilityRequest
from factorio_companion.domain.execution import (
    ExecutionState,
    PackageProgress,
    PackageStatus,
)
from factorio_companion.domain.mission import Mission
from factorio_companion.domain.planning import PlanRevision
from factorio_companion.ports.conversation import ConversationPort, ConversationTurn
from factorio_companion.ports.execution import ExecutionPort
from factorio_companion.ports.messages import PlayerMessagePort
from factorio_companion.ports.mission import MissionPort
from factorio_companion.ports.plan import PlanPort
from factorio_companion.ports.planning import PlanningPort
from factorio_companion.ports.supervisor import (
    PlayerOrder,
    SupervisionResult,
    SupervisorPort,
)
from factorio_companion.ports.world import WorldPort


@dataclass(frozen=True, slots=True)
class CompiledStage:
    quote: CapabilityQuote
    plan: PlanRevision


@dataclass(frozen=True, slots=True)
class StagedPlan:
    plan_id: str
    execution: ExecutionState


class HandleOrder:
    def __init__(
        self,
        world: WorldPort,
        supervisor: SupervisorPort,
        missions: MissionPort,
        conversations: ConversationPort,
        messages: PlayerMessagePort,
    ) -> None:
        self._world = world
        self._supervisor = supervisor
        self._missions = missions
        self._conversations = conversations
        self._messages = messages

    def execute(self, order: PlayerOrder) -> SupervisionResult:
        observation = self._world.observe(order.force, order.surface)
        result = self._supervisor.interpret(order, observation)
        mission = result.mission
        canonical_result = result
        if mission is not None:
            if mission.owner_player != order.player_index:
                raise ValueError("supervisor proposed a mission for another player")
            if mission.force != order.force:
                raise ValueError("supervisor proposed a mission for another force")
            canonical = self._missions.stage(mission)
            canonical_result = SupervisionResult(result.reply, canonical)
        self._conversations.append(
            ConversationTurn(order.player_index, "user", order.text)
        )
        self._conversations.append(
            ConversationTurn(order.player_index, "assistant", result.reply)
        )
        self._messages.send(
            order.player_index,
            result.reply,
            idempotency_key=f"order-reply:{order.order_id}",
        )
        return canonical_result


class StageMission:
    def __init__(self, missions: MissionPort) -> None:
        self._missions = missions

    def execute(self, mission: Mission) -> Mission:
        return self._missions.stage(mission)


class AdvanceMission:
    def __init__(self, missions: MissionPort) -> None:
        self._missions = missions

    def execute(self, mission_id: str) -> Mission:
        if not mission_id:
            raise ValueError("mission ID is required")
        return self._missions.advance(mission_id)


class CompileStage:
    def __init__(self, planning: PlanningPort) -> None:
        self._planning = planning

    def execute(self, request: CapabilityRequest) -> CompiledStage:
        quote, plan = self._planning.compile(request)
        return CompiledStage(quote, plan)


class StagePlan:
    def __init__(self, plans: PlanPort) -> None:
        self._plans = plans

    def execute(self, plan: PlanRevision) -> StagedPlan:
        execution = ExecutionState(
            id=f"execution:{plan.plan_id}:{plan.revision}",
            plan_id=plan.plan_id,
            revision_hash=plan.revision_hash,
            owner_player=plan.owner_player,
            force=plan.force,
            surface=plan.surface,
            packages=tuple(
                PackageProgress(
                    id=package.id,
                    action_ids=package.action_ids,
                )
                for package in plan.packages
            ),
        )
        issues = self._plans.validate(plan, execution)
        if issues:
            raise ValueError("plan validation failed: " + "; ".join(issues))
        plan_id, canonical_execution = self._plans.stage(plan, execution)
        if canonical_execution.revision_hash != plan.revision_hash:
            raise ValueError("staged execution revision does not match the plan")
        return StagedPlan(plan_id, canonical_execution)


class AdvanceExecution:
    def __init__(self, executions: ExecutionPort) -> None:
        self._executions = executions

    def execute(
        self,
        execution_id: str,
        maximum_actions: int = 1,
    ) -> ExecutionState:
        execution = self._executions.load(execution_id)
        if execution is None:
            raise LookupError(f"execution not found: {execution_id}")
        if execution.terminal:
            return execution
        package = next(
            (
                value
                for value in execution.packages
                if value.status
                in {
                    PackageStatus.PENDING,
                    PackageStatus.QUEUED,
                    PackageStatus.ACTIVE,
                    PackageStatus.WORKING,
                    PackageStatus.WAITING,
                    PackageStatus.WAITING_SUPPLY,
                }
            ),
            execution.packages[0] if execution.packages else None,
        )
        if package is None:
            raise ValueError("active execution has no work package")
        canonical, _ = self._executions.step_package(
            execution.id,
            package.id,
            max(1, min(32, maximum_actions)),
        )
        return canonical


class CancelWork:
    def __init__(
        self,
        missions: MissionPort,
        executions: ExecutionPort,
    ) -> None:
        self._missions = missions
        self._executions = executions

    def execute(
        self,
        *,
        player_index: int,
        mission_id: str = "",
        execution_id: str = "",
    ) -> Mission | ExecutionState:
        if bool(mission_id) == bool(execution_id):
            raise ValueError("provide exactly one mission or execution ID")
        if mission_id:
            return self._missions.cancel(mission_id, player_index)
        return self._executions.cancel(execution_id, player_index)
