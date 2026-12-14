from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Protocol

from factorio_companion.contracts import (
    decode_execution,
    decode_mission,
    encode_execution,
    encode_mission,
    encode_plan_revision,
)
from factorio_companion.domain.events import DurableEvent, EventPage
from factorio_companion.domain.execution import ExecutionState, PackageProgress
from factorio_companion.domain.mission import Mission, MissionStatus
from factorio_companion.domain.planning import PlanRevision
from factorio_companion.domain.world import (
    CatalogIdentity,
    CatalogSnapshot,
    Metric,
    WorldObservation,
)


class BridgeClient(Protocol):
    def request(
        self,
        operation: str,
        payload: dict[str, Any] | None = None,
        *,
        idempotency_key: str = "",
    ) -> dict[str, Any]: ...

    def prototype_catalog(
        self,
        force: str = "player",
        page_size: int = 100,
    ) -> dict[str, Any]: ...


class RconWorldAdapter:
    def __init__(self, bridge: BridgeClient) -> None:
        self._bridge = bridge

    def capability_identity(self, force: str) -> CatalogIdentity:
        response = self._bridge.request("capabilities", {"force": force})
        capabilities = _mapping(response.get("capabilities"))
        surfaces = tuple(str(value) for value in capabilities.get("surfaces", ()))
        profile_response = self._bridge.request(
            "world_profile",
            {
                "force": force,
                "surface": surfaces[0] if surfaces else "nauvis",
            },
        )
        profile = _mapping(profile_response.get("world_profile"))
        active_mods = _mapping(profile.get("active_mods"))
        return CatalogIdentity(
            force=force,
            capability_fingerprint=str(capabilities.get("fingerprint", "")),
            game_version=str(
                profile.get("game_version") or profile.get("base_version") or ""
            ),
            mod_versions=tuple(
                sorted(
                    (str(name), str(version)) for name, version in active_mods.items()
                )
            ),
        )

    def observe(self, force: str, surface: str) -> WorldObservation:
        response = self._bridge.request(
            "observe",
            {"category": "overview", "force": force, "surface": surface},
        )
        observation = _mapping(response.get("observation"))
        metrics: list[Metric] = []
        _collect_metrics("", observation.get("data"), metrics)
        return WorldObservation(
            tick=int(observation.get("tick", 0)),
            force=str(observation.get("force") or force),
            surface=str(observation.get("surface") or surface),
            metrics=tuple(metrics),
        )


class RconEventAdapter:
    def __init__(self, bridge: BridgeClient) -> None:
        self._bridge = bridge

    def poll(self, *, after: int, limit: int) -> EventPage:
        response = self._bridge.request(
            "poll",
            {"after": max(0, after), "limit": max(1, min(100, limit))},
        )
        return EventPage(
            events=tuple(
                _decode_event(value)
                for value in _mapping_sequence(response.get("events"))
            ),
            queued=int(response.get("queued", 0)),
        )

    def acknowledge(self, event_ids: tuple[int, ...]) -> None:
        if not event_ids:
            return
        unique_ids = tuple(sorted(set(event_ids)))
        self._bridge.request(
            "ack",
            {"event_ids": list(unique_ids)},
            idempotency_key="ack:" + ",".join(str(value) for value in unique_ids),
        )


class RconMessageAdapter:
    def __init__(self, bridge: BridgeClient) -> None:
        self._bridge = bridge

    def send(
        self,
        player_index: int,
        message: str,
        *,
        severity: str = "info",
        idempotency_key: str = "",
    ) -> None:
        self._bridge.request(
            "say",
            {
                "player_index": player_index,
                "message": message,
                "severity": severity,
            },
            idempotency_key=idempotency_key,
        )


class RconCatalogSource:
    def __init__(self, bridge: BridgeClient, page_size: int = 100) -> None:
        self._bridge = bridge
        self._page_size = max(1, min(100, page_size))

    def fetch(self, identity: CatalogIdentity) -> CatalogSnapshot:
        catalog = self._bridge.prototype_catalog(identity.force, self._page_size)
        return CatalogSnapshot(
            identity=identity,
            recipes_json=_canonical_json(catalog.get("recipes", ())),
            machines_json=_canonical_json(catalog.get("machines", ())),
            items_json=_canonical_json(catalog.get("items", ())),
            entities_json=_canonical_json(catalog.get("entities", ())),
            resources_json=_canonical_json(catalog.get("resources", ())),
        )


class RconMissionAdapter:
    def __init__(self, bridge: BridgeClient) -> None:
        self._bridge = bridge

    def active(
        self,
        cursor: str = "",
        limit: int = 100,
    ) -> tuple[Mission, ...]:
        response = self._bridge.request(
            "missions",
            {
                "cursor": cursor,
                "limit": max(1, min(100, limit)),
                "active_only": True,
            },
        )
        return tuple(
            mission
            for mission in (
                decode_mission(value)
                for value in _mapping_sequence(response.get("missions"))
            )
            if mission.status not in {MissionStatus.COMPLETE, MissionStatus.CANCELLED}
        )

    def load(self, mission_id: str) -> Mission | None:
        response = self._bridge.request(
            "missions",
            {"mission_id": mission_id, "limit": 1},
        )
        values = _mapping_sequence(response.get("missions"))
        return decode_mission(values[0]) if values else None

    def stage(self, mission: Mission) -> Mission:
        response = self._bridge.request(
            "stage_mission",
            {"mission": encode_mission(mission)},
            idempotency_key=(f"mission:{mission.id}:{mission.envelope_hash}"),
        )
        return decode_mission(_required_mapping(response, "mission"))

    def advance(self, mission_id: str) -> Mission:
        response = self._bridge.request(
            "mission_step",
            {"mission_id": mission_id},
        )
        return decode_mission(_required_mapping(response, "mission"))

    def cancel(self, mission_id: str, player_index: int) -> Mission:
        response = self._bridge.request(
            "cancel_mission",
            {"mission_id": mission_id, "player_index": player_index},
            idempotency_key=f"mission-cancel:{mission_id}",
        )
        return decode_mission(_required_mapping(response, "mission"))


