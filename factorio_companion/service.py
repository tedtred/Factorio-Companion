from __future__ import annotations

import argparse
import logging
import time
from collections.abc import Callable

from factorio_companion.adapters import (
    EventDrivenMissionSupervisor,
    InMemoryTelemetryAdapter,
    RconEventAdapter,
    RconExecutionAdapter,
    RconMessageAdapter,
    RconMissionAdapter,
    RconWorldAdapter,
    ReasonerSupervisorAdapter,
    SiteWorkStager,
    SQLiteConversationAdapter,
    SQLiteEventJournalAdapter,
)
from factorio_companion.application import CompanionRuntime, HandleOrder, RuntimeCycle
from factorio_companion.bridge import BridgeError, FactorioBridge
from factorio_companion.config import Settings
from factorio_companion.domain.gameplay import (
    Observation,
)
from factorio_companion.foreman_tools import (
    ForemanToolRegistry,
    ForemanToolSpec,
    ToolPermission,
)
from factorio_companion.persistence.store import (
    CompanionStateStore,
    FreshDatabaseRequired,
)
from factorio_companion.reasoners import OPENAI_OBSERVATION_TOOLS, create_reasoner

LOGGER = logging.getLogger("factorio_companion")


class CompanionService:
    """Small process shell around the event-driven application runtime."""

    def __init__(
        self,
        runtime: CompanionRuntime,
        *,
        close_callbacks: tuple[Callable[[], None], ...] = (),
    ) -> None:
        self._runtime = runtime
        self._close_callbacks = close_callbacks

    def run_once(self) -> RuntimeCycle:
        return self._runtime.run_once()

    def run_forever(self, poll_seconds: float) -> None:
        LOGGER.info("Factorio Companion 2.0 service started")
        while True:
            self.run_once()
            time.sleep(poll_seconds)

    def close(self) -> None:
        for callback in self._close_callbacks:
            callback()


def build_service(settings: Settings) -> CompanionService:
    bridge = FactorioBridge.from_connection(
        settings.rcon_host,
        settings.rcon_port,
        settings.rcon_password,
        secret=settings.bridge_secret,
        snapshot_radius=settings.snapshot_radius,
        protocol_version=2,
    )
    bridge.auto_discover_sources = settings.auto_discover_sources
    try:
        store = CompanionStateStore(settings.state_path)
    except Exception:
        bridge.close()
        raise

    tool_registry = _inspection_registry(bridge, store)
    reasoner = create_reasoner(
        settings.reasoner,
        api_key=settings.openai_api_key,
        model=settings.openai_model,
        reasoning_effort=settings.openai_reasoning_effort,
        store_responses=settings.openai_store,
        tool_registry=tool_registry,
        state_store=store,
    )
    missions = RconMissionAdapter(bridge)
    telemetry = InMemoryTelemetryAdapter()
    mission_supervisor = EventDrivenMissionSupervisor(
        bridge,
        missions,
        store,
        telemetry,
    )
    conversations = SQLiteConversationAdapter(store)
    messages = RconMessageAdapter(bridge)
    orders = HandleOrder(
        RconWorldAdapter(bridge),
        ReasonerSupervisorAdapter(
            reasoner,
            mission_stager=mission_supervisor,
            site_work_stager=SiteWorkStager(bridge),
        ),
        missions,
        conversations,
        messages,
    )
    runtime = CompanionRuntime(
        RconEventAdapter(bridge),
        SQLiteEventJournalAdapter(store),
        orders,
        RconExecutionAdapter(bridge),
        telemetry,
        mission_supervisor,
        reconciliation_seconds=settings.reconciliation_seconds,
        actions_per_step=settings.actions_per_step,
    )
    return CompanionService(
        runtime,
        close_callbacks=(store.close, bridge.close),
    )


def _inspection_registry(
    bridge: FactorioBridge,
    store: CompanionStateStore,
) -> ForemanToolRegistry:
    registry = ForemanToolRegistry(store)

    def inspect(name: str, arguments: dict[str, object]) -> dict[str, object]:
        result = bridge.execute_observation_tool(name, dict(arguments))
        store.save_observation(Observation.from_dict(result))
        return result

    for schema in OPENAI_OBSERVATION_TOOLS:
        name = str(schema["name"])
        registry.register(
            ForemanToolSpec.from_openai_schema(
                schema,
                permission=ToolPermission.READ,
                group="conversation",
            ),
            lambda arguments, _context, tool_name=name: inspect(
                tool_name,
                arguments,
            ),
        )
    return registry


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run Factorio Companion 2.0.")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process one bounded event cycle, then exit.",
    )
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not settings.rcon_password:
        raise SystemExit("FACTORIO_RCON_PASSWORD must be set")

    try:
        service = build_service(settings)
    except FreshDatabaseRequired as exc:
        raise SystemExit(str(exc)) from exc
    try:
        if args.once:
            service.run_once()
        else:
            service.run_forever(settings.poll_seconds)
    except BridgeError as exc:
        LOGGER.error("Bridge error: %s", exc)
        raise SystemExit(1) from exc
    finally:
        service.close()
