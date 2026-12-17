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
from factorio_companion.adapters.fresh_start import (
    FreshStartSupervisor,
    is_fresh_start_mission,
    owns_execution,
)
from factorio_companion.application import CompanionRuntime, HandleOrder, RuntimeCycle
from factorio_companion.bridge import BridgeError, FactorioBridge
from factorio_companion.config import Settings, default_config_path
from factorio_companion.domain.gameplay import (
    Observation,
)
from factorio_companion.foreman_tools import (
    ForemanToolRegistry,
    ForemanToolSpec,
    ToolPermission,
)
from factorio_companion.model_setup import ModelSetup, ModelSwitch
from factorio_companion.persistence.store import (
    CompanionStateStore,
    FreshDatabaseRequired,
)
from factorio_companion.rcon import RconError
from factorio_companion.reasoners import (
    OPENAI_OBSERVATION_TOOLS,
    Reasoner,
    create_reasoner,
    is_mission_request,
)
from factorio_companion.toolbox.interpreter import CatalogReasoner
from factorio_companion.toolbox.source import BridgeCatalogSource
from factorio_companion.toolbox.stock_orders import StockOrderReasoner
from factorio_companion.toolbox.tools import register_catalog_tools

LOGGER = logging.getLogger("factorio_companion")


class CompanionService:
    """Small process shell around the event-driven application runtime."""

    def __init__(
        self,
        runtime: CompanionRuntime,
        *,
        close_callbacks: tuple[Callable[[], None], ...] = (),
        model_setup: ModelSetup | None = None,
    ) -> None:
        self._runtime = runtime
        self._close_callbacks = close_callbacks
        self._model_setup = model_setup

    def run_once(self) -> RuntimeCycle:
        return self._runtime.run_once()

    def run_forever(
        self,
        poll_seconds: float,
        *,
        retry_seconds: float = 5.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Serve until stopped, waiting out the times Factorio is not there.

        A player closes the game, loads another save, or starts the service
        before hosting. None of that should need the service restarted.
        """

        LOGGER.info("Factorio Companion 2.0 service started")
        waiting = False
        while True:
            try:
                if self._model_setup is not None:
                    self._model_setup.poll()
                self.run_once()
            except BridgeError as exc:
                if not isinstance(exc.__cause__, RconError | OSError):
                    # The mod answered and refused; waiting will not fix that.
                    raise
                if not waiting:
                    LOGGER.warning(
                        "Cannot reach the Factorio mod yet (%s). Waiting. Host "
                        "your save as a multiplayer game with the Factorio "
                        "Companion mod enabled.",
                        exc,
                    )
                    waiting = True
                sleep(retry_seconds)
                continue
            if waiting:
                LOGGER.info("Connected to Factorio.")
                waiting = False
            sleep(poll_seconds)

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

    return build_service_from(bridge, store, settings)


def build_service_from(
    bridge: FactorioBridge,
    store: CompanionStateStore,
    settings: Settings,
    *,
    reasoner: Reasoner | None = None,
) -> CompanionService:
    """Wire the runtime around an already-open bridge and state store.

    The task benchmark calls this with a recording bridge so it measures the
    same wiring the shipped service runs.
    """

    switch = ModelSwitch() if reasoner is None else None
    _, runtime = build_runtime(
        bridge, store, settings, reasoner=reasoner, model_switch=switch
    )
    model_setup = (
        ModelSetup(bridge, settings, switch, default_config_path())
        if switch is not None
        else None
    )
    return CompanionService(
        runtime,
        close_callbacks=(store.close, bridge.close),
        model_setup=model_setup,
    )


def build_runtime(
    bridge: FactorioBridge,
    store: CompanionStateStore,
    settings: Settings,
    *,
    reasoner: Reasoner | None = None,
    wrap_reasoner: Callable[[Reasoner], Reasoner] | None = None,
    model_switch: ModelSwitch | None = None,
) -> tuple[HandleOrder, CompanionRuntime]:
    catalog_source = BridgeCatalogSource(bridge)
    if reasoner is None:
        tool_registry = _inspection_registry(bridge, store)
        register_catalog_tools(tool_registry, catalog_source.index)

        def make_reasoner(current: Settings) -> Reasoner:
            return create_reasoner(
                current.reasoner,
                api_key=current.openai_api_key,
                model=current.openai_model,
                reasoning_effort=current.openai_reasoning_effort,
                store_responses=current.openai_store,
                anthropic_api_key=current.anthropic_api_key,
                anthropic_model=current.anthropic_model,
                tool_registry=tool_registry,
                state_store=store,
                wrap_offline=lambda offline: CatalogReasoner(
                    catalog_source, offline, is_mission_request
                ),
            )

        # The in-game setup window can replace the model while this runs.
        reasoner = (
            model_switch.bind(make_reasoner, settings)
            if model_switch is not None
            else make_reasoner(settings)
        )
    # Whatever reasoner asks for a stock level, the depot is counted here.
    reasoner = StockOrderReasoner(reasoner, catalog_source)
    if wrap_reasoner is not None:
        reasoner = wrap_reasoner(reasoner)
    missions = RconMissionAdapter(bridge)
    telemetry = InMemoryTelemetryAdapter()
    mission_supervisor = FreshStartSupervisor(
        bridge,
        store,
        EventDrivenMissionSupervisor(
            bridge,
            missions,
            store,
            telemetry,
            skip_mission=is_fresh_start_mission,
        ),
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
        driven_elsewhere=owns_execution,
    )
    return orders, runtime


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
    settings = Settings.load()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not settings.rcon_password:
        raise SystemExit(
            "No RCON password is configured. Run `factorio-companion setup` "
            f"first, or set FACTORIO_RCON_PASSWORD in {default_config_path()}."
        )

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
    except KeyboardInterrupt:
        LOGGER.info("Factorio Companion service stopped.")
    finally:
        service.close()
