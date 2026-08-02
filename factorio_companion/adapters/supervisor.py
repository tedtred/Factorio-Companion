from __future__ import annotations

import hashlib
import json
from typing import Protocol

from factorio_companion.domain.mission import Mission, MissionStage, MissionZone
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


class MissionOrderStager(Protocol):
    def stage_from_decision(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        decision: ReasonerDecision,
    ) -> object: ...


class ReasonerSupervisorAdapter:
    """Adapts the established reasoner loop to the 2.0 supervision port."""

    def __init__(
        self,
        reasoner: Reasoner,
        zone_radius: float = 192,
        mission_stager: MissionOrderStager | None = None,
    ) -> None:
        if zone_radius <= 0:
            raise ValueError("mission zone radius must be positive")
        self._reasoner = reasoner
        self._zone_radius = zone_radius
        self._mission_stager = mission_stager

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
        decision = self._reasoner.decide(event, snapshot, [])
        reply = decision.reply.strip() or "I need a little more detail for that goal."
        if decision.intent not in {
            "create_goal",
            "create_mission",
            "create_task",
            "choose_factory_skill",
        }:
            return SupervisionResult(reply)

        if self._mission_stager is not None:
            self._mission_stager.stage_from_decision(event, snapshot, decision)
            return SupervisionResult(reply)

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
        zone = MissionZone(
            id=f"{mission_id}-zone-1",
            surface=order.surface,
            left_top_x=order.position_x - self._zone_radius,
            left_top_y=order.position_y - self._zone_radius,
            right_bottom_x=order.position_x + self._zone_radius,
            right_bottom_y=order.position_y + self._zone_radius,
        )
        envelope_hash = _envelope_hash(
            mission_id=mission_id,
            owner_player=order.player_index,
            force=order.force,
            surface=order.surface,
            zone=zone,
            allowed_actions=tuple(allowed_actions),
            objective=objective,
            kind=mission_kind,
            architecture=decision.mission_architecture or "auto",
            completion_target=decision.completion_target,
            completion_amount=decision.completion_amount,
        )
        mission = Mission(
            id=mission_id,
            objective=objective,
            owner_player=order.player_index,
            force=order.force,
            envelope_hash=envelope_hash,
            material_budget=(),
            stages=(
                MissionStage(
                    id=f"{mission_id}-stage-1",
                    kind=mission_kind,
                ),
            ),
            approved_surfaces=(order.surface,),
            allowed_actions=tuple(allowed_actions),
            area_budget_tiles=int((self._zone_radius * 2) ** 2),
            zones=(zone,),
            kind=mission_kind,
            architecture=decision.mission_architecture or "auto",
            completion_target=decision.completion_target,
            completion_amount=decision.completion_amount,
        )
        return SupervisionResult(reply, mission)


def _envelope_hash(
    *,
    mission_id: str,
    owner_player: int,
    force: str,
    surface: str,
    zone: MissionZone,
    allowed_actions: tuple[str, ...],
    objective: str,
    kind: str,
    architecture: str,
    completion_target: str,
    completion_amount: float,
) -> str:
    wire = {
        "allowed_actions": list(allowed_actions),
        "architecture": architecture,
        "completion_amount": completion_amount,
        "completion_target": completion_target,
        "force": force,
        "kind": kind,
        "mission_id": mission_id,
        "objective": objective,
        "owner_player": owner_player,
        "surface": surface,
        "zone": {
            "bottom": zone.right_bottom_y,
            "id": zone.id,
            "left": zone.left_top_x,
            "right": zone.right_bottom_x,
            "surface": zone.surface,
            "top": zone.left_top_y,
        },
    }
    canonical = json.dumps(wire, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
