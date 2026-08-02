from __future__ import annotations

from collections import Counter
from typing import Any

from factorio_companion.contracts.models.mission import MissionStage, MissionState
from factorio_companion.contracts.models.technology import CapabilitySnapshot
from factorio_companion.contracts.models.topology import PlanSketch
from factorio_companion.contracts.models.world import FluidEndpoint, InputEndpoint
from factorio_companion.models import Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog


def mining_resource_samples(
    snapshot: WorldSnapshot,
    sketch: PlanSketch,
) -> dict[str, list[dict[str, Any]]]:
    context = snapshot.site_context or {}
    raw_samples = {
        str(name): [dict(value) for value in values]
        for name, values in (context.get("resource_samples_by_name") or {}).items()
    }
    preferred_ids = {
        str(value)
        for value in sketch.strategy_preferences.get(
            "preferred_resource_patch_ids",
            (),
        )
        if str(value)
    }
    if not preferred_ids:
        return raw_samples
    bounds_by_resource: dict[
        str,
        list[tuple[float, float, float, float]],
    ] = {}
    for resource, patches in (context.get("resource_patches_by_name") or {}).items():
        for patch in patches:
            if str(patch.get("id", "")) not in preferred_ids:
                continue
            bounds = dict(patch.get("bounding_box") or {})
            left = bounds.get("left_top_x", bounds.get("left"))
            top = bounds.get("left_top_y", bounds.get("top"))
            right = bounds.get("right_bottom_x", bounds.get("right"))
            bottom = bounds.get("right_bottom_y", bounds.get("bottom"))
            if None in {left, top, right, bottom}:
                continue
            bounds_by_resource.setdefault(str(resource), []).append(
                (
                    float(left),
                    float(top),
                    float(right),
                    float(bottom),
                )
            )
    return {
        resource: [
            sample
            for sample in samples
            for position in (Position.from_dict(sample.get("position")),)
            if any(
                left <= position.x <= right and top <= position.y <= bottom
                for left, top, right, bottom in bounds_by_resource.get(
                    resource,
                    (),
                )
            )
        ]
        for resource, samples in raw_samples.items()
    }


def mining_output_rates(stage: MissionStage) -> dict[str, float]:
    return {
        str(item): float(rate)
        for item, rate in (stage.verification.get("output_rates") or {}).items()
    }


def mining_build_rates(
    mission: MissionState,
    stage: MissionStage,
    snapshot: WorldSnapshot,
) -> dict[str, float]:
    targets = mining_output_rates(stage)
    existing: Counter[str] = Counter()
    for value in snapshot.input_endpoints:
        endpoint = (
            value
            if isinstance(value, InputEndpoint)
            else InputEndpoint.from_dict(value)
        )
        if (
            endpoint.item in targets
            and endpoint.force == mission.spec.force
            and endpoint.surface == "nauvis"
            and endpoint.owner_player == mission.spec.owner_player
            and endpoint.unit_number > 0
        ):
            existing[endpoint.item] += max(
                0.0,
                endpoint.rate_per_minute,
            )
    return {item: max(0.0, rate - existing[item]) for item, rate in targets.items()}


def mining_rate_per_drill(
    catalog: PrototypeCatalog,
    item: str,
    fallback_rate: float = 30.0,
) -> float:
    drill = catalog.entities.get("electric-mining-drill")
    mining_speed = (
        drill.mining_speed if drill is not None and drill.mining_speed > 0 else 0.5
    )
    resource = catalog.resources.get(item)
    if resource is None:
        return fallback_rate
    output = sum(
        product.amount * product.probability
        for product in resource.products
        if product.type == "item" and product.name == item
    )
    if output <= 0:
        output = 1.0
    return mining_speed / resource.mining_time * output * 60


def mining_output_per_action(
    catalog: PrototypeCatalog,
    item: str,
) -> float:
    resource = catalog.resources.get(item)
    if resource is None:
        return 1.0
    output = sum(
        product.amount * product.probability
        for product in resource.products
        if product.type == "item" and product.name == item
    )
    return output if output > 0 else 1.0


def mining_fluid_requirements(
    catalog: PrototypeCatalog,
    build_rates: dict[str, float],
) -> dict[str, float]:
    requirements: Counter[str] = Counter()
    for item, rate in sorted(build_rates.items()):
        resource = catalog.resources.get(item)
        if (
            resource is None
            or not resource.required_fluid
            or resource.fluid_amount <= 0
            or rate <= 0
        ):
            continue
        requirements[resource.required_fluid] += (
            rate * resource.fluid_amount / mining_output_per_action(catalog, item)
        )
    return dict(requirements)


def mining_fluid_endpoints(
    mission: MissionState,
    snapshot: WorldSnapshot,
) -> tuple[FluidEndpoint, ...]:
    endpoints = (
        value if isinstance(value, FluidEndpoint) else FluidEndpoint.from_dict(value)
        for value in snapshot.fluid_endpoints
    )
    return tuple(
        sorted(
            (
                endpoint
                for endpoint in endpoints
                if endpoint.force == mission.spec.force
                and endpoint.surface == "nauvis"
                and endpoint.owner_player == mission.spec.owner_player
                and endpoint.unit_number > 0
            ),
            key=lambda endpoint: (
                endpoint.fluid,
                endpoint.position.y,
                endpoint.position.x,
                endpoint.id,
            ),
        )
    )


def select_mining_chest(
    capabilities: CapabilitySnapshot,
    preferred: str = "",
) -> str:
    if preferred:
        return preferred if preferred in capabilities.entities else ""
    return next(
        (
            name
            for name in ("steel-chest", "iron-chest", "wooden-chest")
            if name in capabilities.entities
        ),
        "",
    )


def select_mining_pole(capabilities: CapabilitySnapshot) -> str:
    return next(
        (
            name
            for name in (
                "substation",
                "medium-electric-pole",
                "small-electric-pole",
            )
            if name in capabilities.entities
        ),
        "",
    )
