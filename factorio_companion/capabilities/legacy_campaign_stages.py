from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any

from factorio_companion.capabilities.rocket_campaign_phases import construction_stage
from factorio_companion.contracts.models.mission import MissionStage
from factorio_companion.contracts.models.technology import TechnologySpec

TARGET_RATE_STAGES = {
    "stage-036-transport-belt-supply": "transport-belt",
    "stage-037-inserter-supply": "inserter",
    "stage-077-electronic-circuit": "electronic-circuit",
    "stage-085-engine-unit": "engine-unit",
    "stage-087-advanced-circuit": "advanced-circuit",
    "stage-096-rail": "rail",
    "stage-097-electric-furnace": "electric-furnace",
    "stage-098-productivity-module": "productivity-module",
    "stage-113-low-density-structure": "low-density-structure",
    "stage-114-flying-robot-frame": "flying-robot-frame",
}

OUTPUT_RATE_STAGES = {
    "stage-052-capacity-mining": ("coal", "stone"),
    "stage-075-chemical-smelting": ("steel-plate", "stone-brick"),
    "stage-076-campaign-plate-capacity": ("iron-plate", "copper-plate"),
    "stage-086-chemical-precursors": ("plastic-bar", "sulfur"),
    "stage-111-sulfuric-electronics": ("processing-unit", "battery"),
    "stage-112-advanced-oil-components": ("electric-engine-unit",),
}

SCIENCE_PACKS = {
    "automation-science-pack",
    "logistic-science-pack",
    "chemical-science-pack",
    "production-science-pack",
    "utility-science-pack",
}


def build_legacy_campaign_stages(
    mission_id: str,
    military_mission_id: str,
    technologies: tuple[TechnologySpec, ...],
    research_order: tuple[str, ...],
    launches_for_research: int,
    profile_hash: str,
    catalog: Mapping[str, Any],
    science_demands: Mapping[str, float],
    rocket_stages: Iterable[MissionStage],
) -> tuple[MissionStage, ...]:
    stages: list[MissionStage] = []
    local_mining_targets = _local_mining_targets(science_demands)
    rail_inserted = False
    has_uranium = any(
        technology.name == "uranium-processing" for technology in technologies
    )
    for candidate in rocket_stages:
        stage = adapt_legacy_campaign_stage(
            candidate,
            science_demands,
            local_mining_targets,
            launches_for_research,
        )
        stages.append(stage)
        science_items = tuple(stage.verification.get("science_items", ()))
        if (
            not rail_inserted
            and str(stage.verification.get("domain", "")) == "science-labs"
            and "logistic-science-pack" in science_items
        ):
            stages.extend(
                remote_rail_campaign_stages(
                    mission_id,
                    science_demands,
                    local_mining_targets,
                )
            )
            rail_inserted = True
        if stage.id == "stage-125-utility-science-pack-labs" and has_uranium:
            stages.extend(uranium_campaign_stages(mission_id))
    stages.extend(
        catalog_campaign_finale(
            mission_id,
            military_mission_id,
            research_order,
            profile_hash,
            catalog,
        )
    )
    return chain_campaign_stages(stages)


