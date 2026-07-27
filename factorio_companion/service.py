from __future__ import annotations

import argparse
import logging
import time

from .alerts import AlertEngine
from .bridge import BridgeError, FactorioBridge
from .config import Settings
from .copilot_models import Observation
from .mission_engine import MissionEngine, RuleBasedMissionStrategist
from .mission_reasoners import (
    OpenAIMissionStrategist,
    ResilientMissionStrategist,
)
from .planner import BlueSciencePlanner
from .procedural_planner import ProceduralPlanner
from .reasoners import Reasoner, create_reasoner
from .state_store import CompanionStateStore
from .task_engine import TaskEngine

LOGGER = logging.getLogger("factorio_companion")


class CompanionService:
    def __init__(
        self,
        bridge: FactorioBridge,
        reasoner: Reasoner,
        planner: BlueSciencePlanner | None = None,
        procedural_planner: ProceduralPlanner | None = None,
        state_store: CompanionStateStore | None = None,
        alert_engine: AlertEngine | None = None,
        observation_seconds: float = 30.0,
        mission_engine: MissionEngine | None = None,
    ):
        self.bridge = bridge
        self.reasoner = reasoner
        self.planner = planner or BlueSciencePlanner()
        self.procedural_planner = procedural_planner or ProceduralPlanner()
        self.state_store = state_store
        self.alert_engine = alert_engine
        self.observation_seconds = observation_seconds
        self._last_observation_at = 0.0
        mission_capable = all(
            callable(getattr(bridge, name, None))
            for name in (
                "capabilities",
                "technologies",
                "missions",
                "stage_mission",
                "mission_step",
                "queue_research",
            )
        )
        self.mission_engine = mission_engine or (
            MissionEngine(
                bridge=bridge,
                planner=self.procedural_planner,
                state_store=state_store,
            )
            if mission_capable
            else None
        )
        catalog_provider = getattr(bridge, "prototype_catalog", None)
        self.task_engine = TaskEngine(
            bridge=bridge,
            reasoner=reasoner,
            planner=self.procedural_planner,
            state_store=state_store,
            catalog_provider=catalog_provider if callable(catalog_provider) else None,
            mission_engine=self.mission_engine,
        )

    def run_forever(self, poll_seconds: float) -> None:
        LOGGER.info("Factorio Companion service started")
        while True:
            self.run_once()
            time.sleep(poll_seconds)

    def run_once(self) -> None:
        events = self.bridge.poll()
        if not events:
            LOGGER.debug("No bridge events")

        snapshot = None
        for event in events:
            if self.state_store and self.state_store.event_processed(event.id):
                self._ack_event(event.id)
                continue
            LOGGER.info("Handling bridge event %s:%s", event.id, event.type)
            snapshot = self._handle_event(event, snapshot)
            if self.state_store:
                self.state_store.mark_events_processed([event.id])
            self._ack_event(event.id)

        changed = self.task_engine.continue_active_tasks()
        if changed:
            LOGGER.info("Advanced %s active task(s)", len(changed))
        if self.mission_engine:
            advanced_missions = self.mission_engine.continue_active_missions()
            if advanced_missions:
                LOGGER.info("Advanced %s active mission(s)", len(advanced_missions))
        self._observe_and_alert(snapshot)

    def _handle_event(self, event, snapshot):
        if self.mission_engine:
            self.mission_engine.handle_event(event)
        if event.type == "user_order":
            snapshot = snapshot or self.bridge.snapshot()
            task = self.task_engine.handle_user_order(event, snapshot)
            if task:
                LOGGER.info("Drafted task %s: %s", task.id, task.title)
        elif event.type == "task_approved":
            task_id = str(event.payload.get("task_id", ""))
            if task_id:
                self.task_engine.activate_task(task_id)
        elif event.type == "task_cancelled":
            task_id = str(event.payload.get("task_id", ""))
            if task_id:
                self.task_engine.cancel_task(task_id)
        elif event.type == "plan_approved":
            plan_id = str(event.payload.get("plan_id", ""))
            task_id = str(event.payload.get("task_id", ""))
            if task_id:
                self.task_engine.activate_task(task_id)
            elif plan_id and int(event.payload.get("protocol_version", 1)) < 2:
                response = self.bridge.apply(plan_id)
                LOGGER.info("Applied approved plan %s: %s", plan_id, response.get("status"))
        elif event.type == "persona_updated":
            if self.state_store:
                self.state_store.set_memory(
                    int(event.payload.get("player_index", 0)),
                    "persona",
                    str(event.payload.get("persona", "practical teammate")),
                )
        elif event.type in {
            "plan_denied",
            "paused",
            "resumed",
            "plan_applied",
            "plan_blocked",
            "preview_requested",
        }:
            LOGGER.info("Observed %s", event.type)
        else:
            LOGGER.debug("Ignoring event type %s", event.type)
        return snapshot

    def _ack_event(self, event_id: int) -> None:
        ack = getattr(self.bridge, "ack_events", None)
        if callable(ack):
            ack([event_id])

    def _observe_and_alert(self, snapshot) -> None:
        if self.alert_engine is None and self.state_store is None:
            return
        now = time.monotonic()
        if snapshot is None and now - self._last_observation_at < self.observation_seconds:
            return
        snapshot = snapshot or self.bridge.snapshot()
        self._last_observation_at = now
        if self.state_store:
            self.state_store.save_observation(_snapshot_observation(snapshot))
        if self.alert_engine is None:
            return
        for alert in self.alert_engine.evaluate(snapshot):
            publish = getattr(self.bridge, "publish_alert", None)
            if callable(publish):
                publish(
                    alert.fingerprint,
                    alert.message,
                    alert.player_index,
                    alert.severity.value,
                    alert.data,
                    alert.tick,
                )
            else:
                self.bridge.say(alert.message, alert.player_index)


