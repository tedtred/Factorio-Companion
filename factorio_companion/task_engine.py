from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable, Protocol

from .copilot_models import GoalSpec
from .compact_production import COMPACT_MIXED_PLANNER_VERSION
from .factory_skills import create_factory_task
from .generic_production import GenericProductionCompiler
from .models import BridgeEvent, WorldSnapshot
from .planning.catalog import PrototypeCatalog
from .planning.kernel import ProceduralPlanner
from .planning.types import MissingInputError
from .reasoners import Reasoner, ReasonerDecision
from .state_store import CompanionStateStore
from .tasks import CompanionTask, StepStatus, StepType, TaskStatus


class TaskBridge(Protocol):
    def upsert_task(self, task: CompanionTask) -> dict:
        ...

    def tasks(self, status: str | None = None) -> list[CompanionTask]:
        ...

    def worker_step(self, task_id: str, step) -> dict:
        ...

    def say(self, message: str, player_index: int | None = None) -> dict:
        ...


class MissionDecisionHandler(Protocol):
    def stage_from_decision(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        decision: ReasonerDecision,
    ):
        ...


@dataclass
class TaskEngine:
    bridge: TaskBridge
    reasoner: Reasoner
    planner: ProceduralPlanner | None = None
    state_store: CompanionStateStore | None = None
    catalog_provider: Callable[[str], dict] | None = None
    mission_engine: MissionDecisionHandler | None = None

    def handle_user_order(self, event: BridgeEvent, snapshot: WorldSnapshot) -> CompanionTask | None:
        player_index = int(event.payload.get("player_index", 0))
        text = str(event.payload.get("text", ""))
        if self.state_store:
            self.state_store.append_turn(player_index, "user", text)
        decision = self.reasoner.decide(event, snapshot, self.bridge.tasks())
        if decision.reply:
            self._say(
                decision.reply,
                player_index,
                idempotency_key=f"event:{event.id}:reasoner-reply",
            )
            if self.state_store:
                self.state_store.append_turn(player_index, "assistant", decision.reply)
        if decision.intent == "create_mission":
            if self.mission_engine is None:
                self._say(
                    "Long-lived missions are not configured in this service process.",
                    player_index,
                    idempotency_key=f"event:{event.id}:mission-unavailable",
                )
                return None
            self.mission_engine.stage_from_decision(event, snapshot, decision)
            return None
        if decision.intent == "create_goal":
            try:
                return self._stage_procedural_goal(event, snapshot, decision)
            except MissingInputError as exc:
                requirements = ", ".join(
                    f"{name} at {rate:g}/min"
                    for name, rate in sorted(exc.requirements.items())
                )
                self._say(
                    (
                        f"I need registered production inputs for {requirements}. "
                        "Select each source chest and use /fc input add <item> <rate-per-minute>."
                    ),
                    player_index,
                    idempotency_key=f"event:{event.id}:missing-inputs",
                )
                return None
            except ValueError as exc:
                self._say(
                    f"I could not compile that production goal yet: {exc}",
                    player_index,
                    idempotency_key=f"event:{event.id}:planning-blocked",
                )
                return None
        if decision.intent == "revise_plan":
            return self._revise_procedural_plan(event, snapshot, decision)
        if decision.intent != "create_task":
            return None

        task = create_factory_task(decision.skill, event, snapshot, title=decision.title)
        self.bridge.upsert_task(task)
        self._say(
            f"I drafted task {task.id}: {task.title}. Use /fc approve {task.id} when you want me to start.",
            player_index,
            idempotency_key=f"event:{event.id}:task-drafted",
        )
        return task

    def _revise_procedural_plan(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        decision: ReasonerDecision,
    ) -> CompanionTask | None:
        if self.state_store is None or not decision.plan_id:
            self._say(
                "I could not find a stored procedural plan to revise.",
                int(event.payload.get("player_index", 0)),
                idempotency_key=f"event:{event.id}:revision-missing",
            )
            return None
        previous = self.state_store.load_plan(decision.plan_id)
        if previous is None:
            self._say(
                f"I could not find plan {decision.plan_id}.",
                int(event.payload.get("player_index", 0)),
                idempotency_key=f"event:{event.id}:revision-not-found",
            )
            return None
        player_index = int(event.payload.get("player_index", 0))
        if previous.goal.player_index != player_index:
            self._say(
                "Only the plan owner can revise that plan.",
                player_index,
                idempotency_key=f"event:{event.id}:revision-owner",
            )
            return None
        constraints = {
            **previous.goal.constraints,
            **_directional_revision_constraints(decision.change_request),
        }
        goal = GoalSpec.from_dict(
            {
                **previous.goal.to_dict(),
                "text": previous.goal.text + ". Revision request: " + decision.change_request,
                "constraints": constraints,
            }
        )
        player = next(
            (item for item in snapshot.players if item.index == previous.goal.player_index),
            snapshot.players[0] if snapshot.players else None,
        )
        inputs_reader = getattr(self.bridge, "inputs", None)
        fluid_reader = getattr(self.bridge, "fluid_inputs", None)
        site_reader = getattr(self.bridge, "site_context", None)
        input_endpoints = (
            [item.to_dict() for item in inputs_reader(goal.force, goal.surface, goal.player_index)]
            if callable(inputs_reader)
            else snapshot.input_endpoints
        )
        fluid_endpoints = (
            [
                item.to_dict()
                for item in fluid_reader(
                    goal.force,
                    goal.surface,
                    goal.player_index,
                )
            ]
            if callable(fluid_reader)
            else snapshot.fluid_endpoints
        )
        site_context = (
            site_reader(
                goal.surface,
                goal.force,
                player.position.to_dict() if player else previous.anchor.to_dict(),
                96,
            )
            if callable(site_reader)
            else snapshot.site_context
        )
        snapshot = replace(
            snapshot,
            input_endpoints=input_endpoints,
            fluid_endpoints=fluid_endpoints,
            site_context=site_context,
        )
        goal = GoalSpec.from_dict(
            {
                **goal.to_dict(),
                "constraints": {
                    **goal.constraints,
                    "require_input_endpoints": True,
                    "site_blockers": list(
                        (
                            *site_context.get("blockers", []),
                            *site_context.get("power_poles", []),
                        )
                    ),
                },
            }
        )
        catalog = None
        if self.catalog_provider:
            catalog = PrototypeCatalog.from_dict(self.catalog_provider(goal.force))
        active_planner = self.planner or ProceduralPlanner()
        if (
            previous.planner_version
            in {
                GenericProductionCompiler.id,
                COMPACT_MIXED_PLANNER_VERSION,
            }
            or (
                catalog is not None
                and _catalog_requires_generic_production(
                    catalog,
                    goal.target_item,
                    {
                        str(value.get("item", ""))
                        for value in input_endpoints
                    },
                )
            )
        ):
            plan = GenericProductionCompiler(
                catalog or active_planner.catalog,
                active_planner,
            ).compile(
                goal,
                snapshot,
                revision=previous.revision + 1,
            )
        else:
            plan = active_planner.plan(
                goal,
                snapshot,
                catalog=catalog,
                revision=previous.revision + 1,
            )
        stage_plan = getattr(self.bridge, "stage_plan", None)
        if not callable(stage_plan):
            raise RuntimeError("bridge does not support protocol v2 staged plans")
        stage_plan(plan)
        self.state_store.save_plan(plan)
        self._say(
            f"Plan {plan.plan_id} now has revision {plan.revision}. Its previous approval is no longer valid.",
            player_index,
            idempotency_key=f"event:{event.id}:revision-staged",
        )
        return plan.to_task()

    def _stage_procedural_goal(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        decision: ReasonerDecision,
    ) -> CompanionTask:
        player = snapshot.player_for_event(event)
        if player is None:
            raise ValueError("cannot create a procedural plan without a player snapshot")
        planner = self.planner or ProceduralPlanner()
        inputs_reader = getattr(self.bridge, "inputs", None)
        fluid_reader = getattr(self.bridge, "fluid_inputs", None)
        site_reader = getattr(self.bridge, "site_context", None)
        input_endpoints = (
            [item.to_dict() for item in inputs_reader(player.force, player.surface, player.index)]
            if callable(inputs_reader)
            else snapshot.input_endpoints
        )
        fluid_endpoints = (
            [
                item.to_dict()
                for item in fluid_reader(
                    player.force,
                    player.surface,
                    player.index,
                )
            ]
            if callable(fluid_reader)
            else snapshot.fluid_endpoints
        )
        site_context = (
            site_reader(
                player.surface,
                player.force,
                player.position.to_dict(),
                96,
            )
            if callable(site_reader)
            else snapshot.site_context
        )
        snapshot = replace(
            snapshot,
            input_endpoints=input_endpoints,
            fluid_endpoints=fluid_endpoints,
            site_context=site_context,
        )
        catalog = None
        if self.catalog_provider:
            catalog = PrototypeCatalog.from_dict(self.catalog_provider(player.force))
        goal = GoalSpec(
            id=f"fc-goal-{event.id}",
            text=decision.goal or str(event.payload.get("text", "")),
            title=decision.title or "Factory goal",
            player_index=player.index,
            force=player.force,
            surface=player.surface,
            created_event_id=event.id,
            target_item=decision.target_item,
            target_rate=decision.target_rate,
            constraints={
                "preserve_existing": True,
                "allow_deconstruction": False,
                "cross_surface": False,
                "require_input_endpoints": True,
                "site_blockers": list(
                    (
                        *site_context.get("blockers", []),
                        *site_context.get("power_poles", []),
                    )
                ),
                **(decision.constraints or {}),
            },
        )
        use_generic = (
            catalog is not None
            and _catalog_requires_generic_production(
                catalog,
                goal.target_item,
                {
                    str(value.get("item", ""))
                    for value in input_endpoints
                },
            )
        )
        validator = getattr(self.bridge, "validate_plan", None)
        plan = None
        validation_errors: list[str] = []
        candidate_offsets = ((0, 0), (0, 24), (0, -24), (32, 0), (-32, 0), (32, 24), (32, -24))
        for offset_x, offset_y in candidate_offsets:
            candidate_goal = GoalSpec.from_dict(
                {
                    **goal.to_dict(),
                    "constraints": {
                        **goal.constraints,
                        "anchor_offset_x": offset_x,
                        "anchor_offset_y": offset_y,
                    },
                }
            )
            if use_generic:
                candidate = GenericProductionCompiler(
                    catalog,
                    planner,
                ).compile(candidate_goal, snapshot)
            else:
                candidate = planner.plan(
                    candidate_goal,
                    snapshot,
                    catalog=catalog,
                )
            if not callable(validator):
                plan = candidate
                break
            validation = validator(candidate)
            if validation.get("status") != "blocked":
                plan = candidate
                break
            validation_errors.extend(str(value) for value in validation.get("errors", []))
        if plan is None:
            raise RuntimeError(
                "no collision-free candidate area was found: "
                + "; ".join(validation_errors[:5])
            )
        stage_plan = getattr(self.bridge, "stage_plan", None)
        if not callable(stage_plan):
            raise RuntimeError("bridge does not support protocol v2 staged plans")
        stage_plan(plan)
        if self.state_store:
            self.state_store.save_plan(plan)
        task = plan.to_task()
        self._say(
            (
                f"I drafted {plan.plan_id} revision {plan.revision}: {plan.title}. "
                f"Review the preview and approve it when ready."
            ),
            player.index,
            idempotency_key=f"event:{event.id}:plan-drafted",
        )
        return task

    def activate_task(self, task_id: str) -> CompanionTask | None:
        task = self._find_task(task_id)
        if task is None:
            return None
        if task.status == TaskStatus.AWAITING_APPROVAL:
            task.mark_active()
            self.bridge.upsert_task(task)
            self._say(f"Task {task.id} is approved. I am getting to work.", task.target_player)
        return task

    def cancel_task(self, task_id: str) -> CompanionTask | None:
        task = self._find_task(task_id)
        if task is None:
            return None
        task.mark_cancelled()
        self.bridge.upsert_task(task)
        self._say(f"Task {task.id} cancelled.", task.target_player)
        return task

    def continue_active_tasks(self) -> list[CompanionTask]:
        changed: list[CompanionTask] = []
        for task in self.bridge.tasks():
            if task.status not in {TaskStatus.ACTIVE, TaskStatus.WORKING}:
                continue
            changed.append(self._advance_task(task))
        return changed

    def _advance_task(self, task: CompanionTask) -> CompanionTask:
        step = task.next_step()
        if step is None:
            task.status = TaskStatus.COMPLETE
            task.progress_note = "Task complete."
            self.bridge.upsert_task(task)
            self._say(f"Task {task.id} complete: {task.title}", task.target_player)
            return task

        protocol_v2_step = bool(task.revision_hash)
        if step.status == StepStatus.PENDING and not protocol_v2_step:
            task.mark_step_working(step.description)
            self.bridge.upsert_task(task)

        service_only = {StepType.CHAT}
        if not protocol_v2_step:
            service_only |= {StepType.INSPECT, StepType.RESERVE_MATERIALS, StepType.VERIFY}
        if step.type in service_only:
            task.mark_step_complete(step.description)
            self.bridge.upsert_task(task)
            if task.status == TaskStatus.COMPLETE:
                self._say(f"Task {task.id} complete: {task.title}", task.target_player)
            return task

        if protocol_v2_step and step.type == StepType.EXECUTE_PACKAGES:
            package_step = getattr(self.bridge, "work_package_step", None)
            if not callable(package_step):
                raise RuntimeError("bridge does not support work-package execution")
            canonical_task = task
            for package in task.work_packages:
                if str(package.get("status", "pending")) == "complete":
                    continue
                response = package_step(task.id, str(package.get("id", "")))
                if isinstance(response.get("task"), dict):
                    canonical_task = CompanionTask.from_dict(response["task"])
            if canonical_task.status == TaskStatus.BLOCKED:
                self._say(
                    f"Task {canonical_task.id} is blocked: {canonical_task.blocker}",
                    canonical_task.target_player,
                    idempotency_key=f"blocked:{canonical_task.id}:{canonical_task.current_step}",
                )
            return canonical_task

        response = self.bridge.worker_step(task.id, step)
        if isinstance(response.get("task"), dict):
            canonical_task = CompanionTask.from_dict(response["task"])
            if canonical_task.status == TaskStatus.BLOCKED:
                self._say(
                    f"Task {canonical_task.id} is blocked: {canonical_task.blocker}",
                    canonical_task.target_player,
                    idempotency_key=f"blocked:{canonical_task.id}:{canonical_task.current_step}",
                )
            elif canonical_task.status == TaskStatus.COMPLETE:
                self._say(
                    f"Task {canonical_task.id} complete: {canonical_task.title}",
                    canonical_task.target_player,
                    idempotency_key=f"complete:{canonical_task.id}",
                )
            return canonical_task

        result = str(response.get("status", "complete"))
        if result == "complete":
            task.mark_step_complete(str(response.get("message", step.description)))
        elif result == "working":
            task.mark_step_working(str(response.get("message", step.description)))
        else:
            task.mark_blocked(str(response.get("error") or response.get("message") or "Worker step blocked."))
            self._say(f"Task {task.id} is blocked: {task.blocker}", task.target_player)

        self.bridge.upsert_task(task)
        if task.status == TaskStatus.COMPLETE:
            self._say(f"Task {task.id} complete: {task.title}", task.target_player)
        return task

    def _find_task(self, task_id: str) -> CompanionTask | None:
        for task in self.bridge.tasks():
            if task.id == task_id:
                return task
        return None

    def _say(
        self,
        message: str,
        player_index: int | None = None,
        idempotency_key: str = "",
    ) -> dict:
        try:
            return self.bridge.say(
                message,
                player_index,
                idempotency_key=idempotency_key,
            )
        except TypeError:
            return self.bridge.say(message, player_index)


def _directional_revision_constraints(text: str) -> dict[str, float]:
    normalized = text.lower()
    offset_x = 0.0
    offset_y = 0.0
    if "east" in normalized or "right" in normalized:
        offset_x += 32
    if "west" in normalized or "left" in normalized:
        offset_x -= 32
    if "south" in normalized or "down" in normalized:
        offset_y += 24
    if "north" in normalized or "up" in normalized:
        offset_y -= 24
    return {"anchor_offset_x": offset_x, "anchor_offset_y": offset_y}


def _catalog_requires_generic_production(
    catalog: PrototypeCatalog,
    target_item: str,
    terminal_items: set[str],
) -> bool:
    visited: set[str] = set()

    def inspect(item: str) -> bool:
        if item in terminal_items or item in visited:
            return False
        visited.add(item)
        recipe = catalog.recipe_for_product(item)
        if recipe is None:
            return False
        if any(
            ingredient.type == "fluid"
            for ingredient in recipe.ingredients
        ):
            return True
        return any(
            inspect(ingredient.name)
            for ingredient in recipe.ingredients
            if ingredient.type == "item"
        )

    return inspect(target_item)
