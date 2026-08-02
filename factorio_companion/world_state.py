from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from factorio_companion.contracts.models.planning import (
    BootstrapActionProgress,
    BootstrapInventoryLedger,
)
from .models import Position


@dataclass(frozen=True)
class WorldProfile:
    surface: str
    force: str
    seed: int
    game_version: str
    base_version: str
    enemy_bases_enabled: bool
    peaceful_mode: bool
    width: int = 0
    height: int = 0
    starting_area: str = ""
    autoplace_controls: dict[str, dict[str, Any]] = field(
        default_factory=dict
    )
    active_mods: dict[str, str] = field(default_factory=dict)
    tick: int = 0
    profile_fingerprint: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorldProfile":
        profile = cls(
            surface=str(data.get("surface", "nauvis")),
            force=str(data.get("force", "player")),
            seed=int(data.get("seed", 0)),
            game_version=str(data.get("game_version", "")),
            base_version=str(data.get("base_version", "")),
            enemy_bases_enabled=bool(
                data.get("enemy_bases_enabled", True)
            ),
            peaceful_mode=bool(data.get("peaceful_mode", False)),
            width=int(data.get("width", 0)),
            height=int(data.get("height", 0)),
            starting_area=str(data.get("starting_area", "")),
            autoplace_controls={
                str(name): dict(value)
                for name, value in (
                    data.get("autoplace_controls") or {}
                ).items()
            },
            active_mods={
                str(name): str(version)
                for name, version in (
                    data.get("active_mods") or {}
                ).items()
            },
            tick=int(data.get("tick", 0)),
            profile_fingerprint=str(
                data.get("profile_fingerprint", "")
            ),
        )
        return profile if profile.profile_fingerprint else cls(
            **{
                **profile.__dict__,
                "profile_fingerprint": profile.computed_fingerprint,
            }
        )

    @property
    def computed_fingerprint(self) -> str:
        encoded = json.dumps(
            self._canonical_dict(),
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _canonical_dict(self) -> dict[str, Any]:
        return {
            "surface": self.surface,
            "force": self.force,
            "seed": self.seed,
            "game_version": self.game_version,
            "base_version": self.base_version,
            "enemy_bases_enabled": self.enemy_bases_enabled,
            "peaceful_mode": self.peaceful_mode,
            "width": self.width,
            "height": self.height,
            "starting_area": self.starting_area,
            "autoplace_controls": {
                name: dict(value)
                for name, value in sorted(self.autoplace_controls.items())
            },
            "active_mods": dict(sorted(self.active_mods.items())),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            **self._canonical_dict(),
            "tick": self.tick,
            "profile_fingerprint": self.profile_fingerprint,
        }


@dataclass(frozen=True)
class ResourcePatch:
    id: str
    resource: str
    surface: str
    force: str
    center: Position
    bounding_box: dict[str, float]
    observed_amount: float
    observed_entities: int
    first_seen_tick: int
    last_seen_tick: int
    sector_ids: tuple[str, ...] = ()
    status: str = "active"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ResourcePatch":
        return cls(
            id=str(data.get("id", "")),
            resource=str(data.get("resource") or data.get("name") or ""),
            surface=str(data.get("surface", "nauvis")),
            force=str(data.get("force", "player")),
            center=Position.from_dict(data.get("center")),
            bounding_box={
                str(name): float(value)
                for name, value in (
                    data.get("bounding_box") or {}
                ).items()
            },
            observed_amount=float(
                data.get("observed_amount", data.get("amount", 0))
            ),
            observed_entities=int(
                data.get(
                    "observed_entities",
                    data.get("entity_count", 0),
                )
            ),
            first_seen_tick=int(data.get("first_seen_tick", 0)),
            last_seen_tick=int(data.get("last_seen_tick", 0)),
            sector_ids=tuple(
                str(value) for value in data.get("sector_ids", [])
            ),
            status=str(data.get("status", "active")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "resource": self.resource,
            "surface": self.surface,
            "force": self.force,
            "center": self.center.to_dict(),
            "bounding_box": dict(self.bounding_box),
            "observed_amount": float(self.observed_amount),
            "observed_entities": self.observed_entities,
            "first_seen_tick": self.first_seen_tick,
            "last_seen_tick": self.last_seen_tick,
            "sector_ids": list(self.sector_ids),
            "status": self.status,
        }


@dataclass(frozen=True)
class SurveySector:
    id: str
    surface: str
    force: str
    center: Position
    radius: float
    bounds: dict[str, float]
    patch_ids: tuple[str, ...]
    surveyed_tick: int
    observer_worker_id: str = ""
    blockers_total: int = 0
    water_found: bool = False
    coverage_complete: bool = True
    status: str = "complete"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SurveySector":
        return cls(
            id=str(data.get("id", "")),
            surface=str(data.get("surface", "nauvis")),
            force=str(data.get("force", "player")),
            center=Position.from_dict(data.get("center")),
            radius=float(data.get("radius", 0)),
            bounds={
                str(name): float(value)
                for name, value in (data.get("bounds") or {}).items()
            },
            patch_ids=tuple(
                str(value) for value in data.get("patch_ids", [])
            ),
            surveyed_tick=int(data.get("surveyed_tick", 0)),
            observer_worker_id=str(data.get("observer_worker_id", "")),
            blockers_total=int(data.get("blockers_total", 0)),
            water_found=bool(data.get("water_found", False)),
            coverage_complete=bool(
                data.get("coverage_complete", True)
            ),
            status=str(data.get("status", "complete")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "surface": self.surface,
            "force": self.force,
            "center": self.center.to_dict(),
            "radius": float(self.radius),
            "bounds": dict(self.bounds),
            "patch_ids": list(self.patch_ids),
            "surveyed_tick": self.surveyed_tick,
            "observer_worker_id": self.observer_worker_id,
            "blockers_total": self.blockers_total,
            "water_found": self.water_found,
            "coverage_complete": self.coverage_complete,
            "status": self.status,
        }


@dataclass(frozen=True)
class BootstrapState:
    id: str
    owner_player: int
    force: str
    surface: str
    origin: Position
    world_profile_fingerprint: str
    status: str = "surveying"
    stage: str = "survey"
    initial_inventory: dict[str, int] = field(default_factory=dict)
    selected_patch_ids: tuple[str, ...] = ()
    selected_site: dict[str, Any] = field(default_factory=dict)
    depot_unit_number: int = 0
    worker_ids: tuple[str, ...] = ()
    blocker: str = ""
    started_tick: int = 0
    updated_tick: int = 0
    synthetic_start: bool = False
    clear_wrecks: bool = False
    mode: str = "joined"
    mission_id: str = ""
    mission_envelope_hash: str = ""
    active_plan_id: str = ""
    inventory_manifest_hash: str = ""
    inventory_ledger: BootstrapInventoryLedger = field(
        default_factory=BootstrapInventoryLedger
    )
    survey_queue: tuple[dict[str, Any], ...] = ()
    phase_checkpoints: dict[str, int] = field(default_factory=dict)
    action_progress: tuple[BootstrapActionProgress, ...] = ()
    measured_rates: dict[str, float] = field(default_factory=dict)
    checkpoint: dict[str, Any] = field(default_factory=dict)
    worker_state: dict[str, Any] = field(default_factory=dict)
    depot: dict[str, Any] = field(default_factory=dict)
    verification_state: dict[str, Any] = field(default_factory=dict)
    craft_trigger_progress: dict[str, int] = field(default_factory=dict)

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any] | None,
    ) -> "BootstrapState | None":
        if not data:
            return None
        return cls(
            id=str(data.get("id", "")),
            owner_player=int(data.get("owner_player", 0)),
            force=str(data.get("force", "player")),
            surface=str(data.get("surface", "nauvis")),
            origin=Position.from_dict(data.get("origin")),
            world_profile_fingerprint=str(
                data.get("world_profile_fingerprint", "")
            ),
            status=str(data.get("status", "surveying")),
            stage=str(data.get("stage", "survey")),
            initial_inventory={
                str(name): int(count)
                for name, count in (
                    data.get("initial_inventory") or {}
                ).items()
            },
            selected_patch_ids=tuple(
                str(value)
                for value in data.get("selected_patch_ids", [])
            ),
            selected_site=dict(data.get("selected_site") or {}),
            depot_unit_number=int(data.get("depot_unit_number", 0)),
            worker_ids=tuple(
                str(value) for value in data.get("worker_ids", [])
            ),
            blocker=str(data.get("blocker", "")),
            started_tick=int(data.get("started_tick", 0)),
            updated_tick=int(data.get("updated_tick", 0)),
            synthetic_start=bool(data.get("synthetic_start", False)),
            clear_wrecks=bool(data.get("clear_wrecks", False)),
            mode=str(data.get("mode", "joined")),
            mission_id=str(data.get("mission_id", "")),
            mission_envelope_hash=str(
                data.get("mission_envelope_hash", "")
            ),
            active_plan_id=str(data.get("active_plan_id", "")),
            inventory_manifest_hash=str(
                data.get("inventory_manifest_hash", "")
            ),
            inventory_ledger=BootstrapInventoryLedger.from_dict(
                data.get("inventory_ledger")
            ),
            survey_queue=tuple(
                dict(value) for value in data.get("survey_queue", [])
            ),
            phase_checkpoints={
                str(name): int(tick)
                for name, tick in (
                    data.get("phase_checkpoints") or {}
                ).items()
            },
            action_progress=tuple(
                BootstrapActionProgress.from_dict(value)
                for value in data.get("action_progress", [])
            ),
            measured_rates={
                str(name): float(rate)
                for name, rate in (
                    data.get("measured_rates") or {}
                ).items()
            },
            checkpoint=dict(data.get("checkpoint") or {}),
            worker_state=dict(data.get("worker_state") or {}),
            depot=dict(data.get("depot") or {}),
            verification_state=dict(
                data.get("verification_state") or {}
            ),
            craft_trigger_progress={
                str(name): int(count)
                for name, count in (
                    data.get("craft_trigger_progress") or {}
                ).items()
            },
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "owner_player": self.owner_player,
            "force": self.force,
            "surface": self.surface,
            "origin": self.origin.to_dict(),
            "world_profile_fingerprint": self.world_profile_fingerprint,
            "status": self.status,
            "stage": self.stage,
            "initial_inventory": dict(self.initial_inventory),
            "selected_patch_ids": list(self.selected_patch_ids),
            "selected_site": dict(self.selected_site),
            "depot_unit_number": self.depot_unit_number,
            "worker_ids": list(self.worker_ids),
            "blocker": self.blocker,
            "started_tick": self.started_tick,
            "updated_tick": self.updated_tick,
            "synthetic_start": self.synthetic_start,
            "clear_wrecks": self.clear_wrecks,
            "mode": self.mode,
            "mission_id": self.mission_id,
            "mission_envelope_hash": self.mission_envelope_hash,
            "active_plan_id": self.active_plan_id,
            "inventory_manifest_hash": self.inventory_manifest_hash,
            "inventory_ledger": self.inventory_ledger.to_dict(),
            "survey_queue": [
                dict(value) for value in self.survey_queue
            ],
            "phase_checkpoints": dict(self.phase_checkpoints),
            "action_progress": [
                value.to_dict() for value in self.action_progress
            ],
            "measured_rates": {
                name: float(rate)
                for name, rate in self.measured_rates.items()
            },
            "checkpoint": dict(self.checkpoint),
            "worker_state": dict(self.worker_state),
            "depot": dict(self.depot),
            "verification_state": dict(self.verification_state),
            "craft_trigger_progress": dict(
                self.craft_trigger_progress
            ),
        }
