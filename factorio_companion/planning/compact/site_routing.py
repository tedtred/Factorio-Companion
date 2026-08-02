from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable

from factorio_companion.blueprint_ir import BlueprintEntity, BlueprintIR, BlueprintPort
from factorio_companion.compact_layout import CompactLayoutError
from factorio_companion.contracts.models.planning import (
    InputAllocation,
)
from factorio_companion.contracts.models.world import (
    InputEndpoint,
)
from factorio_companion.geometry_emitters import (
    emit_port_connection,
)
from factorio_companion.geometry_templates import (
    GeometryTemplateError,
)
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import (
    PrototypeCatalog,
)

from .contracts import (
    direction_vector,
    offset,
    position_tile,
    safe_id,
    vector_direction,
)
from .types import SolidLogistics


def endpoint_egress_ir(
    endpoint: InputEndpoint,
    catalog: PrototypeCatalog,
    capability_fingerprint: str,
    logistics: SolidLogistics,
) -> tuple[BlueprintIR, BlueprintPort, tuple[str, ...]]:
    direction = endpoint_egress_direction(endpoint)
    vector = direction_vector(direction)
    inserter_position = endpoint.egress_inserter_position or offset(
        endpoint.position,
        vector,
        1,
    )
    belt_position = endpoint.egress_belt_position or offset(
        endpoint.position,
        vector,
        2,
    )
    inserter = BlueprintEntity(
        f"endpoint:{endpoint.id}:inserter",
        logistics.inserter_name,
        inserter_position,
        (direction + 8) % 16,
        entity_type="inserter",
        metadata={
            "item": entity_item(
                catalog,
                logistics.inserter_name,
            ),
            "filter_item": endpoint.item,
            "source_endpoint_id": endpoint.id,
            "template_role": "endpoint-egress-inserter",
        },
    )
    belt = BlueprintEntity(
        f"endpoint:{endpoint.id}:belt",
        "transport-belt",
        belt_position,
        direction,
        entity_type="transport-belt",
        metadata={
            "item": "transport-belt",
            "material_item": endpoint.item,
            "source_endpoint_id": endpoint.id,
            "template_role": "endpoint-egress-belt",
            "depends_on": [inserter.id],
        },
    )
    port = BlueprintPort(
        f"endpoint:{endpoint.id}:source",
        "item",
        "output",
        offset(belt_position, vector, 1),
        direction,
        endpoint.available_rate,
        endpoint.item,
    )
    result = BlueprintIR(
        label=f"Endpoint {endpoint.id}",
        entities=(inserter, belt),
        ports=(port,),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return result, port, (inserter.id, belt.id)


def endpoint_egress_direction(endpoint: InputEndpoint) -> int:
    if endpoint.egress_direction is not None:
        return int(endpoint.egress_direction)
    if endpoint.source_position is None:
        return int(endpoint.direction)
    delta_x = endpoint.position.x - endpoint.source_position.x
    delta_y = endpoint.position.y - endpoint.source_position.y
    if abs(delta_x) >= abs(delta_y) and abs(delta_x) > 1e-6:
        return int(Direction.EAST if delta_x > 0 else Direction.WEST)
    if abs(delta_y) > 1e-6:
        return int(Direction.SOUTH if delta_y > 0 else Direction.NORTH)
    return int(endpoint.direction)


def select_solid_logistics(
    catalog: PrototypeCatalog,
    *,
    requires_long_handed: bool,
) -> SolidLogistics:
    if not catalog.strict_entities:
        return SolidLogistics(
            "transport-belt",
            "fast-inserter",
            "long-handed-inserter",
            "steel-chest",
            "medium-electric-pole",
            120.0,
            60.0,
        )

    def select(role: str, candidates: tuple[str, ...]) -> str:
        selected = next(
            (
                name
                for name in candidates
                if name in catalog.entities and catalog.entities[name].available
            ),
            "",
        )
        if not selected:
            raise CompactLayoutError(
                f"compact production has no currently placeable {role}; "
                f"checked {', '.join(candidates)}"
            )
        return selected

    belt_name = select("transport belt", ("transport-belt",))
    inserter_name = select(
        "solid-item inserter",
        ("fast-inserter", "bulk-inserter", "inserter"),
    )
    long_handed_name = next(
        (
            name
            for name in ("long-handed-inserter",)
            if name in catalog.entities and catalog.entities[name].available
        ),
        "",
    )
    if requires_long_handed and not long_handed_name:
        raise CompactLayoutError(
            "compact multi-input production requires a currently "
            "placeable long-handed inserter"
        )
    chest_name = select(
        "output chest",
        ("steel-chest", "iron-chest", "wooden-chest"),
    )
    pole_name = select(
        "compact electric pole",
        ("medium-electric-pole", "small-electric-pole"),
    )
    return SolidLogistics(
        belt_name,
        inserter_name,
        long_handed_name or inserter_name,
        chest_name,
        pole_name,
        inserter_capacity_per_minute(inserter_name),
        (
            inserter_capacity_per_minute(long_handed_name)
            if long_handed_name
            else inserter_capacity_per_minute(inserter_name)
        ),
    )


def compact_anchor_offsets(
    district_size: int,
) -> tuple[tuple[int, int], ...]:
    base = (16, -district_size // 2)
    offsets = [
        base,
        (16, 16),
        (district_size + 16, -district_size // 2),
        (16, -(district_size + 16)),
        (-(district_size + 16), -district_size // 2),
    ]
    for radius in (48, 96, 144, 192):
        ring = [
            (delta_x, delta_y)
            for delta_x in range(-radius, radius + 1, 48)
            for delta_y in range(-radius, radius + 1, 48)
            if max(abs(delta_x), abs(delta_y)) == radius
        ]
        ring.sort(
            key=lambda value: (
                abs(value[0]) + abs(value[1]),
                value[1],
                value[0],
            )
        )
        offsets.extend(
            (base[0] + delta_x, base[1] + delta_y) for delta_x, delta_y in ring
        )
    return tuple(dict.fromkeys(offsets))


def compact_failure_scope(
    message: str,
    endpoint_items: set[str],
) -> str:
    normalized = message.lower()
    if any(
        marker in normalized
        for marker in (
            "power anchor",
            "power coverage",
            "electric pole",
            "pole chain",
        )
    ):
        return "power"
    if any(
        marker in normalized
        for marker in (
            "live blocker",
            "site blocker",
            "construction bounds",
            "footprint",
        )
    ):
        return "site"
    if "endpoint" in normalized or any(
        f"bus-{safe_id(item)}-" in normalized for item in endpoint_items
    ):
        return "endpoint"
    return "internal"


def core_origin_within_bounds(
    origin: Position,
    district_size: int,
    raw_bounds: object,
) -> bool:
    if not isinstance(raw_bounds, dict):
        return True
    try:
        left = float(raw_bounds.get("left_top_x", raw_bounds.get("left")))
        top = float(raw_bounds.get("left_top_y", raw_bounds.get("top")))
        right = float(
            raw_bounds.get(
                "right_bottom_x",
                raw_bounds.get("right"),
            )
        )
        bottom = float(
            raw_bounds.get(
                "right_bottom_y",
                raw_bounds.get("bottom"),
            )
        )
    except (TypeError, ValueError):
        return True
    return (
        origin.x >= left
        and origin.y >= top
        and origin.x + district_size <= right
        and origin.y + district_size <= bottom
    )


def inserter_capacity_per_minute(name: str) -> float:
    return {
        "inserter": 45.0,
        "long-handed-inserter": 60.0,
        "fast-inserter": 120.0,
        "bulk-inserter": 240.0,
    }.get(name, 45.0)


def entity_item(catalog: PrototypeCatalog, name: str) -> str:
    entity = catalog.entities.get(name)
    return entity.item if entity is not None and entity.item else name


def endpoint_coordinate_phase(
    endpoints: tuple[InputEndpoint, ...],
    allocations: tuple[InputAllocation, ...],
) -> Position:
    allocated = {
        value.endpoint_id
        for value in allocations
        if value.allocated_rate_per_minute > 0
    }
    phases = {
        (
            round(endpoint.position.x - math.floor(endpoint.position.x), 6),
            round(endpoint.position.y - math.floor(endpoint.position.y), 6),
        )
        for endpoint in endpoints
        if endpoint.id in allocated
    }
    if len(phases) > 1:
        raise CompactLayoutError(
            "registered input endpoints use incompatible tile phases"
        )
    phase = next(iter(phases), (0.0, 0.0))
    return Position(phase[0], phase[1])


def route_endpoint_merge(
    route_id: str,
    source: BlueprintPort,
    primary_route: BlueprintIR,
    blocked: set[tuple[int, int]],
    allow_underground: bool,
    tunnel_occupancy: set[tuple[int, int, int]],
    endpoint_occupancy: set[tuple[int, int, int]],
    capability_fingerprint: str,
    strict_source_facing: bool = True,
) -> tuple[BlueprintIR, str]:
    candidates: list[tuple[BlueprintEntity, tuple[int, int]]] = []
    for entity in primary_route.entities:
        vector = direction_vector(entity.direction)
        for side in ((-vector[1], vector[0]), (vector[1], -vector[0])):
            candidates.append((entity, side))
    candidates.sort(
        key=lambda value: (
            value[0].position.y,
            value[0].position.x,
            value[1][1],
            value[1][0],
            value[0].id,
        )
    )
    errors: list[str] = []
    for main, side in candidates:
        target_position = Position(
            main.position.x + side[0],
            main.position.y + side[1],
        )
        if position_tile(target_position) in blocked:
            continue
        try:
            return (
                emit_port_connection(
                    route_id,
                    source,
                    BlueprintPort(
                        f"{route_id}:merge",
                        "item",
                        "input",
                        target_position,
                        vector_direction(side),
                        900,
                        source.material_name,
                    ),
                    entity_name="transport-belt",
                    entity_type="transport-belt",
                    item_name="transport-belt",
                    blocked_tiles=blocked,
                    allow_underground=allow_underground,
                    tunnel_occupancy=tunnel_occupancy,
                    endpoint_occupancy=endpoint_occupancy,
                    strict_source_facing=strict_source_facing,
                    capability_fingerprint=capability_fingerprint,
                ),
                main.id,
            )
        except GeometryTemplateError as exc:
            errors.append(str(exc))
    raise CompactLayoutError(
        f"could not merge endpoint route {route_id}: " + "; ".join(errors[-3:])
    )


def register_underground_occupancy(
    entities: Iterable[BlueprintEntity],
    tunnel_occupancy: set[tuple[int, int, int]],
    endpoint_occupancy: set[tuple[int, int, int]],
) -> None:
    routes: dict[str, list[BlueprintEntity]] = defaultdict(list)
    for entity in entities:
        route_id = str(entity.metadata.get("flow_id", ""))
        if entity.name == "underground-belt" and route_id:
            routes[route_id].append(entity)
    for route_id, values in sorted(routes.items()):
        ordered = sorted(
            values,
            key=lambda value: (
                int(value.metadata.get("route_index", 0)),
                value.id,
            ),
        )
        for entrance, exit_entity in zip(ordered, ordered[1:], strict=False):
            if (
                entrance.belt_to_ground_type != "input"
                or exit_entity.belt_to_ground_type != "output"
            ):
                continue
            entrance_tile = position_tile(entrance.position)
            exit_tile = position_tile(exit_entity.position)
            if entrance_tile[0] != exit_tile[0] and entrance_tile[1] != exit_tile[1]:
                raise CompactLayoutError(
                    f"underground route {route_id} has diagonal endpoints"
                )
            axis = 0 if entrance_tile[1] == exit_tile[1] else 1
            minimum = min(entrance_tile[axis], exit_tile[axis])
            maximum = max(entrance_tile[axis], exit_tile[axis])
            fixed = entrance_tile[1 - axis]
            occupied = {
                (
                    value if axis == 0 else fixed,
                    fixed if axis == 0 else value,
                    axis,
                )
                for value in range(minimum, maximum + 1)
            }
            conflict = occupied & tunnel_occupancy
            if conflict:
                tile = min(conflict)
                raise CompactLayoutError(
                    f"underground route {route_id} overlaps another "
                    f"same-axis tunnel at {tile[0]},{tile[1]}"
                )
            tunnel_occupancy.update(occupied)
            endpoint_occupancy.update(
                {
                    (*entrance_tile, axis),
                    (*exit_tile, axis),
                }
            )
