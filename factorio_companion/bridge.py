from __future__ import annotations

import itertools
import json
from typing import Any, Protocol

from .copilot_models import (
    CapabilitySnapshot,
    FluidEndpoint,
    InputEndpoint,
    MissionState,
    Observation,
    PlanRevision,
    ResearchPlan,
    TechnologySpec,
)
from .models import BridgeEvent, BuildPlan, WorldSnapshot
from .rcon import RconClient, RconError
from .tasks import CompanionTask, TaskStep


class RconExecutor(Protocol):
    def execute(self, command: str) -> str:
        ...


class BridgeError(RuntimeError):
    pass


class FactorioBridge:
    def __init__(
        self,
        rcon: RconExecutor,
        secret: str = "",
        snapshot_radius: int = 128,
        protocol_version: int = 2,
    ):
        self.rcon = rcon
        self.secret = secret
        self.snapshot_radius = snapshot_radius
        self.protocol_version = protocol_version
        self._request_ids = itertools.count(1)

    def close(self) -> None:
        close = getattr(self.rcon, "close", None)
        if callable(close):
            close()

    @classmethod
    def from_connection(
        cls,
        host: str,
        port: int,
        password: str,
        secret: str = "",
        snapshot_radius: int = 128,
        protocol_version: int = 2,
    ) -> "FactorioBridge":
        return cls(
            RconClient(host, port, password),
            secret=secret,
            snapshot_radius=snapshot_radius,
            protocol_version=protocol_version,
        )

    def ping(self) -> dict[str, Any]:
        return self._request({"action": "ping"})

    def poll(self, limit: int = 50, after: int = 0) -> list[BridgeEvent]:
        response = self._request({"action": "poll", "limit": limit, "after": after})
        return [BridgeEvent.from_dict(event) for event in response.get("events", [])]

    def ack_events(self, event_ids: list[int]) -> dict[str, Any]:
        if not event_ids:
            return {"ok": True, "acked": 0}
        key = "ack:" + ",".join(str(value) for value in sorted(set(event_ids)))
        return self._request(
            {"action": "ack", "event_ids": sorted(set(event_ids))},
            idempotency_key=key,
        )

    def snapshot(self) -> WorldSnapshot:
        response = self._request({"action": "snapshot", "radius": self.snapshot_radius})
        return WorldSnapshot.from_dict(response.get("snapshot", {}))

    def observe(
        self,
        category: str,
        player_index: int | None = None,
        force: str = "",
        surface: str = "",
        **parameters: Any,
    ) -> Observation:
        payload: dict[str, Any] = {
            "action": "observe",
            "category": category,
            "radius": self.snapshot_radius,
            **parameters,
        }
        if player_index is not None:
            payload["player_index"] = player_index
        if force:
            payload["force"] = force
        if surface:
            payload["surface"] = surface
        response = self._request(payload)
        return Observation.from_dict(response.get("observation", {}))

    def prototype_catalog(self, force: str = "player", page_size: int = 100) -> dict[str, Any]:
        recipes = self._collect_pages(
            "catalog",
            "recipes",
            {"catalog_type": "recipes", "force": force, "limit": page_size},
        )
        machines = self._collect_pages(
            "catalog",
            "machines",
            {"catalog_type": "machines", "force": force, "limit": page_size},
        )
        items = self._collect_pages(
            "catalog",
            "items",
            {"catalog_type": "items", "force": force, "limit": page_size},
        )
        entities = self._collect_pages(
            "catalog",
            "entities",
            {"catalog_type": "entities", "force": force, "limit": page_size},
        )
        resources = self._collect_pages(
            "catalog",
            "resources",
            {"catalog_type": "resources", "force": force, "limit": page_size},
        )
        return {
            "recipes": recipes,
            "machines": machines,
            "items": items,
            "entities": entities,
            "resources": resources,
        }

    def inputs(
        self,
        force: str = "",
        surface: str = "",
        player_index: int | None = None,
    ) -> list[InputEndpoint]:
        payload: dict[str, Any] = {"limit": 100}
        if force:
            payload["force"] = force
        if surface:
            payload["surface"] = surface
        if player_index is not None:
            payload["player_index"] = player_index
        return [
            InputEndpoint.from_dict(item)
            for item in self._collect_pages("inputs", "inputs", payload)
        ]

    def fluid_inputs(
        self,
        force: str = "",
        surface: str = "",
        player_index: int | None = None,
    ) -> list[FluidEndpoint]:
        payload: dict[str, Any] = {"limit": 100}
        if force:
            payload["force"] = force
        if surface:
            payload["surface"] = surface
        if player_index is not None:
            payload["player_index"] = player_index
        return [
            FluidEndpoint.from_dict(item)
            for item in self._collect_pages(
                "fluid_inputs",
                "fluid_inputs",
                payload,
            )
        ]

    def site_context(
        self,
        surface: str,
        force: str,
        center: dict[str, float],
        radius: int = 96,
        resource_sample_limit: int = 256,
    ) -> dict[str, Any]:
        return self._request(
            {
                "action": "site_context",
                "surface": surface,
                "force": force,
                "center": center,
                "radius": radius,
                "resource_sample_limit": max(
                    16,
                    min(256, int(resource_sample_limit)),
                ),
            }
        ).get("site_context", {})

    def rail_services(
        self,
        *,
        force: str = "",
        surface: str = "",
        mission_id: str = "",
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"limit": 100}
        if force:
            payload["force"] = force
        if surface:
            payload["surface"] = surface
        if mission_id:
            payload["mission_id"] = mission_id
        return self._collect_pages(
            "rail_services",
            "rail_services",
            payload,
        )

    def technologies(
        self,
        force: str = "player",
        page_size: int = 100,
    ) -> list[TechnologySpec]:
        return [
            TechnologySpec.from_dict(item)
            for item in self._collect_pages(
                "technologies",
                "technologies",
                {"force": force, "limit": page_size},
            )
        ]

    def capabilities(self, force: str = "player") -> CapabilitySnapshot:
        response = self._request({"action": "capabilities", "force": force})
        return CapabilitySnapshot.from_dict(
            dict(response.get("capabilities") or {})
        )

    def propose(self, plan: BuildPlan) -> dict[str, Any]:
        return self._request(
            {"action": "propose", "plan": plan.to_dict()},
            idempotency_key=f"legacy-plan:{plan.id}",
        )

    def stage_plan(self, plan: PlanRevision) -> dict[str, Any]:
        task = plan.to_task()
        return self._request(
            {"action": "stage_plan", "plan": plan.to_dict(), "task": task.to_dict()},
            idempotency_key=f"plan:{plan.plan_id}:{plan.revision_hash}",
        )

    def validate_plan(self, plan: PlanRevision) -> dict[str, Any]:
        return self._request({"action": "validate_plan", "plan": plan.to_dict()})

    def apply(self, plan_id: str) -> dict[str, Any]:
        return self._request(
            {"action": "apply", "plan_id": plan_id},
            idempotency_key=f"legacy-apply:{plan_id}",
        )

    def plans(self) -> list[dict[str, Any]]:
        return self._collect_pages("plans", "plans", {"limit": 100})

    def missions(
        self,
        *,
        player_index: int | None = None,
        force: str = "",
        status: str = "",
    ) -> list[MissionState]:
        payload: dict[str, Any] = {"limit": 100}
        if player_index is not None:
            payload["player_index"] = player_index
        if force:
            payload["force"] = force
        if status:
            payload["status"] = status
        return [
            MissionState.from_dict(item)
            for item in self._collect_pages("missions", "missions", payload)
        ]

    def stage_mission(
        self,
        mission: MissionState,
        research_plans: tuple[ResearchPlan, ...] | list[ResearchPlan] = (),
    ) -> dict[str, Any]:
        return self._request(
            {
                "action": "stage_mission",
                "mission": mission.to_dict(),
                "research_plans": {
                    plan.id: plan.to_dict() for plan in research_plans
                },
            },
            idempotency_key=(
                f"mission:{mission.spec.id}:{mission.revision}:"
                f"{mission.envelope.envelope_hash}"
            ),
        )

    def approve_mission(
        self,
        mission_id: str,
        envelope_hash: str,
    ) -> dict[str, Any]:
        return self._request(
            {
                "action": "approve_mission",
                "mission_id": mission_id,
                "envelope_hash": envelope_hash,
            },
        )

    def cancel_mission(
        self,
        mission_id: str,
        player_index: int,
    ) -> dict[str, Any]:
        return self._request(
            {
                "action": "cancel_mission",
                "mission_id": mission_id,
                "player_index": player_index,
            },
            idempotency_key=f"mission-cancel:{mission_id}",
        )

    def mission_step(self, mission_id: str) -> dict[str, Any]:
        return self._request(
            {
                "action": "mission_step",
                "mission_id": mission_id,
            }
        )

    def queue_research(
        self,
        mission_id: str,
        stage_id: str,
        plan: ResearchPlan,
        capability_fingerprint: str,
    ) -> dict[str, Any]:
        return self._request(
            {
                "action": "queue_research",
                "mission_id": mission_id,
                "stage_id": stage_id,
                "research_plan": plan.to_dict(),
                "capability_fingerprint": capability_fingerprint,
            },
            idempotency_key=(
                f"research:{mission_id}:{stage_id}:{plan.id}:"
                f"{capability_fingerprint}"
            ),
        )

    def upsert_task(self, task: CompanionTask) -> dict[str, Any]:
        return self._request(
            {"action": "upsert_task", "task": task.to_dict()},
            idempotency_key=f"task:{task.id}:{task.current_step}:{task.status.value}",
        )

    def tasks(self, status: str | None = None) -> list[CompanionTask]:
        payload: dict[str, Any] = {"action": "tasks"}
        if status:
            payload["status"] = status
        return [
            CompanionTask.from_dict(task)
            for task in self._collect_pages("tasks", "tasks", {**payload, "limit": 100})
        ]

    def worker_step(self, task_id: str, step: TaskStep) -> dict[str, Any]:
        action_key = str(step.action.get("idempotency_key") or f"{task_id}:{step.id}")
        return self._request(
            {"action": "worker_step", "task_id": task_id, "step": step.to_dict()},
            idempotency_key=action_key,
        )

    def work_package_step(self, task_id: str, package_id: str) -> dict[str, Any]:
        return self._request(
            {
                "action": "work_package_step",
                "task_id": task_id,
                "package_id": package_id,
            },
        )

    def say(
        self,
        message: str,
        player_index: int | None = None,
        idempotency_key: str = "",
        severity: str = "info",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"action": "say", "message": message}
        if player_index is not None:
            payload["player_index"] = player_index
        payload["severity"] = severity
        return self._request(payload, idempotency_key=idempotency_key or None)

    def publish_alert(
        self,
        fingerprint: str,
        message: str,
        player_index: int,
        severity: str,
        data: dict[str, Any] | None = None,
        tick: int = 0,
    ) -> dict[str, Any]:
        return self._request(
            {
                "action": "publish_alert",
                "fingerprint": fingerprint,
                "message": message,
                "player_index": player_index,
                "severity": severity,
                "data": data or {},
                "source_tick": tick,
            },
            idempotency_key=f"alert:{fingerprint}:{tick}",
        )

    def execute_observation_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        categories = {
            "inspect_factory": "overview",
            "inspect_production": "production",
            "inspect_power": "power",
            "inspect_logistics": "logistics",
            "inspect_workers": "workers",
            "inspect_threats": "threats",
        }
        category = categories.get(name)
        if category is None:
            raise BridgeError(f"unsupported observation tool: {name}")
        return self.observe(category, **arguments).to_dict()

    def _collect_pages(
        self,
        action: str,
        result_key: str,
        payload: dict[str, Any],
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        cursor: str | int | None = payload.get("cursor")
        while True:
            request = dict(payload)
            request["action"] = action
            if cursor not in {None, ""}:
                request["cursor"] = cursor
            response = self._request(request)
            items.extend(dict(item) for item in response.get(result_key, []))
            cursor = response.get("next_cursor")
            if cursor in {None, ""}:
                return items

    def _request(
        self,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        payload = dict(payload)
        payload.setdefault("version", self.protocol_version)
        payload.setdefault("request_id", f"py-{next(self._request_ids)}")
        if idempotency_key:
            payload["idempotency_key"] = idempotency_key
        if self.secret:
            payload["secret"] = self.secret
        command = "/fcbridge " + json.dumps(payload, separators=(",", ":"))
        try:
            raw = self.rcon.execute(command)
        except RconError as exc:
            raise BridgeError(str(exc)) from exc
        response = _extract_json_object(raw)
        if not response.get("ok", False):
            raise BridgeError(str(response.get("error", "unknown bridge error")))
        return response


def _extract_json_object(raw: str) -> dict[str, Any]:
    raw = raw.strip()
    decoder = json.JSONDecoder()
    objects: list[dict[str, Any]] = []
    offset = 0
    while offset < len(raw):
        start = raw.find("{", offset)
        if start == -1:
            break
        try:
            data, consumed = decoder.raw_decode(raw[start:])
        except json.JSONDecodeError:
            offset = start + 1
            continue
        if isinstance(data, dict):
            objects.append(data)
        offset = start + max(consumed, 1)
    if objects:
        return objects[-1]
    raise BridgeError(f"bridge did not return JSON: {raw[:200]}")