def adapt_legacy_campaign_stage(
    stage: MissionStage,
    science_demands: Mapping[str, float],
    local_mining_targets: Mapping[str, float],
    launches_for_research: int,
) -> MissionStage:
    verification = dict(stage.verification)
    target_item = str(verification.get("target_item", ""))
    if stage.id == "stage-052-capacity-mining":
        verification["output_rates"] = dict(local_mining_targets)
        stage = replace(
            stage,
            objective=(
                "Use the certified local patches for compact base-load "
                "extraction before remote rail supply comes online."
            ),
            verification=verification,
        )
    if target_item in SCIENCE_PACKS:
        verification["target_rate_per_minute"] = 60.0
        if "output_rates" in verification:
            verification["output_rates"] = {target_item: 60.0}
        stage = replace(
            stage,
            objective=f"Produce and sustain 60 {target_item} per minute.",
            verification=verification,
        )
    demand_item = TARGET_RATE_STAGES.get(stage.id)
    if demand_item and demand_item in science_demands:
        demand_rate = science_demands[demand_item]
        verification["target_rate_per_minute"] = demand_rate
        stage = replace(
            stage,
            objective=(
                f"Produce {demand_rate:g} {demand_item} per minute "
                "for the sustained science campaign."
            ),
            verification=verification,
        )
    demand_outputs = OUTPUT_RATE_STAGES.get(stage.id, ())
    current_outputs = dict(verification.get("output_rates") or {})
    changed = False
    for item in demand_outputs:
        if item in science_demands:
            current_outputs[item] = science_demands[item]
            changed = True
    if changed:
        verification["output_rates"] = current_outputs
        stage = replace(
            stage,
            objective=(
                "Build the catalog-derived intermediate capacity required to "
                "sustain every pre-space science at 60 per minute."
            ),
            verification=verification,
        )
    if str(verification.get("domain", "")) == "rocket-launch":
        verification["minimum_launches"] = launches_for_research
        stage = replace(
            stage,
            objective=(
                f"Complete {launches_for_research} launch"
                f"{'es' if launches_for_research != 1 else ''} "
                "to reserve the exact space-science research bill."
            ),
            verification=verification,
        )
    return stage


def remote_rail_campaign_stages(
    mission_id: str,
    science_demands: Mapping[str, float],
    local_mining_targets: Mapping[str, float],
) -> tuple[MissionStage, ...]:
    rail_stage = construction_stage(
        mission_id,
        67,
        "remote-resource-rail",
        (
            "Build the right-hand two-track backbone and dedicated long-range "
            "iron and copper services."
        ),
        "rail-deliveries",
    )
    return (
        MissionStage(
            id="stage-066-research-railway",
            mission_id=mission_id,
            sequence=66,
            kind="research",
            objective=(
                "Research the legal prerequisite closure for railway logistics."
            ),
            required_capabilities=("automated-rail-transportation",),
        ),
        replace(
            rail_stage,
            verification={
                **rail_stage.verification,
                "output_rates": {
                    "iron-ore": max(
                        0.0,
                        science_demands.get(
                            "iron-ore",
                            local_mining_targets["iron-ore"] + 1800.0,
                        )
                        - local_mining_targets["iron-ore"],
                    ),
                    "copper-ore": max(
                        0.0,
                        science_demands.get(
                            "copper-ore",
                            local_mining_targets["copper-ore"] + 1200.0,
                        )
                        - local_mining_targets["copper-ore"],
                    ),
                },
                "rail_standard": "rhd-two-track-1-4-item-1-2-fluid-v1",
            },
        ),
    )


def uranium_campaign_stages(mission_id: str) -> tuple[MissionStage, ...]:
    bulk_supply = construction_stage(
        mission_id,
        127,
        "bulk-inserter-supply",
        (
            "Manufacture bulk inserters into registered worker supply for the "
            "compact uranium collector."
        ),
        "solid-assembly",
        target_item="bulk-inserter",
        target_rate=4.0,
    )
    centrifuge_supply = construction_stage(
        mission_id,
        127,
        "centrifuge-supply",
        (
            "Manufacture centrifuges into registered worker supply for isotope "
            "processing."
        ),
        "solid-assembly",
        target_item="centrifuge",
        target_rate=9.0,
    )
    uranium_mining = construction_stage(
        mission_id,
        128,
        "uranium-mining",
        "Mine 450 uranium ore per minute using the managed sulfuric-acid contract.",
        "mining",
    )
    uranium_processing = construction_stage(
        mission_id,
        129,
        "uranium-processing",
        (
            "Process registered uranium ore until managed isotope stock reaches "
            "the catalog targets."
        ),
        "uranium-processing",
    )
    return (
        MissionStage(
            id="stage-126-research-uranium-processing",
            mission_id=mission_id,
            sequence=126,
            kind="research",
            objective=(
                "Research the legal prerequisite closure for uranium processing "
                "and efficient extraction."
            ),
            required_capabilities=(
                "uranium-processing",
                "mining-productivity-3",
                "bulk-inserter",
            ),
        ),
        replace(
            bulk_supply,
            verification={
                **bulk_supply.verification,
                "register_supply": True,
                "batch_production": True,
            },
        ),
        replace(
            centrifuge_supply,
            verification={
                **centrifuge_supply.verification,
                "register_supply": True,
                "batch_production": True,
            },
        ),
        replace(
            uranium_mining,
            verification={
                **uranium_mining.verification,
                "output_rates": {"uranium-ore": 450.0},
            },
        ),
        replace(
            uranium_processing,
            verification={
                **uranium_processing.verification,
                "ore_rate_per_minute": 450.0,
                "stock_targets": {"uranium-235": 200, "uranium-238": 200},
            },
        ),
    )


