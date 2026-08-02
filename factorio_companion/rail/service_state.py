"""State passed between deterministic rail-service compilation phases."""

from __future__ import annotations

from dataclasses import dataclass, field

from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.geometry.routing import BeltRouteStep
from factorio_companion.models import Position
from factorio_companion.planning.catalog import PrototypeCatalog

from .assembly import RailPlanAssembly
from .types import RailServiceGeometry

DrillOutputOptions = tuple[tuple[int, tuple[int, int]], ...]
GroupRecord = tuple[
    int,
    tuple[Position, ...],
    Position,
    dict[tuple[int, int], int],
]


@dataclass
class RailServiceState:
    assembly: RailPlanAssembly
    service: RailServiceGeometry
    capabilities: CapabilitySnapshot
    catalog: PrototypeCatalog
    patches: dict[str, dict]
    routing_order: str
    first_service_by_item: dict[str, str]
    output_endpoints_per_service: int
    maximum_endpoint_rate: float
    loading_departure_window_minutes: float
    maximum_loading_departure_items: int
    block_id: str = ""
    other_service_reservations: set[tuple[int, int]] = field(default_factory=set)
    rail_actions: dict[tuple[int, int], str] = field(default_factory=dict)
    loading_stop_position: Position = field(default_factory=lambda: Position(0, 0))
    unloading_stop_position: Position = field(default_factory=lambda: Position(0, 0))
    loading_name: str = ""
    unloading_name: str = ""
    loading_cargo_centers: tuple[float, ...] = ()
    unloading_cargo_centers: tuple[float, ...] = ()
    loading_transfer_offsets: tuple[float, ...] = ()
    station_power_consumers: set[tuple[int, int]] = field(default_factory=set)
    station_reserved_tiles: set[tuple[int, int]] = field(default_factory=set)
    train_positions: tuple[tuple[str, Position, int], ...] = ()
    train_actions: list[str] = field(default_factory=list)
    fuel_action: str = ""
    loader_targets: list[Position] = field(default_factory=list)
    feeder_actions_by_side: dict[int, dict[tuple[int, int], str]] = field(
        default_factory=dict
    )
    source_side: int = 1
    opposite_side: int = -1
    approach_direction: int = 0
    branch_index: int = 0
    selected_drills: list[Position] = field(default_factory=list)
    drill_output_options: dict[tuple[int, int], DrillOutputOptions] = field(
        default_factory=dict
    )
    group_records: tuple[GroupRecord, ...] = ()
    group_backbones: dict[int, tuple[BeltRouteStep, ...]] = field(default_factory=dict)
    service_network: dict[tuple[int, int], int] = field(default_factory=dict)
    future_backbone_non_ingress: set[tuple[int, int]] = field(default_factory=set)
    future_backbone_tiles: set[tuple[int, int]] = field(default_factory=set)

    @property
    def supports_underground(self) -> bool:
        return (
            "underground-belt" in self.capabilities.entities
            and "underground-belt" in self.catalog.items
        )
