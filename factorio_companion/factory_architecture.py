from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from factorio_companion.contracts.models.topology import (
    TopologyBlock,
    TopologyFlow,
)
from factorio_companion.domain.enums import (
    FactoryArchitecture,
)
from factorio_companion.domain.factory import (
    ArchitectureQuote,
    ModuleInstance,
    ModulePort,
    ModuleTemplate,
)

from .models import Position

CELL_SIZE = 32
HYBRID_DISTRICT_SIZE = 64
HYBRID_CORRIDOR_WIDTH = 16
CITY_BLOCK_SIZE = 128
CITY_BLOCK_INTERIOR = 96
MAIN_BUS_WIDTH = 24
MAIN_BUS_ITEM_LANES = 12
MAIN_BUS_FLUID_PAIRS = 2


class ArchitecturePlanningError(ValueError):
    pass


@dataclass(frozen=True)
class ArchitectureSelection:
    requested: FactoryArchitecture
    selected: FactoryArchitecture
    quotes: tuple[ArchitectureQuote, ...]

    @property
    def quote(self) -> ArchitectureQuote:
        for quote in self.quotes:
            if quote.architecture == self.selected:
                return quote
        raise ArchitecturePlanningError(
            f"selected architecture has no quote: {self.selected.value}"
        )


class FactoryArchitecturePlanner:
    """Deterministic module placement and architecture comparison.

    The AI may choose an architecture or request auto selection. This planner
    owns all dimensions, stable placement slots, feasibility checks, and quote
    ordering.
    """

    _TIE_BREAK = {
        FactoryArchitecture.HYBRID_RAIL: 0,
        FactoryArchitecture.RAIL_CITY_BLOCK: 1,
        FactoryArchitecture.MAIN_BUS: 2,
    }

    def __init__(
        self,
        templates: Iterable[ModuleTemplate] | None = None,
    ):
        selected = tuple(templates or default_module_templates())
        self.templates = {
            template.id: template
            for template in sorted(selected, key=lambda value: value.id)
        }
        self._validate_templates()

    @property
    def template_versions(self) -> dict[str, int]:
        return {
            template.id: template.version
            for template in self.templates.values()
        }

    def quote_all(
        self,
        blocks: Iterable[TopologyBlock | dict[str, Any]],
        flows: Iterable[TopologyFlow | dict[str, Any]],
        zone: dict[str, Any],
        *,
        material_quote: dict[str, int] | None = None,
        power_kw: float = 0.0,
    ) -> tuple[ArchitectureQuote, ...]:
        normalized_blocks = tuple(self._block(value) for value in blocks)
        normalized_flows = tuple(self._flow(value) for value in flows)
        return tuple(
            self._quote(
                architecture,
                normalized_blocks,
                normalized_flows,
                zone,
                material_quote or {},
                power_kw,
            )
            for architecture in (
                FactoryArchitecture.HYBRID_RAIL,
                FactoryArchitecture.RAIL_CITY_BLOCK,
                FactoryArchitecture.MAIN_BUS,
            )
        )

    def select(
        self,
        requested: FactoryArchitecture | str,
        blocks: Iterable[TopologyBlock | dict[str, Any]],
        flows: Iterable[TopologyFlow | dict[str, Any]],
        zone: dict[str, Any],
        *,
        material_quote: dict[str, int] | None = None,
        power_kw: float = 0.0,
    ) -> ArchitectureSelection:
        requested_architecture = _architecture(requested)
        quotes = self.quote_all(
            blocks,
            flows,
            zone,
            material_quote=material_quote,
            power_kw=power_kw,
        )
        if requested_architecture != FactoryArchitecture.AUTO:
            selected = next(
                (
                    quote
                    for quote in quotes
                    if quote.architecture == requested_architecture
                ),
                None,
            )
            if selected is None or not selected.feasible:
                reasons = (
                    "; ".join(selected.reasons)
                    if selected is not None
                    else "no quote"
                )
                raise ArchitecturePlanningError(
                    f"{requested_architecture.value} is infeasible: {reasons}"
                )
            return ArchitectureSelection(
                requested=requested_architecture,
                selected=requested_architecture,
                quotes=quotes,
            )
        feasible = [quote for quote in quotes if quote.feasible]
        if not feasible:
            reasons = "; ".join(
                f"{quote.architecture.value}: {', '.join(quote.reasons)}"
                for quote in quotes
            )
            raise ArchitecturePlanningError(
                f"no factory architecture fits the approved zone: {reasons}"
            )
        selected = min(feasible, key=self._rank_key)
        return ArchitectureSelection(
            requested=FactoryArchitecture.AUTO,
            selected=selected.architecture,
            quotes=quotes,
        )

    def place_modules(
        self,
        mission_id: str,
        stage_id: str,
        architecture: FactoryArchitecture | str,
        blocks: Iterable[TopologyBlock | dict[str, Any]],
        zone: dict[str, Any],
        *,
        slot_offset: int = 0,
    ) -> tuple[ModuleInstance, ...]:
        selected = _architecture(architecture)
        if selected == FactoryArchitecture.AUTO:
            raise ArchitecturePlanningError(
                "auto architecture must be resolved before module placement"
            )
        normalized = sorted(
            (self._block(value) for value in blocks),
            key=lambda value: (value.zone_id, value.capability, value.id),
        )
        bounds = self._zone_bounds(zone)
        offset = max(0, int(slot_offset))
        slots = self._slots(
            selected,
            offset + len(normalized),
            bounds,
        )[offset:]
        instances: list[ModuleInstance] = []
        for index, (block, position) in enumerate(zip(normalized, slots, strict=False)):
            template = self._template_for(block.capability, selected)
            if not self._template_fits(template, position, bounds):
                raise ArchitecturePlanningError(
                    f"module {block.id} does not fit the approved zone"
                )
            instances.append(
                ModuleInstance(
                    id=f"{mission_id}:{stage_id}:module:{index:04d}",
                    template_id=template.id,
                    template_version=template.version,
                    mission_id=mission_id,
                    stage_id=stage_id,
                    position=position,
                    port_bindings=self._port_bindings(template, block),
                )
            )
        return tuple(instances)

    def _quote(
        self,
        architecture: FactoryArchitecture,
        blocks: tuple[TopologyBlock, ...],
        flows: tuple[TopologyFlow, ...],
        zone: dict[str, Any],
        material_quote: dict[str, int],
        power_kw: float,
    ) -> ArchitectureQuote:
        bounds = self._zone_bounds(zone)
        width = bounds[2] - bounds[0]
        height = bounds[3] - bounds[1]
        reasons: list[str] = []
        module_count = len(blocks)
        item_materials = {
            flow.material_name
            for flow in flows
            if flow.material_kind == "item"
        }
        fluid_materials = {
            flow.material_name
            for flow in flows
            if flow.material_kind == "fluid"
        }
        if architecture == FactoryArchitecture.MAIN_BUS:
            if len(item_materials) > MAIN_BUS_ITEM_LANES:
                reasons.append(
                    f"requires {len(item_materials)} item lanes; "
                    f"main bus supports {MAIN_BUS_ITEM_LANES}"
                )
            if len(fluid_materials) > MAIN_BUS_FLUID_PAIRS:
                reasons.append(
                    f"requires {len(fluid_materials)} fluid pairs; "
                    f"main bus supports {MAIN_BUS_FLUID_PAIRS}"
                )
        try:
            slots = self._slots(architecture, module_count, bounds)
        except ArchitecturePlanningError as exc:
            reasons.append(str(exc))
            slots = ()
        for block in blocks:
            try:
                self._template_for(block.capability, architecture)
            except ArchitecturePlanningError as exc:
                reasons.append(str(exc))
        footprint = self._footprint(architecture, module_count)
        if footprint > width * height:
            reasons.append(
                f"requires {math.ceil(footprint)} tiles in a "
                f"{math.ceil(width * height)}-tile zone"
            )
        transport_cost = self._transport_cost(
            architecture,
            blocks,
            flows,
        )
        infrastructure = self._infrastructure_materials(
            architecture,
            module_count,
            len(item_materials),
            len(fluid_materials),
        )
        material_cost = sum(
            max(0, int(value)) for value in material_quote.values()
        ) + sum(infrastructure.values())
        occupied = min(width * height, footprint)
        expansion_headroom = (
            max(0.0, (width * height - occupied) / max(1.0, occupied))
            if occupied
            else max(0.0, width * height / (CELL_SIZE * CELL_SIZE))
        )
        if module_count and len(slots) != module_count:
            reasons.append("stable module slots could not be allocated")
        return ArchitectureQuote(
            architecture=architecture,
            feasible=not reasons,
            transport_cost=transport_cost,
            footprint_tiles=footprint,
            material_cost=material_cost,
            expansion_headroom=expansion_headroom,
            power_kw=max(0.0, float(power_kw)),
            reasons=tuple(sorted(set(reasons))),
            module_count=module_count,
        )

    def _slots(
        self,
        architecture: FactoryArchitecture,
        count: int,
        bounds: tuple[float, float, float, float],
    ) -> tuple[Position, ...]:
        if count <= 0:
            return ()
        left, top, right, bottom = bounds
        slots: list[Position] = []
        if architecture == FactoryArchitecture.HYBRID_RAIL:
            stride = HYBRID_DISTRICT_SIZE + HYBRID_CORRIDOR_WIDTH
            districts_per_row = max(1, int((right - left) // stride))
            for index in range(count):
                district = index // 4
                local = index % 4
                district_x = district % districts_per_row
                district_y = district // districts_per_row
                x = (
                    self._align(left + 2)
                    + district_x * stride
                    + (local % 2) * CELL_SIZE
                )
                y = (
                    self._align(top + 2)
                    + district_y * stride
                    + (local // 2) * CELL_SIZE
                )
                slots.append(Position(x, y))
        elif architecture == FactoryArchitecture.RAIL_CITY_BLOCK:
            blocks_per_row = max(1, int((right - left) // CITY_BLOCK_SIZE))
            for index in range(count):
                city_block = index // 9
                local = index % 9
                block_x = city_block % blocks_per_row
                block_y = city_block // blocks_per_row
                x = (
                    self._align(left + 2)
                    + block_x * CITY_BLOCK_SIZE
                    + 16
                    + (local % 3) * CELL_SIZE
                )
                y = (
                    self._align(top + 2)
                    + block_y * CITY_BLOCK_SIZE
                    + 16
                    + (local // 3) * CELL_SIZE
                )
                slots.append(Position(x, y))
        elif architecture == FactoryArchitecture.MAIN_BUS:
            origin_x = self._align(left + MAIN_BUS_WIDTH + 4)
            origin_y = self._align(top + 2)
            for index in range(count):
                side = index % 2
                row = index // 2
                x = (
                    origin_x
                    if side == 0
                    else self._align(
                        right - MAIN_BUS_WIDTH - CELL_SIZE - 4
                    )
                )
                y = origin_y + row * CELL_SIZE
                slots.append(Position(x, y))
        else:
            raise ArchitecturePlanningError(
                f"unsupported architecture: {architecture.value}"
            )
        for position in slots:
            if (
                position.x < left
                or position.y < top
                or position.x + CELL_SIZE > right
                or position.y + CELL_SIZE > bottom
            ):
                raise ArchitecturePlanningError(
                    f"{architecture.value} module grid exceeds approved zone"
                )
        return tuple(slots)

    @staticmethod
    def _footprint(
        architecture: FactoryArchitecture,
        module_count: int,
    ) -> float:
        if module_count <= 0:
            return 0.0
        if architecture == FactoryArchitecture.HYBRID_RAIL:
            return (
                math.ceil(module_count / 4)
                * (HYBRID_DISTRICT_SIZE + HYBRID_CORRIDOR_WIDTH)
                * HYBRID_DISTRICT_SIZE
            )
        if architecture == FactoryArchitecture.RAIL_CITY_BLOCK:
            return math.ceil(module_count / 9) * CITY_BLOCK_SIZE**2
        rows = math.ceil(module_count / 2)
        return rows * CELL_SIZE * (CELL_SIZE * 2 + MAIN_BUS_WIDTH)

    @staticmethod
    def _transport_cost(
        architecture: FactoryArchitecture,
        blocks: tuple[TopologyBlock, ...],
        flows: tuple[TopologyFlow, ...],
    ) -> float:
        index_by_id = {
            block.id: index
            for index, block in enumerate(
                sorted(blocks, key=lambda value: value.id)
            )
        }
        distance_scale = {
            FactoryArchitecture.HYBRID_RAIL: 40.0,
            FactoryArchitecture.RAIL_CITY_BLOCK: 128.0,
            FactoryArchitecture.MAIN_BUS: 32.0,
        }[architecture]
        total = 0.0
        for flow in flows:
            source = index_by_id.get(flow.source_id, -1)
            target = index_by_id.get(flow.target_id, source + 1)
            hops = max(1, abs(target - source))
            if architecture == FactoryArchitecture.RAIL_CITY_BLOCK:
                hops = max(1, math.ceil(hops / 9))
            elif architecture == FactoryArchitecture.HYBRID_RAIL:
                hops = max(1, math.ceil(hops / 4))
            total += max(0.0, flow.rate_per_minute) * hops * distance_scale
        return total

    @staticmethod
    def _infrastructure_materials(
        architecture: FactoryArchitecture,
        module_count: int,
        item_lanes: int,
        fluid_pairs: int,
    ) -> Counter[str]:
        result: Counter[str] = Counter()
        if architecture == FactoryArchitecture.HYBRID_RAIL:
            districts = math.ceil(module_count / 4)
            result["transport-belt"] = districts * 128
            result["pipe"] = districts * 32 * fluid_pairs
            result["rail"] = max(0, districts - 1) * 64
        elif architecture == FactoryArchitecture.RAIL_CITY_BLOCK:
            blocks = math.ceil(module_count / 9)
            result["rail"] = blocks * 256
            result["rail-signal"] = blocks * 16
            result["train-stop"] = blocks * 2
        else:
            rows = math.ceil(module_count / 2)
            result["transport-belt"] = rows * CELL_SIZE * item_lanes
            result["pipe"] = rows * CELL_SIZE * fluid_pairs * 2
        return result

    def _template_for(
        self,
        capability: str,
        architecture: FactoryArchitecture,
    ) -> ModuleTemplate:
        family = _capability_family(capability)
        candidates = [
            template
            for template in self.templates.values()
            if template.capability == family
            and architecture in template.architectures
        ]
        if not candidates:
            raise ArchitecturePlanningError(
                f"no {architecture.value} module template supports {family}"
            )
        return candidates[0]

    @staticmethod
    def _port_bindings(
        template: ModuleTemplate,
        block: TopologyBlock,
    ) -> dict[str, str]:
        inputs = [
            str(value.get("name") or value.get("item") or value.get("fluid") or "")
            for value in block.inputs
        ]
        outputs = [
            str(value.get("name") or value.get("item") or value.get("fluid") or "")
            for value in block.outputs
        ]
        bindings: dict[str, str] = {}
        input_index = 0
        output_index = 0
        for port in template.ports:
            if port.direction == "input" and input_index < len(inputs):
                bindings[port.id] = inputs[input_index]
                input_index += 1
            elif port.direction == "output" and output_index < len(outputs):
                bindings[port.id] = outputs[output_index]
                output_index += 1
        return bindings

    def _validate_templates(self) -> None:
        if not self.templates:
            raise ArchitecturePlanningError(
                "at least one module template is required"
            )
        valid_sides = {"north", "east", "south", "west"}
        valid_directions = {"input", "output", "bidirectional"}
        for template in self.templates.values():
            if template.width % CELL_SIZE or template.height % CELL_SIZE:
                raise ArchitecturePlanningError(
                    f"template {template.id} is not aligned to {CELL_SIZE} tiles"
                )
            seen: set[str] = set()
            for port in template.ports:
                if not port.id or port.id in seen:
                    raise ArchitecturePlanningError(
                        f"template {template.id} has duplicate or empty port IDs"
                    )
                seen.add(port.id)
                if port.side not in valid_sides:
                    raise ArchitecturePlanningError(
                        f"template {template.id} has invalid side {port.side}"
                    )
                if port.direction not in valid_directions:
                    raise ArchitecturePlanningError(
                        f"template {template.id} has invalid port direction"
                    )
                if port.capacity_per_minute <= 0:
                    raise ArchitecturePlanningError(
                        f"template {template.id} has a non-positive port capacity"
                    )

    @staticmethod
    def _template_fits(
        template: ModuleTemplate,
        position: Position,
        bounds: tuple[float, float, float, float],
    ) -> bool:
        left, top, right, bottom = bounds
        return (
            position.x - template.service_margin >= left
            and position.y - template.service_margin >= top
            and position.x + template.width + template.service_margin <= right
            and position.y + template.height + template.service_margin <= bottom
        )

    @staticmethod
    def _zone_bounds(
        zone: dict[str, Any],
    ) -> tuple[float, float, float, float]:
        area = dict(zone.get("area") or zone)
        try:
            left = float(area["left_top_x"])
            top = float(area["left_top_y"])
            right = float(area["right_bottom_x"])
            bottom = float(area["right_bottom_y"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ArchitecturePlanningError(
                "architecture quote requires a bounded expansion zone"
            ) from exc
        if right <= left or bottom <= top:
            raise ArchitecturePlanningError(
                "architecture zone must have positive area"
            )
        return left, top, right, bottom

    @staticmethod
    def _align(value: float) -> int:
        return math.ceil(value / CELL_SIZE) * CELL_SIZE

    @staticmethod
    def _block(value: TopologyBlock | dict[str, Any]) -> TopologyBlock:
        return (
            value
            if isinstance(value, TopologyBlock)
            else TopologyBlock.from_dict(value)
        )

    @staticmethod
    def _flow(value: TopologyFlow | dict[str, Any]) -> TopologyFlow:
        return (
            value
            if isinstance(value, TopologyFlow)
            else TopologyFlow.from_dict(value)
        )

    @classmethod
    def _rank_key(
        cls,
        quote: ArchitectureQuote,
    ) -> tuple[float, float, int, float, int]:
        return (
            quote.transport_cost,
            quote.footprint_tiles,
            quote.material_cost,
            -quote.expansion_headroom,
            cls._TIE_BREAK[quote.architecture],
        )


def default_module_templates() -> tuple[ModuleTemplate, ...]:
    architectures = (
        FactoryArchitecture.HYBRID_RAIL,
        FactoryArchitecture.RAIL_CITY_BLOCK,
        FactoryArchitecture.MAIN_BUS,
    )
    result: list[ModuleTemplate] = []
    for capability in (
        "production",
        "fluid-production",
        "science",
        "batch-mall",
        "smelting",
        "mining",
        "power",
        "railhead",
    ):
        fluid = capability == "fluid-production"
        geometry_template_ids = {
            "production": (
                "solid-one-input-v1",
                "solid-two-input-v1",
                "solid-three-input-v1",
            ),
            "fluid-production": (
                "fluid-1-input-v1",
                "fluid-2-input-v1",
            ),
            "science": (
                "solid-one-input-v1",
                "solid-two-input-v1",
                "solid-three-input-v1",
            ),
            "batch-mall": (
                "solid-one-input-v1",
                "solid-two-input-v1",
                "solid-three-input-v1",
            ),
            "smelting": ("furnace-row-v1",),
            "power": ("steam-one-boiler-two-engine-v1",),
        }.get(capability, ())
        result.append(
            ModuleTemplate(
                id=f"module-{capability}-32-v1",
                version=1,
                capability=capability,
                width=32,
                height=32,
                service_margin=2,
                ports=(
                    ModulePort(
                        id="input-north",
                        side="north",
                        offset=8,
                        material_kind="fluid" if fluid else "item",
                        direction="input",
                        capacity_per_minute=12000 if fluid else 2700,
                    ),
                    ModulePort(
                        id="input-south",
                        side="south",
                        offset=8,
                        material_kind="item",
                        direction="input",
                        capacity_per_minute=2700,
                    ),
                    ModulePort(
                        id="output-east",
                        side="east",
                        offset=16,
                        material_kind="fluid" if fluid else "item",
                        direction="output",
                        capacity_per_minute=12000 if fluid else 2700,
                    ),
                    ModulePort(
                        id="power-west",
                        side="west",
                        offset=16,
                        material_kind="power",
                        direction="input",
                        capacity_per_minute=100000,
                    ),
                ),
                architectures=architectures,
                expansion_cells=1,
                geometry_template_ids=geometry_template_ids,
            )
        )
    return tuple(result)


def _capability_family(capability: str) -> str:
    normalized = capability.strip().lower()
    if "rail" in normalized:
        return "railhead"
    if "power" in normalized:
        return "power"
    if "mine" in normalized or "mining" in normalized:
        return "mining"
    if "smelt" in normalized or "furnace" in normalized:
        return "smelting"
    if "science" in normalized or "lab" in normalized:
        return "science"
    if "mall" in normalized or "replenish" in normalized:
        return "batch-mall"
    if (
        "fluid" in normalized
        or "oil" in normalized
        or "chemical" in normalized
        or "sulfur" in normalized
    ):
        return "fluid-production"
    return "production"


def _architecture(
    value: FactoryArchitecture | str,
) -> FactoryArchitecture:
    return (
        value
        if isinstance(value, FactoryArchitecture)
        else FactoryArchitecture(str(value))
    )
