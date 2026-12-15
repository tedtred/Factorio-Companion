from __future__ import annotations

import hashlib
import itertools
import json
from collections import Counter
from dataclasses import dataclass
from typing import Any, Protocol

from factorio_companion.domain.enums import (
    FactoryArchitecture,
)
from factorio_companion.domain.factory import (
    ArchitectureQuote,
    CatalogLedger,
    CatalogProfile,
    ModuleTemplate,
    RailNetworkSpec,
)
from factorio_companion.domain.factory_model import (
    FactoryModel,
    FactoryScan,
    SourceCandidate,
)
from factorio_companion.domain.gameplay import (
    FluidEndpoint,
    InputEndpoint,
    Observation,
)
from factorio_companion.domain.mission import (
    MissionState,
)
from factorio_companion.domain.planning import (
    PlanRevision,
)
from factorio_companion.domain.technology import (
    CapabilitySnapshot,
    ResearchPlan,
    TechnologySpec,
)

from .contracts import decode_execution, encode_compiled_execution
from .domain.execution import ExecutionState
from .models import BridgeEvent, WorldSnapshot
from .rcon import RconClient, RconError
from .world_state import (
    BootstrapState,
    ResourcePatch,
    SurveySector,
    WorldProfile,
)


class RconExecutor(Protocol):
    def execute(self, command: str) -> str: ...


