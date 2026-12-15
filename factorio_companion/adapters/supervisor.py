from __future__ import annotations

from dataclasses import replace
from typing import Protocol

from factorio_companion.adapters.site_work import SiteWorkDeclined
from factorio_companion.contracts.errors import MissionEngineError
from factorio_companion.domain.mission import (
    Mission,
    MissionEnvelope,
    MissionSpec,
    MissionStage,
)
from factorio_companion.domain.world import WorldObservation
from factorio_companion.models import (
    BridgeEvent,
    PlayerSnapshot,
    Position,
    WorldSnapshot,
)
from factorio_companion.ports.supervisor import (
    PlayerOrder,
    SupervisionResult,
)
from factorio_companion.reasoners import Reasoner, ReasonerDecision
from factorio_companion.toolbox.operations import OperationError


class MissionOrderStager(Protocol):
    def stage_from_decision(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        decision: ReasonerDecision,
    ) -> object: ...


class SiteWorkOrderStager(Protocol):
    def stage(
        self,
        order: PlayerOrder,
        *,
        operation: str,
        target: str = "",
        radius: float = 0.0,
        upgrade_to: str = "",
    ) -> str: ...


class ReasonerSupervisorAdapter:
    """Adapts the established reasoner loop to the 2.0 supervision port."""

    def __init__(
        self,
        reasoner: Reasoner,
        zone_radius: float = 192,
        mission_stager: MissionOrderStager | None = None,
        site_work_stager: SiteWorkOrderStager | None = None,
    ) -> None:
        if zone_radius <= 0:
            raise ValueError("mission zone radius must be positive")
        self._reasoner = reasoner
        self._zone_radius = zone_radius
        self._mission_stager = mission_stager
        self._site_work_stager = site_work_stager

    def interpret(
        self,
        order: PlayerOrder,
        observation: WorldObservation,
    ) -> SupervisionResult:
        event = BridgeEvent(
            id=order.order_id,
            type="user_order",
            tick=observation.tick,
            payload={
                "text": order.text,
                "player_index": order.player_index,
                "player_name": order.player_name,
                "force": order.force,
                "surface": order.surface,
            },
        )
        snapshot = WorldSnapshot(
            tick=observation.tick,
            players=[
                PlayerSnapshot(
                    index=order.player_index,
                    name=order.player_name or f"player-{order.player_index}",
                    force=order.force,
                    surface=order.surface,
                    position=Position(order.position_x, order.position_y),
                )
            ],
            forces={order.force: {}},
            surfaces=[order.surface],
        )
        decision = _as_mission_decision(self._reasoner.decide(event, snapshot, []))
        reply = decision.reply.strip() or "I need a little more detail for that goal."
        if decision.intent == "site_work":
            if self._site_work_stager is None:
                return SupervisionResult(
                    "Removing, upgrading, and repairing existing entities is not "
                    "enabled in this service."
                )
            staged = self._site_work_stager.stage(
                order,
                operation=decision.site_operation,
                target=decision.site_target,
                radius=decision.site_radius,
                upgrade_to=decision.site_upgrade_to,
            )
            if isinstance(staged, SiteWorkDeclined):
                # Nothing was staged, so this is not a plan awaiting review.
                return SupervisionResult(
                    str(staged),
                    outcome="refusal",
                    missing_capability="no site work to plan",
                )
            return SupervisionResult(staged, outcome="proposal")
        if decision.intent in {"refuse", "refusal"}:
            return SupervisionResult(
                reply,
                outcome="refusal",
                missing_capability=decision.missing_capability or "unspecified",
            )
        if decision.intent == "keep_stocked":
            # Only the stock resolver may turn this into work or an answer.
            return SupervisionResult(
                "I can't keep a stock level topped up in this service: standing "
                "stock orders are not enabled.",
                outcome="refusal",
                missing_capability="standing stock orders",
            )
        if decision.intent == "ask_clarifying_question":
            return SupervisionResult(reply, outcome="question")
        if decision.intent not in {
            "create_goal",
            "create_mission",
            "create_task",
            "choose_factory_skill",
        }:
            return SupervisionResult(reply)

        if self._mission_stager is not None:
            try:
                self._mission_stager.stage_from_decision(event, snapshot, decision)
            except (MissionEngineError, OperationError, LookupError, ValueError) as exc:
                # Planning said no. The player gets the reason, not a crash and
                # not the reasoner's promise of work that will never start.
                return SupervisionResult(
                    f"I can't plan that yet: {exc}.",
                    outcome="refusal",
                    missing_capability=str(exc),
                )
            return SupervisionResult(reply, outcome="proposal")

        mission_id = f"fc-mission-{order.order_id}"
        mission_kind = decision.mission_kind or decision.skill or "factory_campaign"
        objective = (
            decision.mission_objective
            or decision.goal
            or decision.title
            or order.text
        )
        allowed_actions = ["construction", "configuration"]
        if decision.allow_research and decision.intent == "create_mission":
            allowed_actions.append("research")
        zone = {
            "id": f"{mission_id}-zone-1",
            "surface": order.surface,
            "area": {
                "left_top_x": order.position_x - self._zone_radius,
                "left_top_y": order.position_y - self._zone_radius,
                "right_bottom_x": order.position_x + self._zone_radius,
                "right_bottom_y": order.position_y + self._zone_radius,
            },
        }
        spec = MissionSpec(
            id=mission_id,
            objective=objective,
            title=decision.title or objective,
            owner_player=order.player_index,
            force=order.force,
            created_event_id=order.order_id,
            preferred_surfaces=(order.surface,),
            constraints={
                "mission_kind": mission_kind,
                "completion_target": decision.completion_target,
                "completion_amount": decision.completion_amount,
            },
        )
        envelope = MissionEnvelope(
            mission_id=mission_id,
            owner_player=order.player_index,
            force=order.force,
            approved_surfaces=(order.surface,),
            expansion_zones=(zone,),
            allowed_actions=tuple(allowed_actions),
            area_budget_tiles=int((self._zone_radius * 2) ** 2),
        )
        mission = Mission(
            spec=spec,
            envelope=envelope,
            stages=(
                MissionStage(
                    id=f"{mission_id}-stage-1",
                    mission_id=mission_id,
                    sequence=1,
                    kind=mission_kind,
                    objective=objective,
                ),
            ),
        )
        return SupervisionResult(reply, mission, outcome="proposal")


def _as_mission_decision(decision: ReasonerDecision) -> ReasonerDecision:
    """Carry a goal's product and rate into the fields mission staging reads."""

    if (
        decision.intent == "create_goal"
        and decision.target_item
        and not decision.completion_target
    ):
        return replace(
            decision,
            mission_kind=decision.mission_kind or "production_campaign",
            mission_objective=decision.mission_objective or decision.goal,
            completion_target=decision.target_item,
            completion_amount=decision.target_rate,
        )
    return decision
