from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from factorio_companion.domain.actions import MaterialAmount
from factorio_companion.domain.mission import (
    Mission,
    MissionGrant,
    MissionStage,
    MissionStatus,
    MissionZone,
    StageStatus,
)


def encode_mission(mission: Mission) -> dict[str, Any]:
    material_budget = {value.name: value.amount for value in mission.material_budget}
    consumed_materials = {
        value.name: value.amount for value in mission.consumed_materials
    }
    return {
        "id": mission.id,
        "spec": {
            "id": mission.id,
            "objective": mission.objective,
            "title": mission.objective,
            "owner_player": mission.owner_player,
            "force": mission.force,
            "preferred_surfaces": list(mission.approved_surfaces),
            "mission_kind": mission.kind,
            "architecture": mission.architecture,
            "completion_target": mission.completion_target,
            "completion_amount": mission.completion_amount,
        },
        "envelope": {
            "mission_id": mission.id,
            "envelope_hash": mission.envelope_hash,
            "owner_player": mission.owner_player,
            "force": mission.force,
            "approved_surfaces": list(mission.approved_surfaces),
            "expansion_zones": [
                {
                    "id": zone.id,
                    "surface": zone.surface,
                    "area": {
                        "left_top_x": zone.left_top_x,
                        "left_top_y": zone.left_top_y,
                        "right_bottom_x": zone.right_bottom_x,
                        "right_bottom_y": zone.right_bottom_y,
                    },
                }
                for zone in mission.zones
            ],
            "allowed_actions": list(mission.allowed_actions),
            "max_risk": "medium",
            "material_budget": material_budget,
            "power_budget_kw": mission.power_budget_kw,
            "area_budget_tiles": mission.area_budget_tiles,
            "tolerance": 0.15,
            "envelope_schema": mission.envelope_schema,
        },
        "grant": (
            {
                "mission_id": mission.id,
                "envelope_hash": mission.grant.envelope_hash,
                "owner_player": mission.grant.approved_by,
                "approved_by_index": mission.grant.approved_by,
                "tick": mission.grant.approved_tick,
                "status": "active",
            }
            if mission.grant is not None
            else None
        ),
        "stages": [
            {
                "id": stage.id,
                "mission_id": mission.id,
                "sequence": index,
                "kind": stage.kind,
                "objective": stage.kind,
                "status": _encode_stage_status(stage.status),
                "plan_ids": list(stage.plan_ids),
                "blockers": [stage.blocker] if stage.blocker else [],
            }
            for index, stage in enumerate(mission.stages, start=1)
        ],
        "status": mission.status.value,
        "current_stage_id": mission.current_stage_id,
        "consumed_materials": consumed_materials,
        "consumed_power_kw": mission.consumed_power_kw,
        "consumed_area_tiles": mission.consumed_area_tiles,
        "active_plan_ids": list(mission.active_plan_ids),
        "blocker": mission.blocker,
        "queued_research": list(mission.queued_research),
        "revision": 1,
    }


