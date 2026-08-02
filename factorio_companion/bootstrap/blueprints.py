from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from factorio_companion.blueprint_ir import BlueprintEntity, BlueprintIR
from factorio_companion.bootstrap.geometry import tile
from factorio_companion.bootstrap.types import FreshBootstrapError
from factorio_companion.contracts.models.factory import LayoutContract
from factorio_companion.contracts.models.planning import PlanAction
from factorio_companion.geometry_templates import (
    GeometryTemplateRegistry,
    make_layout_contract,
)
from factorio_companion.models import Position
from factorio_companion.planning.catalog import PrototypeCatalog


def ir_from_build_actions(
    label: str,
    actions: Iterable[PlanAction],
    catalog: PrototypeCatalog,
    capability_fingerprint: str,
) -> BlueprintIR:
    entities: list[BlueprintEntity] = []
    for action in actions:
        if action.type != "build":
            continue
        name = str(action.payload.get("entity", ""))
        prototype = catalog.entities.get(name) or catalog.machines.get(name)
        if prototype is None:
            raise FreshBootstrapError(f"catalog has no build entity {name}")
        entities.append(
            BlueprintEntity(
                action.id,
                name,
                Position.from_dict(action.payload.get("position")),
                int(action.payload.get("direction", 0)),
                entity_type=str(
                    getattr(
                        prototype,
                        "type",
                        getattr(prototype, "entity_type", ""),
                    )
                ),
                width=int(getattr(prototype, "width", 1)),
                height=int(getattr(prototype, "height", 1)),
                metadata={
                    "item": str(getattr(prototype, "item", name)),
                    "template_role": str(action.payload.get("template_role", "")),
                },
            )
        )
    result = BlueprintIR(
        label,
        entities=tuple(entities),
        capability_fingerprint=capability_fingerprint,
    )
    result.validate(catalog).require()
    return result


def combine_ir(
    label: str,
    values: Iterable[BlueprintIR],
    *,
    extra_entities: tuple[BlueprintEntity, ...] = (),
    capability_fingerprint: str = "",
) -> BlueprintIR:
    irs = tuple(values)
    return BlueprintIR(
        label,
        entities=(
            *extra_entities,
            *(entity for value in irs for entity in value.entities),
        ),
        tiles=tuple(tile_value for value in irs for tile_value in value.tiles),
        wires=tuple(wire for value in irs for wire in value.wires),
        ports=tuple(port for value in irs for port in value.ports),
        capability_fingerprint=capability_fingerprint,
    )


def trim_route_endpoint_overlaps(
    route: BlueprintIR,
    endpoint_entities: Iterable[BlueprintEntity],
) -> BlueprintIR:
    endpoints = tuple(endpoint_entities)
    entities = tuple(
        segment
        for segment in route.entities
        if not any(
            tile(segment.position) == tile(endpoint.position) for endpoint in endpoints
        )
    )
    if not entities:
        raise FreshBootstrapError(
            f"{route.label} has no exposed segment between its endpoints"
        )
    return replace(route, entities=entities)


def empty_layout_contract(
    capability_fingerprint: str,
    world_profile_fingerprint: str,
    seed: int,
    *,
    label: str,
) -> LayoutContract:
    ir = BlueprintIR(label, capability_fingerprint=capability_fingerprint)
    registry = GeometryTemplateRegistry.load_default()
    return make_layout_contract(
        ir,
        registry,
        (),
        capability_fingerprint=capability_fingerprint,
        world_profile_fingerprint=world_profile_fingerprint,
        site_context={},
        seed=seed,
    )
