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
from factorio_companion.reasoners import (
    MAX_REQUEST_PARTS,
    Reasoner,
    ReasonerDecision,
)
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
        event, snapshot = self._event(order, observation)
        decision = _as_mission_decision(self._reasoner.decide(event, snapshot, []))
        if decision.intent == "several_requests":
            return self._interpret_parts(order, observation, decision)
        return self._carry_out(order, event, snapshot, decision)

    @staticmethod
    def _event(
        order: PlayerOrder,
        observation: WorldObservation,
    ) -> tuple[BridgeEvent, WorldSnapshot]:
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
        return event, snapshot

    def _interpret_parts(
        self,
        order: PlayerOrder,
        observation: WorldObservation,
        split: ReasonerDecision,
    ) -> SupervisionResult:
        """Handle each part of a split message as a request of its own.

        Every part goes back through the reasoner and the same staging as a
        message sent alone, under an id of its own. Production lines from
        several parts become one mission that builds them one after another,
        because two missions planned at once would pick the same ground.
        """

        texts = [text for text in split.parts if text.strip()]
        if len(texts) < 2:
            # Nothing to split: answer with what the reasoner said.
            return SupervisionResult(
                split.reply.strip() or "I need a little more detail for that goal.",
                outcome="question" if not split.reply.strip() else "reply",
            )
        dropped = texts[MAX_REQUEST_PARTS:]
        decided: list[tuple[PlayerOrder, BridgeEvent, WorldSnapshot, ReasonerDecision]] = []
        for number, text in enumerate(texts[:MAX_REQUEST_PARTS], start=1):
            part = replace(
                order,
                text=text,
                order_id=_part_order_id(order.order_id, number),
            )
            event, snapshot = self._event(part, observation)
            decision = _as_mission_decision(self._reasoner.decide(event, snapshot, []))
            decided.append((part, event, snapshot, decision))
        decided = _merge_production_lines(decided)
        results: list[SupervisionResult] = []
        mission_taken = False
        for part, event, snapshot, decision in decided:
            if decision.intent == "several_requests":
                results.append(
                    SupervisionResult(
                        f"I could not break '{part.text}' down any further. "
                        "Ask for it on its own.",
                        outcome="question",
                    )
                )
                continue
            result = self._carry_out(part, event, snapshot, decision)
            if result.mission is not None:
                if mission_taken:
                    result = SupervisionResult(
                        f"I can start one mission per message here, so "
                        f"'{part.text}' is not started. Ask for it again once "
                        "the first is under way.",
                        outcome="refusal",
                        missing_capability="several missions in one message",
                    )
                mission_taken = mission_taken or result.mission is not None
            results.append(result)
        sentences = [split.reply.strip()] if split.reply.strip() else []
        sentences.extend(result.reply.strip() for result in results)
        if dropped:
            sentences.append(
                f"That message held more than {MAX_REQUEST_PARTS} jobs. I left "
                "out: " + "; ".join(dropped) + ". Ask for those again."
            )
        outcomes = {result.outcome for result in results}
        outcome = next(
            (
                value
                for value in ("proposal", "question", "reply", "refusal")
                if value in outcomes
            ),
            "reply",
        )
        missing = "; ".join(
            result.missing_capability
            for result in results
            if result.missing_capability
        )
        return SupervisionResult(
            " ".join(sentences),
            next((r.mission for r in results if r.mission is not None), None),
            outcome=outcome,
            missing_capability=missing if outcome == "refusal" else "",
        )

    def _carry_out(
        self,
        order: PlayerOrder,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        decision: ReasonerDecision,
    ) -> SupervisionResult:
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


# Ids for the parts of a split message, far above any id the mod hands out.
_PART_ID_BASE = 1_000_000_000
_PRODUCTION_KINDS = frozenset({"", "production_campaign", "factory_campaign"})


def _part_order_id(order_id: int, number: int) -> int:
    return _PART_ID_BASE + order_id * (MAX_REQUEST_PARTS + 1) + number


def _is_production_line(decision: ReasonerDecision) -> bool:
    return (
        decision.intent in {"create_goal", "create_mission"}
        and decision.mission_kind in _PRODUCTION_KINDS
        and bool(decision.completion_target)
        and decision.completion_amount > 0
        and not decision.operations
        and not decision.stock_targets
    )


_Part = tuple[PlayerOrder, BridgeEvent, WorldSnapshot, ReasonerDecision]


def _merge_production_lines(parts: list[_Part]) -> list[_Part]:
    """Fold every production line after the first into the first one's mission."""

    parts = _merge_rail_outposts(_merge_stock_orders(parts))
    lines = [index for index, part in enumerate(parts) if _is_production_line(part[3])]
    if len(lines) < 2:
        return parts
    first = lines[0]
    order, event, snapshot, decision = parts[first]
    others = [parts[index][3] for index in lines[1:]]
    targets = [(decision.completion_target, decision.completion_amount)]
    targets.extend(
        (other.completion_target, other.completion_amount) for other in others
    )
    listing = [f"{rate:g} {item.replace('-', ' ')} per minute" for item, rate in targets]
    merged = replace(
        decision,
        intent="create_mission",
        mission_kind="production_campaign",
        title=(" and ".join(listing))[:64],
        mission_objective="Produce " + ", ".join(listing) + ".",
        reply=(
            "I'll plan one mission with a line for "
            + ", ".join(listing[:-1])
            + " and "
            + listing[-1]
            + ", built one after another. You will get the plan to approve "
            "before anything is built."
        ),
        extra_targets=tuple(targets[1:]),
        allow_research=decision.allow_research
        and all(other.allow_research for other in others),
    )
    kept = [
        part for index, part in enumerate(parts) if index not in set(lines[1:])
    ]
    position = kept.index(parts[first])
    kept[position] = (order, event, snapshot, merged)
    return kept


def _merge_rail_outposts(parts: list[_Part]) -> list[_Part]:
    """Keep one rail outpost when a message was cut into one per ore.

    A rail outpost mission already mines and ships every ore it supports, so
    a second one asks for the same build again.
    """

    seen = False
    kept: list[_Part] = []
    for part in parts:
        decision = part[3]
        if decision.intent == "create_mission" and (
            decision.mission_kind == "rail_outpost"
        ):
            if seen:
                continue
            seen = True
        kept.append(part)
    return kept


def _merge_stock_orders(parts: list[_Part]) -> list[_Part]:
    """Fold plain stock orders from several parts into one stock mission."""

    stock = [
        index
        for index, part in enumerate(parts)
        if part[3].intent == "create_mission"
        and part[3].mission_kind == "stock_campaign"
        and part[3].stock_targets
        and not part[3].operations
        and not part[3].stock_mall
    ]
    if len(stock) < 2:
        return parts
    first = stock[0]
    order, event, snapshot, decision = parts[first]
    others = [parts[index][3] for index in stock[1:]]
    seen = {str(target.get("item", "")) for target in decision.stock_targets}
    targets = list(decision.stock_targets)
    for other in others:
        for target in other.stock_targets:
            if str(target.get("item", "")) not in seen:
                seen.add(str(target.get("item", "")))
                targets.append(target)
    merged = replace(
        decision,
        stock_targets=tuple(targets),
        reply=" ".join(
            value.reply.strip() for value in (decision, *others) if value.reply.strip()
        ),
    )
    dropped = set(stock[1:])
    return [
        (order, event, snapshot, merged) if index == first else part
        for index, part in enumerate(parts)
        if index not in dropped
    ]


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
