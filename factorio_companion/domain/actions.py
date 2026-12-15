from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar, TypeAlias


class ActionKind(StrEnum):
    BUILD = "build"
    SET_RECIPE = "set_recipe"
    SET_DIRECTION = "set_direction"
    MOVE_TO = "move_to"
    SURVEY_SECTOR = "survey_sector"
    GATHER_RESOURCE = "gather_resource"
    MINE_ENTITY = "mine_entity"
    HAND_CRAFT = "hand_craft"
    TRANSFER_INVENTORY = "transfer_inventory"
    REGISTER_INPUT = "register_input"
    REGISTER_FLUID = "register_fluid"
    REGISTER_SUPPLY = "register_supply"
    SET_STATION_NAME = "set_station_name"
    FUEL_TRAIN = "fuel_train"
    CONFIGURE_TRAIN = "configure_train"
    LAUNCH_ROCKET = "launch_rocket"
    DECONSTRUCT_ENTITY = "deconstruct_entity"
    UPGRADE_ENTITY = "upgrade_entity"
    REPAIR_ENTITY = "repair_entity"
    LOAD_AMMO = "load_ammo"
    STOW_MATERIALS = "stow_materials"


@dataclass(frozen=True, slots=True, order=True)
class Point:
    x: float
    y: float


@dataclass(frozen=True, slots=True, order=True)
class MaterialAmount:
    name: str
    amount: int

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("material name is required")
        if self.amount <= 0:
            raise ValueError("material amount must be positive")


@dataclass(frozen=True, slots=True, kw_only=True)
class DomainAction:
    id: str
    idempotency_key: str
    depends_on: tuple[str, ...] = ()
    kind: ClassVar[ActionKind]

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("action ID is required")
        if not self.idempotency_key:
            raise ValueError("action idempotency key is required")
        if self.id in self.depends_on:
            raise ValueError("an action cannot depend on itself")


