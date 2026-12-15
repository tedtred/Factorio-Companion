"""Stage remove, upgrade, repair, and ammunition plans against the live factory."""

from __future__ import annotations

from typing import Any, Protocol

from factorio_companion.domain.actions import Point
from factorio_companion.domain.factory_model import (
    FactoryModel,
    FactoryScan,
    SiteOperation,
)
from factorio_companion.domain.planning import PlanRevision
from factorio_companion.planning.site_work import (
    NothingInReach,
    SiteWorkOutcome,
    SiteWorkPlanner,
    SiteWorkRefusal,
    SiteWorkRequest,
    widened,
)
from factorio_companion.ports.supervisor import PlayerOrder

_SCAN_MODES = {
    SiteOperation.REMOVE: "all",
    SiteOperation.UPGRADE: "upgradeable",
    SiteOperation.REPAIR: "damaged",
    SiteOperation.LOAD_AMMO: "turrets",
    SiteOperation.LOAD_FUEL: "vehicles",
}


class SiteWorkBridge(Protocol):
    def factory_scan(
        self,
        surface: str,
        force: str,
        center: dict[str, float],
        radius: float,
        *,
        mode: str = "all",
    ) -> FactoryScan: ...

    def factory_model(
        self,
        surface: str,
        force: str,
        center: dict[str, float],
        radius: int = 96,
    ) -> FactoryModel: ...

    def stage_plan(self, plan: PlanRevision) -> dict[str, Any]: ...


class SiteWorkDeclined(str):
    """A reply that says why nothing was staged, not a plan to review."""


class SiteWorkStager:
    """Turns one site-work order into a plan awaiting the player's approval.

    The plan is never auto-approved here: it is staged outside any mission, so
    the mod holds it at `pending_approval` until the player approves the exact
    revision they were shown.
    """

    def __init__(
        self,
        bridge: SiteWorkBridge,
        planner: SiteWorkPlanner | None = None,
    ) -> None:
        self._bridge = bridge
        self._planner = planner or SiteWorkPlanner()

    def _plan(self, order: PlayerOrder, request: SiteWorkRequest) -> SiteWorkOutcome:
        center = {"x": request.center.x, "y": request.center.y}
        scan = self._bridge.factory_scan(
            order.surface,
            order.force,
            center,
            request.effective_radius,
            mode=_SCAN_MODES[request.operation],
        )
        # Radius 1 keeps the summary cheap; depots are listed surface-wide.
        depots = self._bridge.factory_model(
            order.surface,
            order.force,
            center,
            1,
        ).supply_depots
        return self._planner.compile(request, scan, depots)

    def stage(
        self,
        order: PlayerOrder,
        *,
        operation: str,
        target: str = "",
        radius: float = 0.0,
        upgrade_to: str = "",
    ) -> str:
        try:
            site_operation = SiteOperation(operation.strip().lower())
        except ValueError:
            return SiteWorkDeclined(
                "I can remove, upgrade, repair, or load ammunition into what is "
                "already built, and refuel vehicles. Which of those do you want?"
            )
        request = SiteWorkRequest(
            operation=site_operation,
            request_id=str(order.order_id),
            player_index=order.player_index,
            force=order.force,
            surface=order.surface,
            center=Point(order.position_x, order.position_y),
            radius=max(0.0, radius),
            target=target,
            upgrade_to=upgrade_to,
            text=order.text,
        )
        try:
            try:
                outcome = self._plan(order, request)
            except NothingInReach:
                wider = widened(request)
                if wider is None:
                    raise
                outcome = self._plan(order, wider)
        except SiteWorkRefusal as exc:
            return SiteWorkDeclined(str(exc))
        response = self._bridge.stage_plan(outcome.plan)
        plan = outcome.plan
        staged_id = str(dict(response.get("plan") or {}).get("id") or plan.plan_id)
        parts = [plan.summary]
        if plan.required_items:
            parts.append(
                "Needs "
                + ", ".join(
                    f"{count} {name}" for name, count in plan.required_items.items()
                )
                + " in the depot."
            )
        if outcome.skipped:
            parts.append("Left alone: " + ", ".join(outcome.skipped) + ".")
        if site_operation == SiteOperation.REMOVE:
            parts.append("Nothing is removed until you approve.")
        parts.append(f"Review the marked entities, then run /fc approve {staged_id}.")
        return " ".join(parts)