class RconPlanAdapter:
    def __init__(self, bridge: BridgeClient) -> None:
        self._bridge = bridge

    def validate(
        self,
        plan: PlanRevision,
        execution: ExecutionState,
    ) -> tuple[str, ...]:
        response = self._bridge.request(
            "validate_plan",
            {
                "plan": encode_plan_revision(plan),
                "execution": encode_execution(execution, plan),
            },
        )
        return tuple(str(value) for value in response.get("errors", ()))

    def stage(
        self,
        plan: PlanRevision,
        execution: ExecutionState,
    ) -> tuple[str, ExecutionState]:
        response = self._bridge.request(
            "stage_plan",
            {
                "plan": encode_plan_revision(plan),
                "execution": encode_execution(execution, plan),
            },
            idempotency_key=f"plan:{plan.plan_id}:{plan.revision_hash}",
        )
        wire = dict(_required_mapping(response, "execution"))
        wire.setdefault("execution_id", execution.id)
        wire.setdefault("plan_id", plan.plan_id)
        wire.setdefault("revision_hash", plan.revision_hash)
        wire.setdefault("owner_player", plan.owner_player)
        wire.setdefault("force", plan.force)
        wire.setdefault("surface", plan.surface)
        return plan.plan_id, decode_execution(wire)

    def preview(self, plan_id: str, player_index: int) -> None:
        self._bridge.request(
            "preview_plan",
            {"plan_id": plan_id, "player_index": player_index},
            idempotency_key=f"preview:{plan_id}:{player_index}",
        )


class RconExecutionAdapter:
    def __init__(self, bridge: BridgeClient) -> None:
        self._bridge = bridge

    def active(
        self,
        cursor: str = "",
        limit: int = 100,
    ) -> tuple[ExecutionState, ...]:
        response = self._bridge.request(
            "work_queue",
            {"cursor": cursor, "limit": max(1, min(100, limit))},
        )
        return tuple(
            decode_execution(value) for value in _mapping_sequence(response.get("work"))
        )

    def load(self, execution_id: str) -> ExecutionState | None:
        response = self._bridge.request(
            "work_queue",
            {"execution_id": execution_id, "limit": 1},
        )
        values = _mapping_sequence(response.get("work"))
        return decode_execution(values[0]) if values else None

    def step_package(
        self,
        execution_id: str,
        package_id: str,
        maximum_actions: int = 1,
    ) -> tuple[ExecutionState, PackageProgress]:
        response = self._bridge.request(
            "work_package_step",
            {
                "execution_id": execution_id,
                "package_id": package_id,
                "compact": True,
                "max_actions": max(1, min(32, maximum_actions)),
            },
        )
        execution = decode_execution(_required_mapping(response, "execution"))
        # While an execution is still inspecting, reserving or verifying, the
        # bridge advances that phase and answers without a package. The
        # requested package is then unchanged, so report it as it stands.
        package_id_value = str(_mapping(response.get("package")).get("id", package_id))
        package = next(
            (value for value in execution.packages if value.id == package_id_value),
            None,
        )
        if package is None:
            raise ValueError("bridge returned a package outside its execution")
        return execution, package

    def cancel(self, execution_id: str, player_index: int) -> ExecutionState:
        response = self._bridge.request(
            "cancel_execution",
            {"execution_id": execution_id, "player_index": player_index},
            idempotency_key=f"execution-cancel:{execution_id}",
        )
        return decode_execution(_required_mapping(response, "execution"))


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _required_mapping(value: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    result = _mapping(value.get(key))
    if not result:
        raise ValueError(f"bridge response is missing {key}")
    return result


def _mapping_sequence(value: object) -> tuple[Mapping[str, Any], ...]:
    if not isinstance(value, list | tuple):
        return ()
    return tuple(item for item in value if isinstance(item, Mapping))


def _collect_metrics(prefix: str, value: object, target: list[Metric]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, int | float):
        target.append(Metric(prefix, float(value)))
        return
    if isinstance(value, Mapping):
        for name, child in sorted(value.items(), key=lambda item: str(item[0])):
            child_prefix = f"{prefix}.{name}" if prefix else str(name)
            _collect_metrics(child_prefix, child, target)


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _decode_event(value: Mapping[str, Any]) -> DurableEvent:
    reserved = {
        "id",
        "type",
        "tick",
        "player_index",
        "player_name",
        "force",
        "surface",
        "text",
        "mission_id",
        "plan_id",
        "execution_id",
        "task_id",
        "position",
    }
    attributes = tuple(
        (str(name), _event_attribute(item))
        for name, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        if name not in reserved
    )
    position = _mapping(value.get("position"))
    return DurableEvent(
        id=int(value.get("id", 0)),
        kind=str(value.get("type", "")),
        tick=int(value.get("tick", 0)),
        player_index=int(value.get("player_index", 0)),
        player_name=str(value.get("player_name", "")),
        force=str(value.get("force", "player")),
        surface=str(value.get("surface", "nauvis")),
        text=str(value.get("text", "")),
        mission_id=str(value.get("mission_id", "")),
        plan_id=str(value.get("plan_id", "")),
        execution_id=str(
            value.get("execution_id") or value.get("task_id") or ""
        ),
        position_x=float(position.get("x", 0)),
        position_y=float(position.get("y", 0)),
        attributes=attributes,
    )


def _event_attribute(value: object) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return _canonical_json(value)
