from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Protocol

from factorio_companion.adapters.mission_coordinator import MissionCoordinator
from factorio_companion.application.mission_supervision import (
    HandleMissionEvent,
    ReconcileMission,
)
from factorio_companion.domain.events import DurableEvent
from factorio_companion.domain.mission import MissionState
from factorio_companion.domain.technology import (
    CapabilitySnapshot,
)
from factorio_companion.domain.world import CatalogIdentity, CatalogSnapshot
from factorio_companion.models import BridgeEvent, WorldSnapshot
from factorio_companion.persistence.store import CompanionStateStore
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.ports.mission import MissionPort
from factorio_companion.ports.telemetry import TelemetryPort
from factorio_companion.reasoners import ReasonerDecision


class MissionRuntimePort(Protocol):
    def stage_from_decision(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        decision: ReasonerDecision,
    ) -> MissionState: ...

    def handle_event(self, event: BridgeEvent) -> None: ...

    def advance_mission(
        self,
        mission_id: str,
        *,
        reconsider: bool = False,
    ) -> MissionState | None: ...


class LegacyMissionProgressAdapter:
    def __init__(
        self,
        runtime: MissionRuntimePort,
        skip: Callable[[str], bool] | None = None,
    ) -> None:
        self._runtime = runtime
        self._skip = skip or (lambda _mission_id: False)

    def handle_event(self, event: DurableEvent) -> None:
        if self._skip(event.mission_id):
            return
        self._runtime.handle_event(_legacy_event(event))

    def advance_mission(
        self,
        mission_id: str,
        *,
        reconsider: bool = False,
    ) -> MissionState | None:
        if self._skip(mission_id):
            return None
        return self._runtime.advance_mission(
            mission_id,
            reconsider=reconsider,
        )


class CachedMissionBridge:
    """Adds the persistent catalog cache to the established mission bridge."""

    def __init__(
        self,
        bridge: Any,
        store: CompanionStateStore,
        telemetry: TelemetryPort | None = None,
    ) -> None:
        self._bridge = bridge
        self._store = store
        self._telemetry = telemetry
        self._capabilities: dict[str, CapabilitySnapshot] = {}
        self._profiles: dict[str, Any] = {}

    def capabilities(self, force: str = "player") -> CapabilitySnapshot:
        capabilities = self._bridge.capabilities(force)
        self._capabilities[force] = capabilities
        return capabilities

    def prototype_catalog(
        self,
        force: str = "player",
        page_size: int = 100,
    ) -> dict[str, Any]:
        capabilities = self._capabilities.get(force)
        if capabilities is None:
            capabilities = self.capabilities(force)
        profile = self._profiles.get(force)
        if profile is None:
            profile = self._bridge.world_profile("nauvis", force)
            self._profiles[force] = profile
        identity = CatalogIdentity(
            force=force,
            capability_fingerprint=capabilities.fingerprint,
            game_version=str(profile.game_version or profile.base_version),
            mod_versions=tuple(sorted(profile.active_mods.items())),
        )
        cached = self._store.load_catalog_snapshot(identity)
        if cached is not None:
            self._increment("catalog.cache.hit")
            return _decode_catalog(cached)
        self._increment("catalog.cache.miss")
        catalog = self._bridge.prototype_catalog(force, page_size)
        self._store.save_catalog_snapshot(
            CatalogSnapshot(
                identity=identity,
                recipes_json=_canonical(catalog.get("recipes", ())),
                machines_json=_canonical(catalog.get("machines", ())),
                items_json=_canonical(catalog.get("items", ())),
                entities_json=_canonical(catalog.get("entities", ())),
                resources_json=_canonical(catalog.get("resources", ())),
            )
        )
        return catalog

    def __getattr__(self, name: str) -> object:
        return getattr(self._bridge, name)

    def _increment(self, name: str) -> None:
        if self._telemetry is not None:
            self._telemetry.increment(name)


class EventDrivenMissionSupervisor:
    """Stages and advances only missions named by events or reconciliation."""

    def __init__(
        self,
        bridge: Any,
        missions: MissionPort,
        store: CompanionStateStore,
        telemetry: TelemetryPort | None = None,
        engine: MissionRuntimePort | None = None,
        skip_mission: Callable[[str], bool] | None = None,
    ) -> None:
        self._missions = missions
        self._telemetry = telemetry
        self._engine = engine or MissionCoordinator(
            bridge=CachedMissionBridge(bridge, store, telemetry),
            planner=ProceduralPlanner(),
            state_store=store,
        )
        # Missions another lifecycle runs itself are left alone here.
        progress = LegacyMissionProgressAdapter(self._engine, skip_mission)
        self._handle_event = HandleMissionEvent(progress)
        self._reconcile = ReconcileMission(missions, progress, telemetry)

    def stage_from_decision(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        decision: ReasonerDecision,
    ) -> MissionState:
        mission = self._engine.stage_from_decision(event, snapshot, decision)
        self._increment("mission.staged")
        return mission

    def on_event(self, event: DurableEvent) -> None:
        self._handle_event.execute(event)

    def reconcile(self, limit: int = 100) -> int:
        return self._reconcile.execute(limit)

    def tick(self) -> None:
        return None

    def _increment(self, name: str, amount: float = 1) -> None:
        if self._telemetry is not None:
            self._telemetry.increment(name, amount)


def _legacy_event(event: DurableEvent) -> BridgeEvent:
    payload: dict[str, Any] = {
        name: _attribute(value) for name, value in event.attributes
    }
    values: tuple[tuple[str, object], ...] = (
        ("player_index", event.player_index),
        ("player_name", event.player_name),
        ("force", event.force),
        ("surface", event.surface),
        ("text", event.text),
        ("mission_id", event.mission_id),
        ("plan_id", event.plan_id),
        ("execution_id", event.execution_id),
    )
    for name, value in values:
        if value not in {"", 0}:
            payload[name] = value
    if event.position_x or event.position_y:
        payload["position"] = {"x": event.position_x, "y": event.position_y}
    return BridgeEvent(event.id, event.kind, event.tick, payload)


def _attribute(value: str) -> object:
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _decode_catalog(snapshot: CatalogSnapshot) -> dict[str, Any]:
    return {
        "recipes": json.loads(snapshot.recipes_json),
        "machines": json.loads(snapshot.machines_json),
        "items": json.loads(snapshot.items_json),
        "entities": json.loads(snapshot.entities_json),
        "resources": json.loads(snapshot.resources_json),
    }