def decode_mission(value: Mapping[str, Any]) -> Mission:
    spec = _mapping(value.get("spec"))
    envelope = _mapping(value.get("envelope"))
    mission_id = str(spec.get("id") or value.get("id") or "")
    owner = int(spec.get("owner_player") or envelope.get("owner_player") or 0)
    force = str(spec.get("force") or envelope.get("force") or "player")
    stages = tuple(
        MissionStage(
            id=str(stage.get("id", "")),
            kind=str(stage.get("kind", "construction")),
            status=_decode_stage_status(stage.get("status")),
            plan_ids=tuple(str(item) for item in stage.get("plan_ids", ())),
            blocker="; ".join(str(item) for item in stage.get("blockers", ())),
        )
        for stage in _mapping_sequence(value.get("stages"))
    )
    grant_data = _mapping(value.get("grant"))
    grant = None
    if grant_data:
        grant = MissionGrant(
            envelope_hash=str(grant_data.get("envelope_hash", "")),
            approved_by=int(
                grant_data.get("approved_by_index")
                or grant_data.get("owner_player")
                or owner
            ),
            approved_tick=int(grant_data.get("tick", 0)),
        )
    consumed_power = float(value.get("consumed_power_kw", 0))
    consumed_area = int(value.get("consumed_area_tiles", 0))
    return Mission(
        id=mission_id,
        objective=str(spec.get("objective") or spec.get("title") or mission_id),
        owner_player=owner,
        force=force,
        envelope_hash=str(envelope.get("envelope_hash", "")),
        material_budget=_materials(envelope.get("material_budget")),
        stages=stages,
        status=MissionStatus(str(value.get("status", "awaiting_approval"))),
        grant=grant,
        current_stage_id=str(value.get("current_stage_id", "")),
        consumed_materials=_materials(value.get("consumed_materials")),
        active_plan_ids=tuple(str(item) for item in value.get("active_plan_ids", ())),
        blocker=str(value.get("blocker", "")),
        approved_surfaces=tuple(
            str(item)
            for item in envelope.get(
                "approved_surfaces",
                spec.get("preferred_surfaces", ("nauvis",)),
            )
        ),
        allowed_actions=tuple(
            str(item)
            for item in envelope.get(
                "allowed_actions",
                ("construction", "configuration", "research"),
            )
        ),
        power_budget_kw=max(
            float(envelope.get("power_budget_kw", 0)), consumed_power
        ),
        area_budget_tiles=max(
            int(envelope.get("area_budget_tiles", 0)), consumed_area
        ),
        consumed_power_kw=consumed_power,
        consumed_area_tiles=consumed_area,
        queued_research=tuple(str(item) for item in value.get("queued_research", ())),
        zones=tuple(
            _zone(item)
            for item in _mapping_sequence(envelope.get("expansion_zones"))
        ),
        envelope_schema=int(envelope.get("envelope_schema", 1)),
        kind=str(spec.get("mission_kind", "factory_campaign")),
        architecture=str(spec.get("architecture", "auto")),
        completion_target=str(spec.get("completion_target", "")),
        completion_amount=float(spec.get("completion_amount", 0)),
    )


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _mapping_sequence(value: object) -> tuple[Mapping[str, Any], ...]:
    if not isinstance(value, list | tuple):
        return ()
    return tuple(item for item in value if isinstance(item, Mapping))


def _materials(value: object) -> tuple[MaterialAmount, ...]:
    mapping = _mapping(value)
    return tuple(
        MaterialAmount(str(name), int(amount))
        for name, amount in sorted(mapping.items())
        if int(amount) > 0
    )


def _zone(value: Mapping[str, Any]) -> MissionZone:
    area = _mapping(value.get("area"))
    return MissionZone(
        id=str(value.get("id", "")),
        surface=str(value.get("surface", "nauvis")),
        left_top_x=float(area.get("left_top_x", 0)),
        left_top_y=float(area.get("left_top_y", 0)),
        right_bottom_x=float(area.get("right_bottom_x", 0)),
        right_bottom_y=float(area.get("right_bottom_y", 0)),
    )


def _encode_stage_status(status: StageStatus) -> str:
    return {
        StageStatus.PENDING: "pending",
        StageStatus.ACTIVE: "planning",
        StageStatus.COMPLETE: "complete",
        StageStatus.BLOCKED: "blocked",
        StageStatus.CANCELLED: "cancelled",
    }[status]


def _decode_stage_status(value: object) -> StageStatus:
    return {
        "pending": StageStatus.PENDING,
        "planning": StageStatus.ACTIVE,
        "awaiting_approval": StageStatus.ACTIVE,
        "researching": StageStatus.ACTIVE,
        "executing": StageStatus.ACTIVE,
        "verifying": StageStatus.ACTIVE,
        "complete": StageStatus.COMPLETE,
        "blocked": StageStatus.BLOCKED,
        "cancelled": StageStatus.CANCELLED,
    }.get(str(value), StageStatus.PENDING)
