from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from factorio_companion.domain.actions import (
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

PROTOCOL_VERSION = 2


class ActionCodecError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ActionContract:
    kind: ActionKind
    required_payload_fields: tuple[str, ...]


ACTION_CODECS: Mapping[str, ActionContract] = {
    ActionKind.BUILD: ActionContract(
        ActionKind.BUILD,
        ("entity", "item", "position", "direction"),
    ),
    ActionKind.SET_RECIPE: ActionContract(
        ActionKind.SET_RECIPE,
        ("entity", "position", "recipe"),
    ),
    ActionKind.SET_DIRECTION: ActionContract(
        ActionKind.SET_DIRECTION,
        ("entity", "position", "direction"),
    ),
    ActionKind.MOVE_TO: ActionContract(ActionKind.MOVE_TO, ("position",)),
    ActionKind.SURVEY_SECTOR: ActionContract(
        ActionKind.SURVEY_SECTOR,
        ("surface", "center", "radius"),
    ),
    ActionKind.GATHER_RESOURCE: ActionContract(
        ActionKind.GATHER_RESOURCE,
        ("surface", "resource", "position", "amount"),
    ),
    ActionKind.MINE_ENTITY: ActionContract(
        ActionKind.MINE_ENTITY,
        ("surface", "entity", "position", "amount"),
    ),
    ActionKind.HAND_CRAFT: ActionContract(
        ActionKind.HAND_CRAFT,
        ("recipe", "count"),
    ),
    ActionKind.TRANSFER_INVENTORY: ActionContract(
        ActionKind.TRANSFER_INVENTORY,
        ("source", "destination", "items"),
    ),
    ActionKind.REGISTER_INPUT: ActionContract(
        ActionKind.REGISTER_INPUT,
        ("endpoint_id", "item", "rate_per_minute", "entity_unit_number"),
    ),
    ActionKind.REGISTER_FLUID: ActionContract(
        ActionKind.REGISTER_FLUID,
        (
            "endpoint_id",
            "fluid",
            "rate_per_minute",
            "entity_unit_number",
            "fluidbox_index",
        ),
    ),
    ActionKind.REGISTER_SUPPLY: ActionContract(
        ActionKind.REGISTER_SUPPLY,
        ("depot_id", "entity_unit_number"),
    ),
    ActionKind.SET_STATION_NAME: ActionContract(
        ActionKind.SET_STATION_NAME,
        ("position", "station_name"),
    ),
    ActionKind.FUEL_TRAIN: ActionContract(
        ActionKind.FUEL_TRAIN,
        ("train_id", "fuel"),
    ),
    ActionKind.CONFIGURE_TRAIN: ActionContract(
        ActionKind.CONFIGURE_TRAIN,
        ("train_id", "stations"),
    ),
    ActionKind.LAUNCH_ROCKET: ActionContract(
        ActionKind.LAUNCH_ROCKET,
        ("silo_position",),
    ),
    ActionKind.DECONSTRUCT_ENTITY: ActionContract(
        ActionKind.DECONSTRUCT_ENTITY,
        ("entity", "position", "unit_number"),
    ),
    ActionKind.UPGRADE_ENTITY: ActionContract(
        ActionKind.UPGRADE_ENTITY,
        ("entity", "position", "unit_number", "target", "item"),
    ),
    ActionKind.REPAIR_ENTITY: ActionContract(
        ActionKind.REPAIR_ENTITY,
        ("entity", "position", "unit_number", "item", "count"),
    ),
    ActionKind.LOAD_AMMO: ActionContract(
        ActionKind.LOAD_AMMO,
        ("entity", "position", "item", "count"),
    ),
    ActionKind.STOW_MATERIALS: ActionContract(
        ActionKind.STOW_MATERIALS,
        ("position",),
    ),
}


def encode_action(action: Action) -> dict[str, Any]:
    payload = _encode_payload(action)
    return {
        "id": action.id,
        "type": action.kind.value,
        "payload": payload,
        "depends_on": list(action.depends_on),
        "idempotency_key": action.idempotency_key,
    }


def decode_action(value: Mapping[str, Any]) -> Action:
    try:
        kind = ActionKind(str(value["type"]))
        action_id = str(value["id"])
        idempotency_key = str(value["idempotency_key"])
    except (KeyError, ValueError) as exc:
        raise ActionCodecError(
            "action identity and supported type are required"
        ) from exc
    payload = _mapping(value.get("payload"), "payload")
    contract = ACTION_CODECS[kind]
    missing = tuple(
        field for field in contract.required_payload_fields if field not in payload
    )
    if missing:
        raise ActionCodecError(f"{kind.value} action is missing: {', '.join(missing)}")
    common: dict[str, Any] = {
        "id": action_id,
        "idempotency_key": idempotency_key,
        "depends_on": tuple(str(item) for item in value.get("depends_on", ())),
    }
    decoder = _DECODERS[kind]
    try:
        return decoder(payload, common)
    except (KeyError, TypeError, ValueError) as exc:
        raise ActionCodecError(f"invalid {kind.value} action: {exc}") from exc


def _encode_payload(action: Action) -> dict[str, Any]:
    if isinstance(action, BuildEntity):
        return _without_empty(
            {
                "entity": action.entity,
                "item": action.item,
                "position": _point_dict(action.position),
                "direction": action.direction,
                "recipe": action.recipe,
                "belt_to_ground_type": action.belt_to_ground_type,
                "block_id": action.block_id,
                "flow_id": action.flow_id,
                "port_id": action.port_id,
                "role": action.role,
                "material_kind": action.material_kind,
                "material_name": action.material_name,
            }
        )
    if isinstance(action, SetRecipe):
        return {
            "entity": action.entity,
            "position": _point_dict(action.position),
            "recipe": action.recipe,
        }
    if isinstance(action, SetDirection):
        return {
            "entity": action.entity,
            "position": _point_dict(action.position),
            "direction": action.direction,
        }
    if isinstance(action, MoveTo):
        return {"position": _point_dict(action.position)}
    if isinstance(action, SurveySector):
        return {
            "surface": action.surface,
            "center": _point_dict(action.center),
            "radius": action.radius,
        }
    if isinstance(action, GatherResource):
        return {
            "surface": action.surface,
            "resource": action.resource,
            "position": _point_dict(action.position),
            "amount": action.amount,
        }
    if isinstance(action, MineEntity):
        return {
            "surface": action.surface,
            "entity": action.entity,
            "position": _point_dict(action.position),
            "amount": action.amount,
        }
    if isinstance(action, HandCraft):
        return {"recipe": action.recipe, "count": action.count}
    if isinstance(action, TransferInventory):
        return {
            "source": action.source,
            "destination": action.destination,
            "items": [
                {"name": item.name, "amount": item.amount} for item in action.items
            ],
        }
    if isinstance(action, RegisterInput):
        return {
            "endpoint_id": action.endpoint_id,
            "item": action.item,
            "rate_per_minute": action.rate_per_minute,
            "entity_unit_number": action.entity_unit_number,
        }
    if isinstance(action, RegisterFluid):
        return {
            "endpoint_id": action.endpoint_id,
            "fluid": action.fluid,
            "rate_per_minute": action.rate_per_minute,
            "entity_unit_number": action.entity_unit_number,
            "fluidbox_index": action.fluidbox_index,
        }
    if isinstance(action, RegisterSupply):
        return {
            "depot_id": action.depot_id,
            "entity_unit_number": action.entity_unit_number,
        }
    if isinstance(action, SetStationName):
        return {
            "position": _point_dict(action.position),
            "station_name": action.station_name,
        }
    if isinstance(action, FuelTrain):
        return {
            "train_id": action.train_id,
            "fuel": {"name": action.fuel.name, "amount": action.fuel.amount},
        }
    if isinstance(action, ConfigureTrain):
        return _without_empty(
            {
                "train_id": action.train_id,
                "stations": list(action.stations),
                "cargo_item": action.cargo_item,
            }
        )
    if isinstance(action, LaunchRocket):
        return _without_empty(
            {
                "silo_position": _point_dict(action.silo_position),
                "payload_item": action.payload_item,
            }
        )
    if isinstance(action, DeconstructEntity):
        return _target_dict(action)
    if isinstance(action, UpgradeEntity):
        return {
            **_target_dict(action),
            "target": action.target,
            "item": action.item,
        }
    if isinstance(action, RepairEntity):
        return {
            **_target_dict(action),
            "item": action.item,
            "count": action.count,
        }
    if isinstance(action, LoadAmmo):
        payload: dict[str, Any] = {
            "entity": action.entity,
            "position": _point_dict(action.position),
            "unit_number": action.unit_number,
            "item": action.item,
            "count": action.count,
        }
        if action.slot:
            payload["slot"] = action.slot
        return payload
    if isinstance(action, StowMaterials):
        return {"position": _point_dict(action.position)}
    raise ActionCodecError(f"unsupported action object: {type(action).__name__}")


def _target_dict(
    action: DeconstructEntity | UpgradeEntity | RepairEntity,
) -> dict[str, Any]:
    return {
        "entity": action.entity,
        "position": _point_dict(action.position),
        "unit_number": action.unit_number,
    }


Decoder = Callable[[Mapping[str, Any], dict[str, Any]], Action]


def _build(payload: Mapping[str, Any], common: dict[str, Any]) -> Action:
    return BuildEntity(
        **common,
        entity=str(payload["entity"]),
        item=str(payload["item"]),
        position=_point(payload["position"]),
        direction=int(payload["direction"]),
        recipe=str(payload.get("recipe", "")),
        belt_to_ground_type=str(payload.get("belt_to_ground_type", "")),
        block_id=str(payload.get("block_id", "")),
        flow_id=str(payload.get("flow_id", "")),
        port_id=str(payload.get("port_id", "")),
        role=str(payload.get("role", "")),
        material_kind=str(payload.get("material_kind", "")),
        material_name=str(payload.get("material_name", "")),
    )


def _items(value: object) -> tuple[MaterialAmount, ...]:
    if not isinstance(value, list | tuple):
        raise TypeError("items must be an array")
    result: list[MaterialAmount] = []
    for item in value:
        material = _mapping(item, "item")
        result.append(MaterialAmount(str(material["name"]), int(material["amount"])))
    return tuple(result)


_DECODERS: Mapping[ActionKind, Decoder] = {
    ActionKind.BUILD: _build,
    ActionKind.SET_RECIPE: lambda p, c: SetRecipe(
        **c,
        entity=str(p["entity"]),
        position=_point(p["position"]),
        recipe=str(p["recipe"]),
    ),
    ActionKind.SET_DIRECTION: lambda p, c: SetDirection(
        **c,
        entity=str(p["entity"]),
        position=_point(p["position"]),
        direction=int(p["direction"]),
    ),
    ActionKind.MOVE_TO: lambda p, c: MoveTo(
        **c,
        position=_point(p["position"]),
    ),
    ActionKind.SURVEY_SECTOR: lambda p, c: SurveySector(
        **c,
        surface=str(p["surface"]),
        center=_point(p["center"]),
        radius=int(p["radius"]),
    ),
    ActionKind.GATHER_RESOURCE: lambda p, c: GatherResource(
        **c,
        surface=str(p["surface"]),
        resource=str(p["resource"]),
        position=_point(p["position"]),
        amount=int(p["amount"]),
    ),
    ActionKind.MINE_ENTITY: lambda p, c: MineEntity(
        **c,
        surface=str(p["surface"]),
        entity=str(p["entity"]),
        position=_point(p["position"]),
        amount=int(p["amount"]),
    ),
    ActionKind.HAND_CRAFT: lambda p, c: HandCraft(
        **c,
        recipe=str(p["recipe"]),
        count=int(p["count"]),
    ),
    ActionKind.TRANSFER_INVENTORY: lambda p, c: TransferInventory(
        **c,
        source=str(p["source"]),
        destination=str(p["destination"]),
        items=_items(p["items"]),
    ),
    ActionKind.REGISTER_INPUT: lambda p, c: RegisterInput(
        **c,
        endpoint_id=str(p["endpoint_id"]),
        item=str(p["item"]),
        rate_per_minute=float(p["rate_per_minute"]),
        entity_unit_number=int(p["entity_unit_number"]),
    ),
    ActionKind.REGISTER_FLUID: lambda p, c: RegisterFluid(
        **c,
        endpoint_id=str(p["endpoint_id"]),
        fluid=str(p["fluid"]),
        rate_per_minute=float(p["rate_per_minute"]),
        entity_unit_number=int(p["entity_unit_number"]),
        fluidbox_index=int(p["fluidbox_index"]),
    ),
    ActionKind.REGISTER_SUPPLY: lambda p, c: RegisterSupply(
        **c,
        depot_id=str(p["depot_id"]),
        entity_unit_number=int(p["entity_unit_number"]),
    ),
    ActionKind.SET_STATION_NAME: lambda p, c: SetStationName(
        **c,
        position=_point(p["position"]),
        station_name=str(p["station_name"]),
    ),
    ActionKind.FUEL_TRAIN: lambda p, c: FuelTrain(
        **c,
        train_id=str(p["train_id"]),
        fuel=MaterialAmount(
            str(_mapping(p["fuel"], "fuel")["name"]),
            int(_mapping(p["fuel"], "fuel")["amount"]),
        ),
    ),
    ActionKind.CONFIGURE_TRAIN: lambda p, c: ConfigureTrain(
        **c,
        train_id=str(p["train_id"]),
        stations=tuple(str(item) for item in p["stations"]),
        cargo_item=str(p.get("cargo_item", "")),
    ),
    ActionKind.LAUNCH_ROCKET: lambda p, c: LaunchRocket(
        **c,
        silo_position=_point(p["silo_position"]),
        payload_item=str(p.get("payload_item", "satellite")),
    ),
    ActionKind.DECONSTRUCT_ENTITY: lambda p, c: DeconstructEntity(
        **c,
        entity=str(p["entity"]),
        position=_point(p["position"]),
        unit_number=int(p["unit_number"]),
    ),
    ActionKind.UPGRADE_ENTITY: lambda p, c: UpgradeEntity(
        **c,
        entity=str(p["entity"]),
        position=_point(p["position"]),
        unit_number=int(p["unit_number"]),
        target=str(p["target"]),
        item=str(p["item"]),
    ),
    ActionKind.REPAIR_ENTITY: lambda p, c: RepairEntity(
        **c,
        entity=str(p["entity"]),
        position=_point(p["position"]),
        unit_number=int(p["unit_number"]),
        item=str(p["item"]),
        count=int(p["count"]),
    ),
    ActionKind.LOAD_AMMO: lambda p, c: LoadAmmo(
        **c,
        entity=str(p["entity"]),
        position=_point(p["position"]),
        item=str(p["item"]),
        count=int(p["count"]),
        unit_number=int(p.get("unit_number") or 0),
        slot=str(p.get("slot") or ""),
    ),
    ActionKind.STOW_MATERIALS: lambda p, c: StowMaterials(
        **c,
        position=_point(p["position"]),
    ),
}


def _mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be an object")
    return value


def _point(value: object) -> Point:
    position = _mapping(value, "position")
    return Point(float(position["x"]), float(position["y"]))


def _point_dict(value: Point) -> dict[str, float]:
    return {"x": value.x, "y": value.y}


def _without_empty(value: Mapping[str, Any]) -> dict[str, Any]:
    return {key: item for key, item in value.items() if item != ""}
