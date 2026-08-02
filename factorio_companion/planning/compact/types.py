from __future__ import annotations

from dataclasses import dataclass

from factorio_companion.blueprint_ir import BlueprintIR
from factorio_companion.contracts.models.factory import GeometryTemplateInstance
from factorio_companion.models import Position
from factorio_companion.planning.types import ProductionNode

COMPACT_SOLID_PLANNER_VERSION = "blueprint-modular-v1"
COMPACT_MIXED_PLANNER_VERSION = "blueprint-mixed-v1"


@dataclass(frozen=True)
class PreparedBlock:
    id: str
    node: ProductionNode
    depth: int
    product: str
    input_order: tuple[str, ...]
    fluid_input_order: tuple[str, ...]
    input_rates: dict[str, float]
    output_rate: float
    local_ir: BlueprintIR
    local_instances: tuple[GeometryTemplateInstance, ...]
    local_routes: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class PlacedBlock:
    prepared: PreparedBlock
    ir: BlueprintIR
    instances: tuple[GeometryTemplateInstance, ...]
    routes: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class FlowContract:
    id: str
    item: str
    rate: float
    source_endpoint_id: str
    source_block_id: str
    target_block_id: str
    target_port_id: str
    entity_ids: tuple[str, ...]
    material_kind: str = "item"
    source_fluid_endpoint_id: str = ""


@dataclass(frozen=True)
class SolidLogistics:
    belt_name: str
    inserter_name: str
    long_handed_inserter_name: str
    chest_name: str
    pole_name: str
    inserter_capacity_per_minute: float
    long_handed_capacity_per_minute: float


@dataclass(frozen=True)
class CompactSiteConstraints:
    blocked_tiles: frozenset[tuple[int, int]]
    existing_power: tuple[tuple[Position, str], ...]
    anchor_offsets: tuple[tuple[int, int], ...]
    coordinate_phase: Position
    endpoint_materials: frozenset[str]