def catalog_campaign_finale(
    mission_id: str,
    military_mission_id: str,
    research_order: tuple[str, ...],
    profile_hash: str,
    catalog: Mapping[str, Any],
) -> tuple[MissionStage, ...]:
    stages: list[MissionStage] = []
    if _catalog_requires_raw_fish(catalog):
        stages.append(
            MissionStage(
                id="stage-199-raw-fish-gathering",
                mission_id=mission_id,
                sequence=199,
                kind="construction",
                objective=(
                    "Gather one surveyed raw fish into an approved shore buffer "
                    "for the legacy spidertron recipe."
                ),
                verification={
                    "domain": "fish-gathering",
                    "target_item": "raw-fish",
                    "amount": 1,
                },
            )
        )
    stages.extend(
        (
            MissionStage(
                id="stage-200-research-finite-catalog",
                mission_id=mission_id,
                sequence=200,
                kind="research",
                objective=(
                    "Research the complete finite nonmilitary legacy technology "
                    "closure."
                ),
                required_capabilities=research_order,
            ),
            MissionStage(
                id="stage-210-catalog-production",
                mission_id=mission_id,
                sequence=210,
                kind="catalog",
                objective=(
                    "Run compact deterministic batch modules until every civilian "
                    "legacy catalog stock target is verified."
                ),
                verification={
                    "domain": "catalog-production",
                    "catalog_profile_hash": profile_hash,
                    "include_military": False,
                    "batch_production": True,
                },
            ),
            MissionStage(
                id="stage-220-linked-military",
                mission_id=mission_id,
                sequence=220,
                kind="linked_mission",
                objective=(
                    "Wait for the separately approved military research and "
                    "manufacturing mission."
                ),
                verification={"linked_mission_id": military_mission_id},
            ),
            construction_stage(
                mission_id,
                230,
                "final-proof-launch",
                "Launch one final proof rocket after catalog completion.",
                "rocket-launch",
            ),
        )
    )
    return tuple(stages)


def chain_campaign_stages(
    stages: Iterable[MissionStage],
) -> tuple[MissionStage, ...]:
    result: list[MissionStage] = []
    previous = ""
    for stage in stages:
        result.append(replace(stage, dependencies=(previous,) if previous else ()))
        previous = stage.id
    return tuple(result)


def _local_mining_targets(
    science_demands: Mapping[str, float],
) -> dict[str, float]:
    return {
        "iron-ore": min(science_demands.get("iron-ore", 3300.0), 3300.0),
        "copper-ore": min(science_demands.get("copper-ore", 2100.0), 2100.0),
        "coal": science_demands.get("coal", 650.0),
        "stone": science_demands.get("stone", 875.0),
    }


def _catalog_requires_raw_fish(catalog: Mapping[str, Any]) -> bool:
    return any(
        str(ingredient.get("name", "")) == "raw-fish"
        for recipe in catalog.get("recipes", [])
        for ingredient in recipe.get("ingredients", [])
    )
