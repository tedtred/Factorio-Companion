from __future__ import annotations

from factorio_companion.contracts.models.planning import FluidAllocation
from factorio_companion.contracts.models.world import FluidEndpoint


def allocate_fluid_endpoints(
    endpoints: tuple[FluidEndpoint, ...],
    requirements: dict[str, float],
) -> tuple[FluidAllocation, ...]:
    allocations: list[FluidAllocation] = []
    missing: list[str] = []
    for fluid, required in sorted(requirements.items()):
        remaining = required
        matching = [endpoint for endpoint in endpoints if endpoint.fluid == fluid]
        for endpoint in matching:
            usable = endpoint.available_rate
            allocated = min(usable, max(0.0, remaining))
            allocations.append(
                FluidAllocation(
                    endpoint.id,
                    fluid,
                    endpoint.rate_per_minute,
                    usable,
                    allocated,
                    endpoint.minimum_temperature,
                    endpoint.maximum_temperature,
                )
            )
            remaining -= allocated
        if remaining > 1e-6:
            declared = sum(endpoint.rate_per_minute for endpoint in matching)
            usable = sum(endpoint.available_rate for endpoint in matching)
            missing.append(
                f"{fluid}: required {required:g}, declared {declared:g}, "
                f"usable {usable:g}, missing {remaining:g}/min"
            )
    if missing:
        raise ValueError(
            "registered fluid endpoints are insufficient for " + "; ".join(missing)
        )
    return tuple(allocations)