def build_service(settings: Settings) -> CompanionService:
    bridge = FactorioBridge.from_connection(
        settings.rcon_host,
        settings.rcon_port,
        settings.rcon_password,
        secret=settings.bridge_secret,
        snapshot_radius=settings.snapshot_radius,
    )
    state_store = CompanionStateStore(settings.state_path)

    def execute_observation_tool(name: str, arguments: dict) -> dict:
        result = bridge.execute_observation_tool(name, arguments)
        state_store.save_observation(Observation.from_dict(result))
        return result

    reasoner = create_reasoner(
        settings.reasoner,
        api_key=settings.openai_api_key,
        model=settings.openai_model,
        reasoning_effort=settings.openai_reasoning_effort,
        store_responses=settings.openai_store,
        tool_executor=execute_observation_tool,
        state_store=state_store,
    )
    mission_strategist = RuleBasedMissionStrategist()
    if settings.reasoner.strip().lower() in {"openai", "responses"}:
        def execute_mission_tool(name: str, arguments: dict) -> dict:
            mission_id = str(arguments.get("mission_id", ""))
            force = str(arguments.get("force", "player"))
            surface = str(arguments.get("surface", "nauvis"))
            if name == "inspect_mission":
                mission = next(
                    (
                        value
                        for value in bridge.missions(force=force)
                        if value.spec.id == mission_id
                    ),
                    None,
                )
                return {
                    "ok": mission is not None,
                    "mission": mission.to_dict() if mission else None,
                    "local_summary": state_store.mission_summary(mission_id),
                }
            if name == "inspect_technologies":
                return {
                    "ok": True,
                    "technologies": [
                        value.to_dict()
                        for value in bridge.technologies(force)
                    ],
                }
            if name == "inspect_capabilities":
                return {
                    "ok": True,
                    "capabilities": bridge.capabilities(force).to_dict(),
                }
            if name in {"inspect_production", "inspect_logistics"}:
                category = (
                    "production"
                    if name == "inspect_production"
                    else "logistics"
                )
                return bridge.observe(
                    category,
                    force=force,
                    surface=surface,
                ).to_dict()
            if name == "inspect_resources":
                snapshot = bridge.snapshot()
                mission = next(
                    (
                        value
                        for value in bridge.missions(force=force)
                        if value.spec.id == mission_id
                    ),
                    None,
                )
                owner = mission.spec.owner_player if mission else 0
                player = next(
                    (value for value in snapshot.players if value.index == owner),
                    snapshot.players[0] if snapshot.players else None,
                )
                return {
                    "ok": True,
                    "site_context": bridge.site_context(
                        surface,
                        force,
                        player.position.to_dict() if player else {"x": 0, "y": 0},
                        512,
                    ),
                }
            if name == "inspect_verification":
                mission = next(
                    (
                        value
                        for value in bridge.missions(force=force)
                        if value.spec.id == mission_id
                    ),
                    None,
                )
                return {
                    "ok": mission is not None,
                    "blocker": mission.blocker if mission else "mission not found",
                    "tasks": [
                        task.to_dict()
                        for task in bridge.tasks()
                        if task.mission_id == mission_id
                    ],
                }
            raise BridgeError(f"unsupported mission inspection tool: {name}")

        mission_strategist = ResilientMissionStrategist(
            OpenAIMissionStrategist(
                api_key=settings.openai_api_key,
                model=settings.openai_model,
                reasoning_effort=settings.openai_reasoning_effort,
                store_responses=settings.openai_store,
                tool_executor=execute_mission_tool,
                state_store=state_store,
            )
        )
    mission_engine = MissionEngine(
        bridge=bridge,
        strategist=mission_strategist,
        planner=ProceduralPlanner(),
        state_store=state_store,
    )
    alert_engine = AlertEngine(state_store, cooldown_seconds=settings.alert_cooldown_seconds)
    return CompanionService(
        bridge=bridge,
        reasoner=reasoner,
        planner=BlueSciencePlanner(),
        procedural_planner=ProceduralPlanner(),
        state_store=state_store,
        alert_engine=alert_engine,
        observation_seconds=settings.observation_seconds,
        mission_engine=mission_engine,
    )


def _snapshot_observation(snapshot) -> Observation:
    return Observation(
        category="overview",
        tick=snapshot.tick,
        force="shared",
        surface="shared",
        player_index=0,
        data={
            "forces": snapshot.forces,
            "surfaces": snapshot.surfaces,
            "planets": snapshot.planets,
            "tasks": snapshot.tasks,
            "workers": snapshot.workers,
            "production": snapshot.production,
            "fluids": snapshot.fluids,
            "power": snapshot.power,
            "logistics": snapshot.logistics,
            "machine_status": snapshot.machine_status,
            "platforms": snapshot.platforms,
        },
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the Factorio Companion service.")
    parser.add_argument("--once", action="store_true", help="Poll and process one batch of bridge events, then exit.")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if not settings.rcon_password:
        raise SystemExit("FACTORIO_RCON_PASSWORD must be set")

    service = build_service(settings)
    try:
        if args.once:
            service.run_once()
        else:
            service.run_forever(settings.poll_seconds)
    except BridgeError as exc:
        LOGGER.error("Bridge error: %s", exc)
        raise SystemExit(1) from exc
