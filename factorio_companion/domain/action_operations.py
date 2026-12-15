"""Translate immutable plan payloads into the typed plan operations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TypedDict

from .actions import (
    Action,
    ActionKind,
    BuildEntity,
    ConfigureTrain,
    DeconstructEntity,
    FuelTrain,
    GatherResource,
    HandCraft,
    LaunchRocket,
    LoadAmmo,
    MaterialAmount,
    MineEntity,
    MoveTo,
    Point,
    RegisterFluid,
    RegisterInput,
    RegisterSupply,
    RepairEntity,
    SetDirection,
    SetRecipe,
    SetStationName,
    StowMaterials,
    SurveySector,
    TransferInventory,
    UpgradeEntity,
)


class ActionIdentity(TypedDict):
    id: str
    idempotency_key: str
    depends_on: tuple[str, ...]


def operation_from_payload(
    *,
    action_id: str,
    action_type: str,
    idempotency_key: str,
    depends_on: tuple[str, ...],
    payload: Mapping[str, object],
) -> Action:
    kind = ActionKind(action_type)
    common: ActionIdentity = {
        "id": action_id,
        "idempotency_key": idempotency_key or action_id,
        "depends_on": depends_on,
    }
    position = _point(payload.get("position"))
    if kind == ActionKind.BUILD:
        return BuildEntity(
            **common,
            entity=str(payload.get("entity", "")),
            item=str(payload.get("item") or payload.get("entity") or ""),
            position=position,
            direction=_integer(payload.get("direction")),
            recipe=str(payload.get("recipe", "")),
            belt_to_ground_type=str(payload.get("belt_to_ground_type", "")),
            block_id=str(payload.get("block_id", "")),
            flow_id=str(payload.get("flow_id", "")),
            port_id=str(payload.get("port_id", "")),
            role=str(payload.get("role") or payload.get("template_role") or ""),
            material_kind=str(payload.get("material_kind", "")),
            material_name=str(
                payload.get("material_name") or payload.get("fluid") or ""
            ),
        )
    if kind == ActionKind.SET_RECIPE:
        return SetRecipe(
            **common,
            position=position,
            entity=str(payload.get("entity", "")),
            recipe=str(payload.get("recipe", "")),
        )
    if kind == ActionKind.SET_DIRECTION:
        return SetDirection(
            **common,
            position=position,
            entity=str(payload.get("entity", "")),
            direction=_integer(payload.get("direction")),
        )
    if kind == ActionKind.MOVE_TO:
        return MoveTo(**common, position=position)
    if kind == ActionKind.SURVEY_SECTOR:
        return SurveySector(
            **common,
            surface=str(payload.get("surface", "nauvis")),
            center=_point(payload.get("center") or payload.get("position")),
            radius=_integer(payload.get("radius")),
        )
    if kind == ActionKind.GATHER_RESOURCE:
        return GatherResource(
            **common,
            surface=str(payload.get("surface", "nauvis")),
            resource=str(
                payload.get("resource")
                or payload.get("gatherable_name")
                or payload.get("item")
                or ""
            ),
            position=position,
            amount=max(1, _integer(payload.get("amount"), 1)),
        )
    if kind == ActionKind.MINE_ENTITY:
        return MineEntity(
            **common,
            surface=str(payload.get("surface", "nauvis")),
            entity=str(
                payload.get("entity") or payload.get("resource") or "natural-target"
            ),
            position=position,
            amount=max(1, _integer(payload.get("amount"), 1)),
        )
    if kind == ActionKind.HAND_CRAFT:
        return HandCraft(
            **common,
            recipe=str(payload.get("recipe") or payload.get("item") or ""),
            count=max(1, _integer(payload.get("count"), 1)),
        )
    if kind == ActionKind.TRANSFER_INVENTORY:
        return TransferInventory(
            **common,
            source=str(payload.get("source") or payload.get("source_kind") or ""),
            destination=str(
                payload.get("destination") or payload.get("destination_kind") or ""
            ),
            items=_materials(payload.get("items")),
        )
    if kind == ActionKind.REGISTER_INPUT:
        return RegisterInput(
            **common,
            endpoint_id=str(payload.get("endpoint_id", "")),
            item=str(payload.get("item", "")),
            rate_per_minute=_number(payload.get("rate_per_minute")),
            entity_unit_number=_integer(
                payload.get("entity_unit_number") or payload.get("unit_number")
            ),
        )
    if kind == ActionKind.REGISTER_FLUID:
        return RegisterFluid(
            **common,
            endpoint_id=str(payload.get("endpoint_id", "")),
            fluid=str(payload.get("fluid", "")),
            rate_per_minute=_number(payload.get("rate_per_minute")),
            entity_unit_number=_integer(
                payload.get("entity_unit_number") or payload.get("unit_number")
            ),
            fluidbox_index=max(1, _integer(payload.get("fluidbox_index"), 1)),
        )
    if kind == ActionKind.REGISTER_SUPPLY:
        return RegisterSupply(
            **common,
            depot_id=str(
                payload.get("depot_id")
                or payload.get("bootstrap_id")
                or action_id
            ),
            entity_unit_number=_integer(
                payload.get("entity_unit_number") or payload.get("unit_number")
            ),
        )
    if kind == ActionKind.SET_STATION_NAME:
        return SetStationName(
            **common,
            position=position,
            station_name=str(payload.get("station_name") or payload.get("name") or ""),
        )
    if kind == ActionKind.FUEL_TRAIN:
        return FuelTrain(
            **common,
            train_id=str(payload.get("train_id", "")),
            fuel=_fuel(payload.get("fuel")),
        )
    if kind == ActionKind.CONFIGURE_TRAIN:
        return ConfigureTrain(
            **common,
            train_id=str(payload.get("train_id", "")),
            stations=tuple(
                str(value) for value in _sequence(payload.get("stations"))
            ),
            cargo_item=str(payload.get("cargo_item", "")),
        )
    if kind == ActionKind.DECONSTRUCT_ENTITY:
        return DeconstructEntity(
            **common,
            entity=str(payload.get("entity", "")),
            position=position,
            unit_number=_integer(payload.get("unit_number")),
        )
    if kind == ActionKind.UPGRADE_ENTITY:
        return UpgradeEntity(
            **common,
            entity=str(payload.get("entity", "")),
            position=position,
            unit_number=_integer(payload.get("unit_number")),
            target=str(payload.get("target", "")),
            item=str(payload.get("item", "")),
        )
    if kind == ActionKind.REPAIR_ENTITY:
        return RepairEntity(
            **common,
            entity=str(payload.get("entity", "")),
            position=position,
            unit_number=_integer(payload.get("unit_number")),
            item=str(payload.get("item", "")),
            count=_integer(payload.get("count")),
        )
    if kind == ActionKind.LOAD_AMMO:
        return LoadAmmo(
            **common,
            entity=str(payload.get("entity", "")),
            position=position,
            item=str(payload.get("item", "")),
            count=_integer(payload.get("count")),
            unit_number=_integer(payload.get("unit_number")),
        )
    if kind == ActionKind.STOW_MATERIALS:
        return StowMaterials(**common, position=position)
    return LaunchRocket(
        **common,
        silo_position=_point(payload.get("silo_position") or payload.get("position")),
        payload_item=str(payload.get("payload_item", "satellite")),
    )


def _materials(value: object) -> tuple[MaterialAmount, ...]:
    values: list[MaterialAmount] = []
    if isinstance(value, Mapping):
        for name, amount in value.items():
            count = _integer(amount)
            if count > 0:
                values.append(MaterialAmount(str(name), count))
    else:
        for item in _sequence(value):
            if not isinstance(item, Mapping):
                continue
            count = _integer(item.get("amount") or item.get("count"))
            if count > 0:
                values.append(MaterialAmount(str(item.get("name", "")), count))
    return tuple(values)


def _fuel(value: object) -> MaterialAmount:
    materials = _materials((value,))
    return materials[0] if materials else MaterialAmount("coal", 1)


def _point(value: object) -> Point:
    if isinstance(value, Mapping):
        return Point(_number(value.get("x")), _number(value.get("y")))
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        values = tuple(value)
        if len(values) >= 2:
            return Point(_number(values[0]), _number(values[1]))
    return Point(0, 0)


def _sequence(value: object) -> Sequence[object]:
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return value
    return ()


def _integer(value: object, default: int = 0) -> int:
    if value is None:
        return default
    if isinstance(value, bool | int | float | str):
        return int(value)
    raise TypeError("expected an integer-compatible action value")


def _number(value: object, default: float = 0.0) -> float:
    if value is None:
        return default
    if isinstance(value, bool | int | float | str):
        return float(value)
    raise TypeError("expected a numeric action value")