class BridgeError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class BridgeMetrics:
    requests: int
    request_body_bytes: int
    response_body_bytes: int
    errors: int
    operations: tuple[tuple[str, int], ...]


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
        # When set, mission planning registers discovered chests and tanks as
        # sources for items that have no hand-registered input.
        self.auto_discover_sources = False
        self._request_ids = itertools.count(1)
        self._requests = 0
        self._request_body_bytes = 0
        self._response_body_bytes = 0
        self._errors = 0
        self._operations: Counter[str] = Counter()

    def metrics(self) -> BridgeMetrics:
        return BridgeMetrics(
            requests=self._requests,
            request_body_bytes=self._request_body_bytes,
            response_body_bytes=self._response_body_bytes,
            errors=self._errors,
            operations=tuple(sorted(self._operations.items())),
        )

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
    ) -> FactorioBridge:
        return cls(
            RconClient(host, port, password),
            secret=secret,
            snapshot_radius=snapshot_radius,
            protocol_version=protocol_version,
        )

    def ping(self) -> dict[str, Any]:
        return self._request({"action": "ping"})

    def request(
        self,
        operation: str,
        payload: dict[str, Any] | None = None,
        *,
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        if not operation:
            raise ValueError("bridge operation is required")
        values = dict(payload or {})
        values["action"] = operation
        return self._request(
            values,
            idempotency_key=idempotency_key or None,
        )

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

    def prototype_catalog(
        self, force: str = "player", page_size: int = 100
    ) -> dict[str, Any]:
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
        fluids = self._collect_pages(
            "catalog",
            "fluids",
            {"catalog_type": "fluids", "force": force, "limit": page_size},
        )
        return {
            "recipes": recipes,
            "machines": machines,
            "items": items,
            "entities": entities,
            "resources": resources,
            "fluids": fluids,
        }

    def active_mods(self, page_size: int = 200) -> dict[str, str]:
        """Name and version of every mod active in the running game."""
        return {
            str(value.get("name", "")): str(value.get("version", ""))
            for value in self._collect_pages(
                "catalog",
                "mods",
                {"catalog_type": "mods", "limit": page_size},
            )
            if value.get("name")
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

    def register_sources(self, registration: dict[str, Any]) -> dict[str, Any]:
        canonical = json.dumps(
            registration,
            sort_keys=True,
            separators=(",", ":"),
        )
        key = "register-sources:" + hashlib.sha256(canonical.encode()).hexdigest()
        return self.request(
            "register_sources",
            registration,
            idempotency_key=key,
        )

    def site_context(
        self,
        surface: str,
        force: str,
        center: dict[str, float],
        radius: int = 96,
        resource_sample_limit: int = 512,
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
                    min(512, int(resource_sample_limit)),
                ),
            }
        ).get("site_context", {})

    def factory_model(
        self,
        surface: str,
        force: str,
        center: dict[str, float],
        radius: int = 96,
    ) -> FactoryModel:
        """Summarize what the force has already built around a point."""

        response = self._request(
            {
                "action": "factory_model",
                "surface": surface,
                "force": force,
                "center": center,
                "radius": radius,
            }
        )
        return FactoryModel.from_wire(dict(response.get("factory_model") or {}))

    def factory_scan(
        self,
        surface: str,
        force: str,
        center: dict[str, float],
        radius: float,
        *,
        mode: str = "all",
        names: tuple[str, ...] = (),
        types: tuple[str, ...] = (),
        max_entities: int = 4000,
    ) -> FactoryScan:
        """List existing entities in a square.

        ``mode`` is all, damaged, upgradeable, turrets (ammunition turrets
        with what they hold, plus the ammunition the depots stock), or
        vehicles (burner vehicles with their fuel, plus the depots' fuel).
        """

        entities: list[dict[str, Any]] = []
        chains: dict[str, Any] = {}
        replacements: dict[str, Any] = {}
        header: dict[str, Any] = {}
        cursor: int | None = None
        while True:
            request: dict[str, Any] = {
                "action": "factory_entities",
                "surface": surface,
                "force": force,
                "center": center,
                "radius": radius,
                "mode": mode,
                "names": list(names),
                "types": list(types),
                "limit": 400,
            }
            if cursor is not None:
                request["cursor"] = cursor
            response = self._request(request)
            header = header or response
            entities.extend(dict(item) for item in response.get("entities", []))
            chains.update(dict(response.get("upgrade_chains") or {}))
            replacements.update(dict(response.get("replacements") or {}))
            next_cursor = response.get("next_cursor")
            if next_cursor in {None, ""} or len(entities) >= max_entities:
                break
            cursor = int(next_cursor)
        return FactoryScan.from_wire(
            {**header, "upgrade_chains": chains, "replacements": replacements},
            entities[:max_entities],
        )

    def discover_sources(
        self,
        surface: str,
        force: str,
        center: dict[str, float],
        radius: int = 128,
        items: tuple[str, ...] = (),
    ) -> tuple[SourceCandidate, ...]:
        """Find unregistered chests and tanks that could feed new production."""

        response = self._request(
            {
                "action": "discover_sources",
                "surface": surface,
                "force": force,
                "center": center,
                "radius": radius,
                "items": list(items),
            }
        )
        return tuple(
            SourceCandidate.item_from_wire(dict(value))
            for value in response.get("inputs", [])
        ) + tuple(
            SourceCandidate.fluid_from_wire(dict(value))
            for value in response.get("fluid_inputs", [])
        )

    def adopt_sources(
        self,
        surface: str,
        force: str,
        player_index: int,
        candidates: tuple[SourceCandidate, ...],
    ) -> dict[str, Any]:
        """Register discovered sources as ordinary input contracts."""

        payload = {
            "surface": surface,
            "force": force,
            "player_index": player_index,
            "inputs": [
                value.to_wire() for value in candidates if value.kind == "item"
            ],
            "fluid_inputs": [
                value.to_wire() for value in candidates if value.kind == "fluid"
            ],
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        key = "adopt-sources:" + hashlib.sha256(canonical.encode()).hexdigest()
        return self.request("adopt_sources", payload, idempotency_key=key)

    def world_profile(
        self,
        surface: str = "nauvis",
        force: str = "player",
    ) -> WorldProfile:
        response = self._request(
            {
                "action": "world_profile",
                "surface": surface,
                "force": force,
            }
        )
        return WorldProfile.from_dict(dict(response.get("world_profile") or {}))

    def record_world_survey(
        self,
        surface: str,
        force: str,
        center: dict[str, float],
        radius: int,
        *,
        sector_id: str = "",
        observer_worker_id: str = "",
    ) -> tuple[SurveySector, tuple[ResourcePatch, ...]]:
        response = self._request(
            {
                "action": "world_survey",
                "surface": surface,
                "force": force,
                "center": center,
                "radius": max(16, min(384, int(radius))),
                "sector_id": sector_id,
                "observer_worker_id": observer_worker_id,
            }
        )
        sector = SurveySector.from_dict(dict(response.get("survey_sector") or {}))
        patches = tuple(
            ResourcePatch.from_dict(value)
            for value in response.get("resource_patches", [])
        )
        return sector, patches

    def survey_sectors(
        self,
        *,
        surface: str = "",
        force: str = "",
        page_size: int = 100,
        max_items: int | None = None,
    ) -> list[SurveySector]:
        payload: dict[str, Any] = {"limit": page_size}
        if surface:
            payload["surface"] = surface
        if force:
            payload["force"] = force
        return [
            SurveySector.from_dict(value)
            for value in self._collect_pages(
                "survey_sectors",
                "survey_sectors",
                payload,
                max_items=max_items,
            )
        ]

    def resource_patches(
        self,
        *,
        surface: str = "",
        force: str = "",
        resource: str = "",
        page_size: int = 100,
        max_items: int | None = None,
    ) -> list[ResourcePatch]:
        payload: dict[str, Any] = {"limit": page_size}
        if surface:
            payload["surface"] = surface
        if force:
            payload["force"] = force
        if resource:
            payload["resource"] = resource
        return [
            ResourcePatch.from_dict(value)
            for value in self._collect_pages(
                "resource_patches",
                "resource_patches",
                payload,
                max_items=max_items,
            )
        ]

    def begin_bootstrap(
        self,
        player_index: int,
        surface: str,
        force: str,
        *,
        origin: dict[str, float] | None = None,
        initial_inventory: dict[str, int] | None = None,
        synthetic_start: bool = False,
    ) -> BootstrapState:
        response = self._request(
            {
                "action": "begin_bootstrap",
                "player_index": player_index,
                "surface": surface,
                "force": force,
                "origin": origin,
                "initial_inventory": initial_inventory or {},
                "synthetic_start": synthetic_start,
            },
            idempotency_key=(f"bootstrap:{player_index}:{force}:{surface}"),
        )
        state = BootstrapState.from_dict(dict(response.get("bootstrap_state") or {}))
        if state is None:
            raise BridgeError("bridge returned no bootstrap state")
        return state

    def bootstrap_state(
        self,
        player_index: int,
        surface: str,
        force: str,
    ) -> BootstrapState | None:
        response = self._request(
            {
                "action": "bootstrap_state",
                "player_index": player_index,
                "surface": surface,
                "force": force,
            }
        )
        return BootstrapState.from_dict(response.get("bootstrap_state"))

    def bootstrap_start(
        self,
        player_index: int,
        surface: str,
        force: str,
        mission_id: str,
        envelope_hash: str,
        *,
        origin: dict[str, float] | None = None,
        clear_wrecks: bool | None = None,
    ) -> BootstrapState:
        payload: dict[str, Any] = {
            "action": "bootstrap_start",
            "player_index": player_index,
            "surface": surface,
            "force": force,
            "mission_id": mission_id,
            "envelope_hash": envelope_hash,
            "origin": origin,
        }
        if clear_wrecks is not None:
            payload["clear_wrecks"] = bool(clear_wrecks)
        option_key = (
            ""
            if clear_wrecks is None
            else (":clear-wrecks" if clear_wrecks else ":keep-wrecks")
        )
        response = self._request(
            payload,
            idempotency_key=(
                f"bootstrap-start:{mission_id}:{envelope_hash}{option_key}"
            ),
        )
        state = BootstrapState.from_dict(dict(response.get("bootstrap_state") or {}))
        if state is None:
            raise BridgeError("bridge returned no bootstrap state")
        return state

    def bootstrap_status(
        self,
        player_index: int,
        surface: str,
        force: str,
    ) -> BootstrapState | None:
        response = self._request(
            {
                "action": "bootstrap_status",
                "player_index": player_index,
                "surface": surface,
                "force": force,
            }
        )
        return BootstrapState.from_dict(response.get("bootstrap_state"))

    def bootstrap_step(
        self,
        player_index: int,
        surface: str,
        force: str,
        *,
        execution_id: str = "",
        package_id: str = "",
        finalize: bool = False,
        bootstrap_id: str = "",
        mission_id: str = "",
        envelope_hash: str = "",
        compact: bool = True,
        max_actions: int = 1,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "action": "bootstrap_step",
            "player_index": player_index,
            "surface": surface,
            "force": force,
        }
        if execution_id:
            payload["execution_id"] = execution_id
        if package_id:
            payload["package_id"] = package_id
        if finalize:
            payload["finalize"] = True
            payload["bootstrap_id"] = bootstrap_id
            payload["mission_id"] = mission_id
            payload["envelope_hash"] = envelope_hash
        if compact:
            payload["compact"] = True
        if max_actions > 1:
            payload["max_actions"] = min(32, int(max_actions))
        return self._request(payload)

    def bootstrap_cancel(
        self,
        player_index: int,
        surface: str,
        force: str,
        bootstrap_id: str,
    ) -> BootstrapState:
        response = self._request(
            {
                "action": "bootstrap_cancel",
                "player_index": player_index,
                "surface": surface,
                "force": force,
                "bootstrap_id": bootstrap_id,
            },
            idempotency_key=f"bootstrap-cancel:{bootstrap_id}",
        )
        state = BootstrapState.from_dict(dict(response.get("bootstrap_state") or {}))
        if state is None:
            raise BridgeError("bridge returned no bootstrap state")
        return state

    def template_catalog(self) -> dict[str, Any]:
        return self._request(
            {
                "action": "template_catalog",
                "limit": 100,
            }
        )

    def layout_quote(
        self,
        *,
        plan_id: str = "",
        layout_contract: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        response = self._request(
            {
                "action": "layout_quote",
                "plan_id": plan_id,
                "layout_contract": layout_contract,
            }
        )
        return dict(response.get("layout_quote") or {})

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

    def catalog_profile(
        self,
        *,
        mission_id: str = "",
        profile_hash: str = "",
        page_size: int = 100,
    ) -> CatalogProfile:
        payload: dict[str, Any] = {
            "action": "catalog_profile",
            "limit": page_size,
        }
        if mission_id:
            payload["mission_id"] = mission_id
        if profile_hash:
            payload["profile_hash"] = profile_hash
        cursor: str | int | None = None
        profile: dict[str, Any] | None = None
        entries: list[dict[str, Any]] = []
        while True:
            request = dict(payload)
            if cursor not in {None, ""}:
                request["cursor"] = cursor
            response = self._request(request)
            current = dict(response.get("catalog_profile") or {})
            if profile is None:
                profile = current
            entries.extend(dict(value) for value in current.get("entries", []))
            cursor = response.get("next_cursor")
            if cursor in {None, ""}:
                break
        if profile is None:
            raise BridgeError("bridge returned no catalog profile")
        profile["entries"] = entries
        return CatalogProfile.from_dict(profile)

    def catalog_status(
        self,
        mission_id: str,
        *,
        page_size: int = 100,
    ) -> CatalogLedger:
        cursor: str | int | None = None
        status: dict[str, Any] | None = None
        targets: list[dict[str, Any]] = []
        while True:
            payload: dict[str, Any] = {
                "action": "catalog_status",
                "mission_id": mission_id,
                "limit": page_size,
            }
            if cursor not in {None, ""}:
                payload["cursor"] = cursor
            response = self._request(payload)
            current = dict(response.get("catalog_status") or {})
            if status is None:
                status = current
            targets.extend(dict(value) for value in current.get("targets", []))
            cursor = response.get("next_cursor")
            if cursor in {None, ""}:
                break
        if status is None:
            raise BridgeError("bridge returned no catalog status")
        status["targets"] = targets
        ledger = CatalogLedger.from_dict(status)
        if ledger is None:
            raise BridgeError("bridge returned an empty catalog ledger")
        return ledger

    def architecture_quotes(
        self,
        mission_id: str,
        *,
        page_size: int = 100,
    ) -> list[ArchitectureQuote]:
        return [
            ArchitectureQuote.from_dict(value)
            for value in self._collect_pages(
                "architecture_quotes",
                "architecture_quotes",
                {"mission_id": mission_id, "limit": page_size},
            )
        ]

    def select_architecture(
        self,
        mission_id: str,
        architecture: FactoryArchitecture | str,
        *,
        player_index: int = 0,
    ) -> dict[str, Any]:
        selected = (
            architecture.value
            if isinstance(architecture, FactoryArchitecture)
            else FactoryArchitecture(str(architecture)).value
        )
        payload: dict[str, Any] = {
            "action": "select_architecture",
            "mission_id": mission_id,
            "architecture": selected,
        }
        if player_index:
            payload["player_index"] = player_index
        return self._request(
            payload,
            idempotency_key=(f"mission-architecture:{mission_id}:{selected}"),
        )

    def module_templates(
        self,
        *,
        page_size: int = 100,
    ) -> list[ModuleTemplate]:
        return [
            ModuleTemplate.from_dict(value)
            for value in self._collect_pages(
                "module_templates",
                "module_templates",
                {"limit": page_size},
            )
        ]

    def rail_networks(
        self,
        *,
        force: str = "",
        surface: str = "",
        mission_id: str = "",
        page_size: int = 100,
    ) -> list[RailNetworkSpec]:
        payload: dict[str, Any] = {"limit": page_size}
        if force:
            payload["force"] = force
        if surface:
            payload["surface"] = surface
        if mission_id:
            payload["mission_id"] = mission_id
        return [
            RailNetworkSpec.from_dict(value)
            for value in self._collect_pages(
                "rail_networks",
                "rail_networks",
                payload,
            )
        ]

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
        return CapabilitySnapshot.from_dict(dict(response.get("capabilities") or {}))

    def stage_plan(self, plan: PlanRevision) -> dict[str, Any]:
        plan_wire = plan.to_dict()
        execution = encode_compiled_execution(plan_wire)
        return self._request(
            {
                "action": "stage_plan",
                "plan": plan_wire,
                "execution": execution,
            },
            idempotency_key=f"plan:{plan.plan_id}:{plan.revision_hash}",
        )

    def validate_plan(self, plan: PlanRevision) -> dict[str, Any]:
        return self._request({"action": "validate_plan", "plan": plan.to_dict()})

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
        *,
        catalog_profile: CatalogProfile | None = None,
        module_templates: tuple[ModuleTemplate, ...] | list[ModuleTemplate] = (),
    ) -> dict[str, Any]:
        return self._request(
            {
                "action": "stage_mission",
                "mission": mission.to_dict(),
                "research_plans": {plan.id: plan.to_dict() for plan in research_plans},
                "catalog_profile": (
                    catalog_profile.to_dict() if catalog_profile is not None else None
                ),
                "module_templates": [
                    template.to_dict() for template in module_templates
                ],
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
                f"research:{mission_id}:{stage_id}:{plan.id}:{capability_fingerprint}"
            ),
        )

    def executions(
        self,
        status: str | None = None,
        *,
        include_terminal: bool = True,
    ) -> list[ExecutionState]:
        payload: dict[str, Any] = {"include_terminal": include_terminal}
        if status:
            payload["status"] = status
        return [
            decode_execution(value)
            for value in self._collect_pages(
                "work_queue",
                "work",
                {**payload, "limit": 100},
            )
        ]

    def work_package_step(
        self,
        execution_id: str,
        package_id: str,
        *,
        compact: bool = False,
        max_actions: int = 1,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "action": "work_package_step",
            "execution_id": execution_id,
            "package_id": package_id,
        }
        if compact:
            payload["compact"] = True
        if max_actions > 1:
            payload["max_actions"] = min(32, int(max_actions))
        return self._request(payload)

    def work_queue(self, page_size: int = 100) -> list[dict[str, Any]]:
        return self._collect_pages(
            "work_queue",
            "work",
            {"limit": max(1, min(100, int(page_size)))},
        )

    def diagnostics(self) -> dict[str, Any]:
        return self.request("diagnostics")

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

    def execute_observation_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        categories = {
            "inspect_factory": "overview",
            "inspect_production": "production",
            "inspect_power": "power",
            "inspect_machines": "machines",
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
        *,
        max_items: int | None = None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        bounded_max = max(1, int(max_items)) if max_items is not None else None
        cursor: str | int | None = payload.get("cursor")
        while True:
            request = dict(payload)
            request["action"] = action
            if cursor not in {None, ""}:
                request["cursor"] = cursor
            response = self._request(request)
            items.extend(dict(item) for item in response.get(result_key, []))
            if bounded_max is not None and len(items) >= bounded_max:
                return items[:bounded_max]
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
        operation = str(payload.get("action", "unknown"))
        self._requests += 1
        self._operations[operation] += 1
        self._request_body_bytes += len(command.encode("utf-8"))
        try:
            raw = self.rcon.execute(command)
        except (RconError, OSError) as exc:
            # A refused or dropped connection is an OSError, not an RconError.
            self._errors += 1
            raise BridgeError(str(exc)) from exc
        self._response_body_bytes += len(raw.encode("utf-8"))
        response = _extract_json_object(raw)
        if not response.get("ok", False):
            self._errors += 1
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