@dataclass(frozen=True, slots=True, kw_only=True)
class BuildEntity(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.BUILD
    entity: str
    item: str
    position: Point
    direction: int
    recipe: str = ""
    belt_to_ground_type: str = ""
    block_id: str = ""
    flow_id: str = ""
    port_id: str = ""
    role: str = ""
    material_kind: str = ""
    material_name: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class SetRecipe(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.SET_RECIPE
    position: Point
    entity: str
    recipe: str


@dataclass(frozen=True, slots=True, kw_only=True)
class SetDirection(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.SET_DIRECTION
    position: Point
    entity: str
    direction: int


@dataclass(frozen=True, slots=True, kw_only=True)
class MoveTo(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.MOVE_TO
    position: Point


@dataclass(frozen=True, slots=True, kw_only=True)
class SurveySector(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.SURVEY_SECTOR
    surface: str
    center: Point
    radius: int


@dataclass(frozen=True, slots=True, kw_only=True)
class GatherResource(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.GATHER_RESOURCE
    surface: str
    resource: str
    position: Point
    amount: int


@dataclass(frozen=True, slots=True, kw_only=True)
class MineEntity(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.MINE_ENTITY
    surface: str
    entity: str
    position: Point
    amount: int = 1


@dataclass(frozen=True, slots=True, kw_only=True)
class HandCraft(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.HAND_CRAFT
    recipe: str
    count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class TransferInventory(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.TRANSFER_INVENTORY
    source: str
    destination: str
    items: tuple[MaterialAmount, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class RegisterInput(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.REGISTER_INPUT
    endpoint_id: str
    item: str
    rate_per_minute: float
    entity_unit_number: int


@dataclass(frozen=True, slots=True, kw_only=True)
class RegisterFluid(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.REGISTER_FLUID
    endpoint_id: str
    fluid: str
    rate_per_minute: float
    entity_unit_number: int
    fluidbox_index: int


@dataclass(frozen=True, slots=True, kw_only=True)
class RegisterSupply(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.REGISTER_SUPPLY
    depot_id: str
    entity_unit_number: int


@dataclass(frozen=True, slots=True, kw_only=True)
class SetStationName(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.SET_STATION_NAME
    position: Point
    station_name: str


@dataclass(frozen=True, slots=True, kw_only=True)
class FuelTrain(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.FUEL_TRAIN
    train_id: str
    fuel: MaterialAmount


@dataclass(frozen=True, slots=True, kw_only=True)
class ConfigureTrain(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.CONFIGURE_TRAIN
    train_id: str
    stations: tuple[str, ...]
    cargo_item: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class LaunchRocket(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.LAUNCH_ROCKET
    silo_position: Point
    payload_item: str = "satellite"


@dataclass(frozen=True, slots=True, kw_only=True)
class _EntityTarget(DomainAction):
    """An existing entity bound by identity, name, and position."""

    entity: str
    position: Point
    unit_number: int

    def __post_init__(self) -> None:
        DomainAction.__post_init__(self)
        if not self.entity:
            raise ValueError("target entity name is required")
        if self.unit_number <= 0:
            raise ValueError("target entity unit number is required")


@dataclass(frozen=True, slots=True, kw_only=True)
class DeconstructEntity(_EntityTarget):
    kind: ClassVar[ActionKind] = ActionKind.DECONSTRUCT_ENTITY


@dataclass(frozen=True, slots=True, kw_only=True)
class UpgradeEntity(_EntityTarget):
    kind: ClassVar[ActionKind] = ActionKind.UPGRADE_ENTITY
    target: str
    item: str

    def __post_init__(self) -> None:
        _EntityTarget.__post_init__(self)
        if not self.target or not self.item:
            raise ValueError("upgrade target entity and item are required")
        if self.target == self.entity:
            raise ValueError("an entity cannot be upgraded to itself")


@dataclass(frozen=True, slots=True, kw_only=True)
class RepairEntity(_EntityTarget):
    kind: ClassVar[ActionKind] = ActionKind.REPAIR_ENTITY
    item: str
    count: int

    def __post_init__(self) -> None:
        _EntityTarget.__post_init__(self)
        if not self.item:
            raise ValueError("repair item is required")
        if self.count <= 0:
            raise ValueError("repair item count must be positive")


@dataclass(frozen=True, slots=True, kw_only=True)
class LoadAmmo(DomainAction):
    """Put ammunition in a turret, or fuel in a vehicle (``slot`` "fuel").

    An existing turret is bound by unit number. A turret the same plan builds
    has none yet, so it is bound by name and position and ``unit_number`` is 0.
    """

    kind: ClassVar[ActionKind] = ActionKind.LOAD_AMMO
    entity: str
    position: Point
    item: str
    count: int
    unit_number: int = 0
    slot: str = ""

    def __post_init__(self) -> None:
        DomainAction.__post_init__(self)
        if not self.entity:
            raise ValueError("turret entity name is required")
        if not self.item:
            raise ValueError("ammunition item is required")
        if self.count <= 0:
            raise ValueError("ammunition count must be positive")
        if self.unit_number < 0:
            raise ValueError("turret unit number cannot be negative")
        if self.slot not in {"", "fuel"}:
            raise ValueError("load slot must be empty or fuel")


@dataclass(frozen=True, slots=True, kw_only=True)
class StowMaterials(DomainAction):
    kind: ClassVar[ActionKind] = ActionKind.STOW_MATERIALS
    position: Point


Action: TypeAlias = (
    BuildEntity
    | SetRecipe
    | SetDirection
    | MoveTo
    | SurveySector
    | GatherResource
    | MineEntity
    | HandCraft
    | TransferInventory
    | RegisterInput
    | RegisterFluid
    | RegisterSupply
    | SetStationName
    | FuelTrain
    | ConfigureTrain
    | LaunchRocket
    | DeconstructEntity
    | UpgradeEntity
    | RepairEntity
    | LoadAmmo
    | StowMaterials
)
