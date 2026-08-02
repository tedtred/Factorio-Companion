from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from factorio_companion.contracts.models.technology import (
    TechnologySpec,
)
from factorio_companion.contracts.models.mission import (
    MissionStage,
)


def construction_stage(
    mission_id: str,
    sequence: int,
    label: str,
    objective: str,
    domain: str,
    *,
    target_item: str = "",
    target_rate: float = 0.0,
) -> MissionStage:
    return MissionStage(
        id=f"stage-{sequence:03d}-{label}",
        mission_id=mission_id,
        sequence=sequence,
        kind="construction",
        objective=objective,
        verification={
            "domain": domain,
            "target_item": target_item,
            "target_rate_per_minute": float(target_rate),
        },
    )



def rocket_campaign_stages(
    mission_id: str,
    technologies: Iterable[TechnologySpec],
) -> tuple[MissionStage, ...]:
    technology_names = {technology.name for technology in technologies}
    stages: list[MissionStage] = []
    previous = ""

    def add(stage: MissionStage) -> None:
        nonlocal previous
        bound = replace(
            stage,
            dependencies=(previous,) if previous else (),
        )
        stages.append(bound)
        previous = bound.id

    add(
        construction_stage(
            mission_id,
            10,
            "survey",
            "Discover bounded iron, copper, coal, stone, crude oil, and water sources.",
            "resource-discovery",
        )
    )
    add(
        construction_stage(
            mission_id,
            20,
            "power",
            "Establish verified starter power with expansion headroom.",
            "power",
        )
    )
    mining_stage = construction_stage(
        mission_id,
        30,
        "mining",
        "Mine iron, copper, coal, and stone into registered production buffers.",
        "mining",
    )
    add(
        replace(
            mining_stage,
            verification={
                **mining_stage.verification,
                "output_rates": {
                    "iron-ore": 720.0,
                    "copper-ore": 240.0,
                    "coal": 120.0,
                    "stone": 60.0,
                },
            },
        )
    )
    smelting_stage = construction_stage(
        mission_id,
        35,
        "smelting",
        "Smelt iron and copper ore into registered plate buffers.",
        "smelting",
    )
    add(
        replace(
            smelting_stage,
            verification={
                **smelting_stage.verification,
                "output_rates": {
                    "iron-plate": 720.0,
                    "copper-plate": 240.0,
                },
            },
        )
    )
    for sequence, item, rate, objective in (
        (
            36,
            "transport-belt",
            120.0,
            "Replenish transport belts into registered worker supply.",
        ),
        (
            37,
            "inserter",
            60.0,
            "Replenish inserters into registered worker supply.",
        ),
    ):
        supply_stage = construction_stage(
            mission_id,
            sequence,
            f"{item}-supply",
            objective,
            "solid-assembly",
            target_item=item,
            target_rate=rate,
        )
        add(
            replace(
                supply_stage,
                verification={
                    **supply_stage.verification,
                    "register_supply": True,
                    **(
                        {"minimum_supply_count": 4000}
                        if item == "transport-belt"
                        else {}
                    ),
                },
            )
        )
    furnace_supply = construction_stage(
        mission_id,
        39,
        "stone-furnace-supply",
        "Replenish stone furnaces into registered worker supply.",
        "solid-assembly",
        target_item="stone-furnace",
        target_rate=12.0,
    )
    add(
        replace(
            furnace_supply,
            verification={
                **furnace_supply.verification,
                "register_supply": True,
                "batch_production": True,
                "minimum_supply_count": 220,
            },
        )
    )
    add(
        construction_stage(
            mission_id,
            40,
            "automation-science",
            "Produce 60 automation science packs per minute and feed labs.",
            "solid-assembly",
            target_item="automation-science-pack",
            target_rate=60,
        )
    )
    lab_supply = construction_stage(
        mission_id,
        44,
        "lab-supply",
        "Replenish labs into registered worker supply.",
        "solid-assembly",
        target_item="lab",
        target_rate=6.0,
    )
    add(
        replace(
            lab_supply,
            verification={
                **lab_supply.verification,
                "register_supply": True,
                "batch_production": True,
            },
        )
    )
    science_items = ["automation-science-pack"]
    add(
        replace(
            construction_stage(
                mission_id,
                45,
                "automation-science-labs",
                "Feed automation science into a powered research lab bank.",
                "science-labs",
            ),
            verification={
                "domain": "science-labs",
                "science_items": tuple(science_items),
            },
        )
    )

    science_targets = (
        ("logistic-science-pack", 50),
        ("chemical-science-pack", 70),
        ("production-science-pack", 90),
        ("utility-science-pack", 110),
    )
    for technology_name, sequence in science_targets:
        if technology_name not in technology_names:
            continue
        if technology_name == "chemical-science-pack":
            add(
                MissionStage(
                    id="stage-070-research-oil-gathering",
                    mission_id=mission_id,
                    sequence=sequence,
                    kind="research",
                    objective="Research the legal path to oil gathering.",
                    required_capabilities=("oil-gathering",),
                )
            )
            oil_bootstrap_smelting = construction_stage(
                mission_id,
                sequence + 1,
                "oil-bootstrap-steel",
                (
                    "Produce registered steel plates for the first "
                    "pumpjack and oil-machinery bootstrap."
                ),
                "smelting",
            )
            add(
                replace(
                    oil_bootstrap_smelting,
                    verification={
                        **oil_bootstrap_smelting.verification,
                        "output_rates": {
                            "steel-plate": 30.0,
                        },
                    },
                )
            )
            pumpjack_supply = construction_stage(
                mission_id,
                sequence + 2,
                "pumpjack-supply",
                (
                    "Manufacture pumpjacks into registered worker supply "
                    "before satisfying the oil-processing trigger."
                ),
                "solid-assembly",
                target_item="pumpjack",
                target_rate=3.0,
            )
            add(
                replace(
                    pumpjack_supply,
                    verification={
                        **pumpjack_supply.verification,
                        "register_supply": True,
                        "batch_production": True,
                    },
                )
            )
            add(
                replace(
                    construction_stage(
                        mission_id,
                        sequence + 3,
                        "trigger-oil-processing",
                        (
                            "Pump the surveyed crude-oil well to satisfy "
                            "the oil-processing research trigger."
                        ),
                        "research-trigger",
                    ),
                    verification={
                        "domain": "research-trigger",
                        "technology": "oil-processing",
                        "trigger": {
                            "type": "mine-entity",
                            "entity": "crude-oil",
                        },
                    },
                )
            )
            add(
                MissionStage(
                    id="stage-074-research-chemical-science-pack",
                    mission_id=mission_id,
                    sequence=sequence + 4,
                    kind="research",
                    objective=(
                        "Research the remaining legal path to "
                        "chemical-science-pack."
                    ),
                    required_capabilities=(technology_name,),
                )
            )
            assembler_supply = construction_stage(
                mission_id,
                sequence + 4,
                "assembling-machine-2-supply",
                (
                    "Manufacture assembling machine 2 units into "
                    "registered worker supply before the campaign "
                    "capacity build."
                ),
                "solid-assembly",
                target_item="assembling-machine-2",
                target_rate=6.0,
            )
            add(
                replace(
                    assembler_supply,
                    verification={
                        **assembler_supply.verification,
                        "register_supply": True,
                        "batch_production": True,
                    },
                )
            )
        else:
            add(
                MissionStage(
                    id=f"stage-{sequence:03d}-research-{technology_name}",
                    mission_id=mission_id,
                    sequence=sequence,
                    kind="research",
                    objective=f"Research the legal path to {technology_name}.",
                    required_capabilities=(technology_name,),
                )
            )
        if technology_name == "logistic-science-pack":
            drill_supply = construction_stage(
                mission_id,
                sequence + 1,
                "electric-mining-drill-supply",
                (
                    "Manufacture electric mining drills into registered "
                    "worker supply for the capacity expansion."
                ),
                "solid-assembly",
                target_item="electric-mining-drill",
                target_rate=30.0,
            )
            expanded_mining = construction_stage(
                mission_id,
                sequence + 2,
                "capacity-mining",
                (
                    "Expand bounded ore extraction for the science and "
                    "rocket-component campaign."
                ),
                "mining",
            )
            add(
                replace(
                    expanded_mining,
                    verification={
                        **expanded_mining.verification,
                        "output_rates": {
                            "iron-ore": 2700.0,
                            "copper-ore": 1080.0,
                            "coal": 600.0,
                            "stone": 300.0,
                        },
                    },
                )
            )
            expanded_plates = construction_stage(
                mission_id,
                sequence + 6,
                "capacity-smelting",
                "Expand registered iron-plate and copper-plate capacity.",
                "smelting",
            )
            add(
                replace(
                    expanded_plates,
                    verification={
                        **expanded_plates.verification,
                        "output_rates": {
                            "iron-plate": 2700.0,
                            "copper-plate": 900.0,
                        },
                    },
                )
            )
            add(
                replace(
                    drill_supply,
                    verification={
                        **drill_supply.verification,
                        "register_supply": True,
                        "batch_production": True,
                        "minimum_supply_count": 700,
                    },
                )
            )
            for offset, item, rate, objective in (
                (
                    3,
                    "underground-belt",
                    60.0,
                    (
                        "Replenish underground belts into registered "
                        "worker supply."
                    ),
                ),
                (
                    4,
                    "long-handed-inserter",
                    30.0,
                    (
                        "Replenish long-handed inserters into registered "
                        "worker supply."
                    ),
                ),
            ):
                logistics_supply = construction_stage(
                    mission_id,
                    sequence + offset,
                    f"{item}-supply",
                    objective,
                    "solid-assembly",
                    target_item=item,
                    target_rate=rate,
                )
                add(
                    replace(
                        logistics_supply,
                        verification={
                            **logistics_supply.verification,
                            "register_supply": True,
                            "batch_production": True,
                        },
                    )
                )
            belt_resupply = construction_stage(
                mission_id,
                sequence + 5,
                "transport-belt-resupply",
                (
                    "Restock transport belts for the capacity smelting and "
                    "logistic-science districts."
                ),
                "solid-assembly",
                target_item="transport-belt",
                target_rate=300.0,
            )
            add(
                replace(
                    belt_resupply,
                    verification={
                        **belt_resupply.verification,
                        "register_supply": True,
                        "batch_production": True,
                        "minimum_supply_count": 7000,
                    },
                )
            )
            rail_steel = construction_stage(
                mission_id,
                sequence + 7,
                "rail-bootstrap-steel",
                (
                    "Produce registered steel plates before manufacturing "
                    "the remote-station buffer chests."
                ),
                "smelting",
            )
            add(
                replace(
                    rail_steel,
                    verification={
                        **rail_steel.verification,
                        "output_rates": {
                            "steel-plate": 150.0,
                        },
                    },
                )
            )
            assembler_supply = construction_stage(
                mission_id,
                sequence + 7,
                "assembling-machine-1-supply",
                (
                    "Manufacture assembling machine 1 units into "
                    "registered worker supply."
                ),
                "solid-assembly",
                target_item="assembling-machine-1",
                target_rate=12.0,
            )
            add(
                replace(
                    assembler_supply,
                    verification={
                        **assembler_supply.verification,
                        "register_supply": True,
                        "batch_production": True,
                    },
                )
            )
            for offset, item, rate, minimum_count, objective in (
                (
                    8,
                    "steel-chest",
                    15.0,
                    500,
                    (
                        "Manufacture steel chests into registered worker "
                        "supply for the remote rail stations."
                    ),
                ),
                (
                    9,
                    "fast-inserter",
                    60.0,
                    600,
                    (
                        "Manufacture fast inserters into registered worker "
                        "supply for the remote rail stations."
                    ),
                ),
            ):
                rail_supply = construction_stage(
                    mission_id,
                    sequence + offset,
                    f"{item}-rail-supply",
                    objective,
                    "solid-assembly",
                    target_item=item,
                    target_rate=rate,
                )
                add(
                    replace(
                        rail_supply,
                        verification={
                            **rail_supply.verification,
                            "register_supply": True,
                            "batch_production": True,
                            "minimum_supply_count": minimum_count,
                        },
                    )
                )
        if technology_name == "chemical-science-pack":
            advanced_smelting = construction_stage(
                mission_id,
                sequence + 5,
                "chemical-smelting",
                (
                    "Produce reusable steel plates and stone bricks for "
                    "engines and advanced machines."
                ),
                "smelting",
            )
            campaign_plates = construction_stage(
                mission_id,
                sequence + 6,
                "campaign-plate-capacity",
                (
                    "Add the remaining bounded iron-plate and copper-plate "
                    "capacity required by the campaign."
                ),
                "smelting",
            )
            add(
                replace(
                    campaign_plates,
                    verification={
                        **campaign_plates.verification,
                        "output_rates": {
                            "iron-plate": 600.0,
                            "copper-plate": 480.0,
                        },
                    },
                )
            )
            add(
                replace(
                    advanced_smelting,
                    verification={
                        **advanced_smelting.verification,
                        "output_rates": {
                            "steel-plate": 75.0,
                            "stone-brick": 60.0,
                        },
                    },
                )
            )
            add(
                construction_stage(
                    mission_id,
                    sequence + 7,
                    "electronic-circuit",
                    (
                        "Produce 300 electronic circuits per minute as a "
                        "shared registered campaign input."
                    ),
                    "solid-assembly",
                    target_item="electronic-circuit",
                    target_rate=300,
                )
            )
            for offset, item, rate, objective in (
                (
                    8,
                    "medium-electric-pole",
                    120.0,
                    (
                        "Replenish medium electric poles into registered "
                        "worker supply."
                    ),
                ),
                (
                    9,
                    "steel-chest",
                    30.0,
                    "Replenish steel chests into registered worker supply.",
                ),
                (
                    11,
                    "oil-refinery",
                    1.0,
                    "Replenish oil refineries into registered worker supply.",
                ),
                (
                    12,
                    "chemical-plant",
                    4.0,
                    "Replenish chemical plants into registered worker supply.",
                ),
                (
                    13,
                    "pipe",
                    120.0,
                    "Replenish pipes into registered worker supply.",
                ),
            ):
                machinery_supply = construction_stage(
                    mission_id,
                    sequence + offset,
                    f"{item}-supply",
                    objective,
                    "solid-assembly",
                    target_item=item,
                    target_rate=rate,
                )
                add(
                    replace(
                        machinery_supply,
                        verification={
                            **machinery_supply.verification,
                            "register_supply": True,
                            "batch_production": True,
                        },
                    )
                )
            add(
                construction_stage(
                    mission_id,
                    sequence + 15,
                    "engine-unit",
                    (
                        "Produce 30 engine units per minute for chemical "
                        "science and electric engines."
                    ),
                    "solid-assembly",
                    target_item="engine-unit",
                    target_rate=30,
                )
            )
            precursor_stage = construction_stage(
                mission_id,
                sequence + 16,
                "chemical-precursors",
                (
                    "Produce 180 plastic bars and 30 sulfur per minute from "
                    "surveyed oil, water, and registered coal."
                ),
                "fluids-chemistry",
            )
            add(
                replace(
                    precursor_stage,
                    verification={
                        **precursor_stage.verification,
                        "output_rates": {
                            "plastic-bar": 180.0,
                            "sulfur": 30.0,
                        },
                    },
                )
            )
            add(
                construction_stage(
                    mission_id,
                    sequence + 17,
                    "advanced-circuit",
                    (
                        "Produce 60 advanced circuits per minute from "
                        "registered plastic, copper, and electronic circuits."
                    ),
                    "solid-assembly",
                    target_item="advanced-circuit",
                    target_rate=60,
                )
            )
            add(
                construction_stage(
                    mission_id,
                    sequence + 18,
                    technology_name,
                    (
                        "Produce 15 chemical science packs per minute from "
                        "currently registered solid and chemistry inputs."
                    ),
                    "solid-assembly",
                    target_item=technology_name,
                    target_rate=15,
                )
            )
        elif technology_name == "utility-science-pack":
            sulfuric_stage = construction_stage(
                mission_id,
                sequence + 1,
                "sulfuric-electronics",
                (
                    "Produce processing units and batteries from live oil, "
                    "water, and registered circuit inputs."
                ),
                "sulfuric-electronics",
            )
            add(
                replace(
                    sulfuric_stage,
                    verification={
                        **sulfuric_stage.verification,
                        "output_rates": {
                            "processing-unit": 20.0,
                            "battery": 8.0,
                        },
                        "fluid_output_rates": {
                            "sulfuric-acid": 4500.0,
                        },
                    },
                )
            )
            advanced_oil_stage = construction_stage(
                mission_id,
                sequence + 2,
                "advanced-oil-components",
                (
                    "Use advanced oil processing to produce electric "
                    "engines and a registered solid-fuel reserve."
                ),
                "advanced-oil-components",
            )
            add(
                replace(
                    advanced_oil_stage,
                    verification={
                        **advanced_oil_stage.verification,
                        "output_rates": {
                            "electric-engine-unit": 12.0,
                            "solid-fuel": 60.0,
                        },
                    },
                )
            )
            add(
                construction_stage(
                    mission_id,
                    sequence + 3,
                    "low-density-structure",
                    "Produce 15 low-density structures per minute.",
                    "solid-assembly",
                    target_item="low-density-structure",
                    target_rate=15,
                )
            )
            add(
                construction_stage(
                    mission_id,
                    sequence + 4,
                    "flying-robot-frame",
                    "Produce three flying robot frames per minute.",
                    "solid-assembly",
                    target_item="flying-robot-frame",
                    target_rate=3,
                )
            )
            add(
                construction_stage(
                    mission_id,
                    sequence + 10,
                    technology_name,
                    (
                        "Produce three utility science packs per minute "
                        "and feed labs."
                    ),
                    "advanced-assembly",
                    target_item=technology_name,
                    target_rate=3,
                )
            )
        else:
            domain = (
                "solid-assembly"
                if technology_name == "logistic-science-pack"
                else "advanced-assembly"
            )
            if technology_name == "production-science-pack":
                for offset, item, rate, objective in (
                    (
                        1,
                        "offshore-pump",
                        3.0,
                        (
                            "Replenish offshore pumps into registered "
                            "worker supply."
                        ),
                    ),
                    (
                        2,
                        "pipe-to-ground",
                        30.0,
                        (
                            "Replenish underground pipes into registered "
                            "worker supply."
                        ),
                    ),
                ):
                    fluid_supply = construction_stage(
                        mission_id,
                        sequence + offset,
                        f"{item}-supply",
                        objective,
                        "solid-assembly",
                        target_item=item,
                        target_rate=rate,
                    )
                    add(
                        replace(
                            fluid_supply,
                            verification={
                                **fluid_supply.verification,
                                "register_supply": True,
                                "batch_production": True,
                            },
                        )
                    )
                advanced_smelting = construction_stage(
                    mission_id,
                    sequence + 5,
                    "advanced-smelting",
                    (
                        "Produce 45 steel plates and 20 stone bricks per "
                        "minute for production science."
                    ),
                    "smelting",
                )
                add(
                    replace(
                        advanced_smelting,
                        verification={
                            **advanced_smelting.verification,
                            "output_rates": {
                                "steel-plate": 45.0,
                                "stone-brick": 20.0,
                            },
                        },
                    )
                )
                for offset, item, rate, objective in (
                    (
                        6,
                        "rail",
                        45.0,
                        "Produce 45 rails per minute for production science.",
                    ),
                    (
                        7,
                        "electric-furnace",
                        2.0,
                        "Produce two electric furnaces per minute.",
                    ),
                    (
                        8,
                        "productivity-module",
                        2.0,
                        "Produce two productivity modules per minute.",
                    ),
                ):
                    add(
                        construction_stage(
                            mission_id,
                            sequence + offset,
                            item,
                            objective,
                            "solid-assembly",
                            target_item=item,
                            target_rate=rate,
                        )
                    )
            target_rate = (
                4.0
                if technology_name == "production-science-pack"
                else 3.0
                if technology_name == "utility-science-pack"
                else 60.0
            )
            add(
                construction_stage(
                    mission_id,
                    sequence + 10,
                    technology_name,
                    (
                        f"Produce {target_rate:g} {technology_name} per "
                        "minute and feed labs."
                    ),
                    domain,
                    target_item=technology_name,
                    target_rate=target_rate,
                )
            )
        science_items.append(technology_name)
        lab_sequence = (
            sequence + 19
            if technology_name == "chemical-science-pack"
            else sequence + 15
        )
        add(
            replace(
                construction_stage(
                    mission_id,
                    lab_sequence,
                    f"{technology_name}-labs",
                    (
                        "Feed all currently required science packs into a "
                        "powered research lab bank."
                    ),
                    "science-labs",
                ),
                verification={
                    "domain": "science-labs",
                    "science_items": tuple(science_items),
                },
            )
        )
        if (
            technology_name == "logistic-science-pack"
            and "electric-energy-distribution-1" in technology_names
        ):
            add(
                MissionStage(
                    id="stage-068-research-electric-distribution",
                    mission_id=mission_id,
                    sequence=68,
                    kind="research",
                    objective=(
                        "Research medium-pole distribution for campaign "
                        "construction replenishment."
                    ),
                    required_capabilities=(
                        "electric-energy-distribution-1",
                    ),
                )
            )

    if "rocket-silo" in technology_names:
        add(
            MissionStage(
                id="stage-130-research-rocket-silo",
                mission_id=mission_id,
                sequence=130,
                kind="research",
                objective="Research the legal prerequisite closure for rocket-silo.",
                required_capabilities=("rocket-silo",),
            )
        )
    concrete_stage = construction_stage(
        mission_id,
        132,
        "concrete",
        "Produce 60 concrete per minute from registered ore, brick, and water.",
        "water-fed-assembly",
    )
    add(
        replace(
            concrete_stage,
            verification={
                **concrete_stage.verification,
                "output_rates": {"concrete": 60.0},
            },
        )
    )
    rocket_fuel_stage = construction_stage(
        mission_id,
        134,
        "rocket-fuel",
        "Produce ten rocket fuel per minute from advanced oil processing.",
        "rocket-propellant",
    )
    add(
        replace(
            rocket_fuel_stage,
            verification={
                **rocket_fuel_stage.verification,
                "output_rates": {"rocket-fuel": 10.0},
            },
        )
    )
    add(
        construction_stage(
            mission_id,
            136,
            "rocket-silo-item",
            "Manufacture one rocket silo at a sustained 0.02 per minute.",
            "solid-assembly",
            target_item="rocket-silo",
            target_rate=0.02,
        )
    )
    add(
        construction_stage(
            mission_id,
            140,
            "rocket-silo",
            "Construct and supply one rocket silo.",
            "rocket-construction",
        )
    )
    add(
        construction_stage(
            mission_id,
            150,
            "rocket-launch",
            "Launch one rocket and verify the launch statistic.",
            "rocket-launch",
        )
    )
    return tuple(stages)

