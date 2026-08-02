from __future__ import annotations

from collections import Counter
from typing import Any

from factorio_companion.bootstrap.inventory import inventory_preparation_plan
from factorio_companion.bootstrap.types import BootstrapSite, HandCraftProjection
from factorio_companion.contracts.models.mission import MissionState
from factorio_companion.contracts.models.planning import PlanRevision
from factorio_companion.planning.catalog import PrototypeCatalog


def bootstrap_worker_supply_targets(plan: PlanRevision) -> dict[str, int]:
    targets = Counter(
        {str(name): max(0, int(count)) for name, count in plan.required_items.items()}
    )
    for action in plan.actions:
        if (
            action.type != "transfer_inventory"
            or action.payload.get("source_kind") != "worker"
        ):
            continue
        targets.update(
            {
                str(name): max(0, int(count))
                for name, count in dict(action.payload.get("items") or {}).items()
            }
        )
    return {name: count for name, count in sorted(targets.items()) if count > 0}


def starter_plan(
    mission: MissionState,
    bootstrap_id: str,
    bootstrap_inventory: dict[str, int],
    site: BootstrapSite,
    site_context: dict[str, Any],
    catalog: PrototypeCatalog,
    power_plan: PlanRevision | None = None,
    *,
    world_profile_fingerprint: str,
    seed: int,
    depot_stock: dict[str, int] | None = None,
) -> tuple[PlanRevision, HandCraftProjection]:
    del depot_stock
    if power_plan is None:
        return inventory_preparation_plan(
            mission,
            bootstrap_id,
            bootstrap_inventory,
            site,
            site_context,
            catalog,
            stage_suffix="starter",
            plan_suffix="starter-trigger",
            targets={},
            forced_plate_output={"iron-plate": 50, "copper-plate": 10},
            build_temporary_furnaces=True,
            world_profile_fingerprint=world_profile_fingerprint,
            seed=seed,
            title="Physical burner bootstrap and technology triggers",
            summary=(
                "Hand-mine natural resources, build a temporary furnace bank, "
                "and physically produce the iron and copper plate technology "
                "triggers."
            ),
        )
    targets = Counter(bootstrap_worker_supply_targets(power_plan))
    return inventory_preparation_plan(
        mission,
        bootstrap_id,
        bootstrap_inventory,
        site,
        site_context,
        catalog,
        stage_suffix="starter",
        plan_suffix="starter",
        targets=dict(targets),
        build_temporary_furnaces=True,
        clear_plan=power_plan,
        world_profile_fingerprint=world_profile_fingerprint,
        seed=seed,
        title="Physical gathering and burner bootstrap",
        summary=(
            "Hand-mine natural resources, run temporary furnaces, and "
            "hand-craft the immutable steam/depot construction stock."
        ),
    )
