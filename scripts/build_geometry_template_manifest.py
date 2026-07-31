from __future__ import annotations

# ruff: noqa: E402

import argparse
import hashlib
import json
import math
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.blueprint_ir import (
    DraftsmanBlueprintAdapter,
    BlueprintEntity,
    BlueprintIR,
    BlueprintPort,
    NativeBlueprintCodec,
)
from factorio_companion.copilot_models import GeometryTemplateSpec
from factorio_companion.models import Position


DEFAULT_OUTPUT = (
    ROOT
    / "factorio_companion"
    / "data"
    / "blueprints"
    / "manifest.json"
)


@dataclass(frozen=True)
class OwnedTemplate:
    id: str
    capability: str
    variant: str
    ir: BlueprintIR
    service_margin: int
    rotations: tuple[int, ...]
    throughput_per_minute: float
    requirements: dict[str, Any]
    parameters: dict[str, Any]


def entity(
    entity_id: str,
    name: str,
    x: float,
    y: float,
    *,
    direction: int = 0,
    entity_type: str = "",
    width: int = 1,
    height: int = 1,
    role: str = "",
) -> BlueprintEntity:
    metadata = {"template_role": role} if role else {}
    return BlueprintEntity(
        id=entity_id,
        name=name,
        position=Position(x, y),
        direction=direction,
        entity_type=entity_type,
        width=width,
        height=height,
        metadata=metadata,
    )


def belt_row(
    prefix: str,
    y: float,
    left: int,
    right: int,
    *,
    direction: int = 4,
    role: str,
) -> tuple[BlueprintEntity, ...]:
    return tuple(
        entity(
            f"{prefix}-{index:02d}",
            "transport-belt",
            float(x),
            y,
            direction=direction,
            entity_type="transport-belt",
            role=role,
        )
        for index, x in enumerate(range(left, right + 1), 1)
    )


def solid_one_input() -> OwnedTemplate:
    entities = (
        *belt_row(
            "input",
            -3,
            -4,
            4,
            role="input-belt-1",
        ),
        entity(
            "input-inserter",
            "inserter",
            0,
            -2,
            direction=0,
            entity_type="inserter",
            role="input-inserter-1",
        ),
        entity(
            "machine",
            "assembling-machine-1",
            0,
            0,
            entity_type="assembling-machine",
            width=3,
            height=3,
            role="machine",
        ),
        entity(
            "output-inserter",
            "inserter",
            0,
            2,
            direction=0,
            entity_type="inserter",
            role="output-inserter",
        ),
        *belt_row(
            "output",
            3,
            -1,
            4,
            role="output-belt",
        ),
        entity(
            "pole",
            "small-electric-pole",
            -3,
            1,
            entity_type="electric-pole",
            role="power",
        ),
    )
    return OwnedTemplate(
        id="solid-one-input-v1",
        capability="solid-machine-cell",
        variant="one-input",
        ir=BlueprintIR(
            "Factorio Companion solid one-input cell",
            entities=entities,
            ports=(
                BlueprintPort(
                    "input-1",
                    "item",
                    "input",
                    Position(-5, -3),
                    12,
                    900,
                ),
                BlueprintPort(
                    "output",
                    "item",
                    "output",
                    Position(5, 3),
                    4,
                    900,
                ),
                BlueprintPort(
                    "power",
                    "power",
                    "input",
                    Position(-3, 1),
                    12,
                    1,
                ),
            ),
        ),
        service_margin=1,
        rotations=(0, 1, 2, 3),
        throughput_per_minute=900,
        requirements={
            "ingredient_count": 1,
            "long_handed_inserter": False,
        },
        parameters={"machine_row_length": {"minimum": 1, "maximum": 8}},
    )


def solid_two_input() -> OwnedTemplate:
    entities = (
        *belt_row(
            "input-near",
            -3,
            -4,
            4,
            role="input-belt-1",
        ),
        *belt_row(
            "input-far",
            -4,
            -4,
            4,
            role="input-belt-2",
        ),
        entity(
            "input-inserter-near",
            "inserter",
            -1,
            -2,
            direction=0,
            entity_type="inserter",
            role="input-inserter-1",
        ),
        entity(
            "input-inserter-far",
            "long-handed-inserter",
            1,
            -2,
            direction=0,
            entity_type="inserter",
            role="input-inserter-2",
        ),
        entity(
            "machine",
            "assembling-machine-1",
            0,
            0,
            entity_type="assembling-machine",
            width=3,
            height=3,
            role="machine",
        ),
        entity(
            "output-inserter",
            "inserter",
            0,
            2,
            direction=0,
            entity_type="inserter",
            role="output-inserter",
        ),
        *belt_row(
            "output",
            3,
            -1,
            4,
            role="output-belt",
        ),
        entity(
            "pole",
            "small-electric-pole",
            -3,
            1,
            entity_type="electric-pole",
            role="power",
        ),
    )
    return OwnedTemplate(
        id="solid-two-input-v1",
        capability="solid-machine-cell",
        variant="two-input",
        ir=BlueprintIR(
            "Factorio Companion solid two-input cell",
            entities=entities,
            ports=(
                BlueprintPort(
                    "input-1",
                    "item",
                    "input",
                    Position(-5, -3),
                    12,
                    900,
                ),
                BlueprintPort(
                    "input-2",
                    "item",
                    "input",
                    Position(-5, -4),
                    12,
                    900,
                ),
                BlueprintPort(
                    "output",
                    "item",
                    "output",
                    Position(5, 3),
                    4,
                    900,
                ),
                BlueprintPort(
                    "power",
                    "power",
                    "input",
                    Position(-3, 1),
                    12,
                    1,
                ),
            ),
        ),
        service_margin=1,
        rotations=(0, 1, 2, 3),
        throughput_per_minute=900,
        requirements={
            "ingredient_count": 2,
            "long_handed_inserter": True,
        },
        parameters={"machine_row_length": {"minimum": 1, "maximum": 8}},
    )


def solid_three_input() -> OwnedTemplate:
    entities = (
        *belt_row(
            "input-near",
            -3,
            -4,
            4,
            role="input-belt-1",
        ),
        *belt_row(
            "input-far",
            -4,
            -4,
            4,
            role="input-belt-2",
        ),
        *belt_row(
            "input-south",
            3,
            -4,
            1,
            role="input-belt-3",
        ),
        entity(
            "input-inserter-near",
            "inserter",
            -1,
            -2,
            direction=0,
            entity_type="inserter",
            role="input-inserter-1",
        ),
        entity(
            "input-inserter-far",
            "long-handed-inserter",
            1,
            -2,
            direction=0,
            entity_type="inserter",
            role="input-inserter-2",
        ),
        entity(
            "input-inserter-south",
            "inserter",
            -1,
            2,
            direction=8,
            entity_type="inserter",
            role="input-inserter-3",
        ),
        entity(
            "machine",
            "assembling-machine-1",
            0,
            0,
            entity_type="assembling-machine",
            width=3,
            height=3,
            role="machine",
        ),
        entity(
            "output-inserter",
            "inserter",
            2,
            0,
            direction=12,
            entity_type="inserter",
            role="output-inserter",
        ),
        entity(
            "output-chest",
            "steel-chest",
            3,
            0,
            entity_type="container",
            role="output-buffer",
        ),
        entity(
            "pole",
            "small-electric-pole",
            3,
            2,
            entity_type="electric-pole",
            role="power",
        ),
    )
    return OwnedTemplate(
        id="solid-three-input-v1",
        capability="solid-machine-cell",
        variant="three-input",
        ir=BlueprintIR(
            "Factorio Companion solid three-input cell",
            entities=entities,
            ports=(
                BlueprintPort(
                    "input-1",
                    "item",
                    "input",
                    Position(-5, -3),
                    12,
                    900,
                ),
                BlueprintPort(
                    "input-2",
                    "item",
                    "input",
                    Position(-5, -4),
                    12,
                    900,
                ),
                BlueprintPort(
                    "input-3",
                    "item",
                    "input",
                    Position(-5, 3),
                    12,
                    900,
                ),
                BlueprintPort(
                    "output",
                    "item",
                    "output",
                    Position(3, 0),
                    4,
                    120,
                ),
                BlueprintPort(
                    "power",
                    "power",
                    "input",
                    Position(3, 2),
                    4,
                    1,
                ),
            ),
        ),
        service_margin=1,
        rotations=(0, 1, 2, 3),
        throughput_per_minute=120,
        requirements={
            "ingredient_count": 3,
            "long_handed_inserter": True,
        },
        parameters={"parallel_cells": {"minimum": 1, "maximum": 8}},
    )


def fluid_cell(two_inputs: bool) -> OwnedTemplate:
    entities = [
        entity(
            "machine",
            "chemical-plant",
            0,
            0,
            direction=0,
            entity_type="assembling-machine",
            width=3,
            height=3,
            role="machine",
        ),
        entity(
            "fluid-input-1-a",
            "pipe",
            -2,
            -1,
            entity_type="pipe",
            role="fluid-input-1",
        ),
        entity(
            "fluid-input-1-b",
            "pipe",
            -3,
            -1,
            entity_type="pipe",
            role="fluid-input-1",
        ),
        entity(
            "output-pipe-a",
            "pipe",
            2,
            1,
            entity_type="pipe",
            role="fluid-output",
        ),
        entity(
            "output-pipe-b",
            "pipe",
            3,
            1,
            entity_type="pipe",
            role="fluid-output",
        ),
        entity(
            "pole",
            "medium-electric-pole",
            0,
            3,
            entity_type="electric-pole",
            role="power",
        ),
    ]
    ports = [
        BlueprintPort(
            "fluid-input-1",
            "fluid",
            "input",
            Position(-4, -1),
            12,
            12000,
        ),
        BlueprintPort(
            "output",
            "fluid",
            "output",
            Position(4, 1),
            4,
            12000,
        ),
        BlueprintPort(
            "power",
            "power",
            "input",
            Position(0, 3),
            8,
            1,
        ),
    ]
    if two_inputs:
        entities.extend(
            (
                entity(
                    "fluid-input-2-a",
                    "pipe",
                    -2,
                    1,
                    entity_type="pipe",
                    role="fluid-input-2",
                ),
                entity(
                    "fluid-input-2-b",
                    "pipe",
                    -3,
                    1,
                    entity_type="pipe",
                    role="fluid-input-2",
                ),
            )
        )
        ports.insert(
            1,
            BlueprintPort(
                "fluid-input-2",
                "fluid",
                "input",
                Position(-4, 1),
                12,
                12000,
            ),
        )
    count = 2 if two_inputs else 1
    return OwnedTemplate(
        id=f"fluid-{count}-input-v1",
        capability="fluid-machine-cell",
        variant=f"{count}-fluid-input",
        ir=BlueprintIR(
            f"Factorio Companion fluid {count}-input cell",
            entities=tuple(entities),
            ports=tuple(ports),
        ),
        service_margin=1,
        rotations=(0, 1, 2, 3),
        throughput_per_minute=12000,
        requirements={
            "fluid_ingredient_count": count,
            "machine_type": "assembling-machine",
        },
        parameters={"machine_count": {"minimum": 1, "maximum": 4}},
    )


def furnace_row() -> OwnedTemplate:
    entities: list[BlueprintEntity] = []
    for index, x in enumerate((-6, -2, 2, 6), 1):
        entities.append(
            entity(
                f"furnace-{index}",
                "stone-furnace",
                x,
                0,
                entity_type="furnace",
                width=2,
                height=2,
                role="furnace",
            )
        )
        entities.append(
            entity(
                f"ore-inserter-{index}",
                "burner-inserter",
                x,
                -2,
                direction=8,
                entity_type="inserter",
                role="ore-inserter",
            )
        )
        entities.append(
            entity(
                f"output-inserter-{index}",
                "inserter",
                x,
                2,
                direction=8,
                entity_type="inserter",
                role="output-inserter",
            )
        )
    entities.extend(
        belt_row(
            "ore",
            -3,
            -8,
            8,
            role="ore-belt",
        )
    )
    entities.extend(
        belt_row(
            "plate",
            3,
            -8,
            8,
            role="plate-belt",
        )
    )
    return OwnedTemplate(
        id="furnace-row-v1",
        capability="furnace-row",
        variant="four-furnace",
        ir=BlueprintIR(
            "Factorio Companion four-furnace row",
            entities=tuple(entities),
            ports=(
                BlueprintPort(
                    "ore-input",
                    "item",
                    "input",
                    Position(-9, -3),
                    12,
                    900,
                ),
                BlueprintPort(
                    "fuel-input",
                    "item",
                    "input",
                    Position(9, -3),
                    4,
                    450,
                ),
                BlueprintPort(
                    "plate-output",
                    "item",
                    "output",
                    Position(9, 3),
                    4,
                    900,
                ),
            ),
        ),
        service_margin=1,
        rotations=(0, 1, 2, 3),
        throughput_per_minute=75,
        requirements={"furnace_count": 4, "fuel_mode": "belt"},
        parameters={"furnace_count": {"minimum": 1, "maximum": 12}},
    )


def steam_block() -> OwnedTemplate:
    entities = (
        entity(
            "water-1",
            "pipe",
            0,
            3,
            entity_type="pipe",
            role="water-input",
        ),
        entity(
            "water-2",
            "pipe",
            0,
            2,
            entity_type="pipe",
            role="water-input",
        ),
        entity(
            "boiler",
            "boiler",
            0.5,
            0,
            direction=4,
            entity_type="boiler",
            width=2,
            height=3,
            role="boiler",
        ),
        entity(
            "fuel-inserter",
            "burner-inserter",
            0,
            -2,
            direction=0,
            entity_type="inserter",
            role="fuel-inserter",
        ),
        *belt_row(
            "fuel",
            -3,
            -3,
            2,
            role="fuel-belt",
        ),
        entity(
            "fuel-buffer",
            "wooden-chest",
            -5,
            -3,
            entity_type="container",
            role="fuel-buffer",
        ),
        entity(
            "fuel-loader",
            "burner-inserter",
            -4,
            -3,
            direction=12,
            entity_type="inserter",
            role="fuel-loader",
        ),
        entity(
            "steam-1",
            "pipe",
            2,
            0,
            entity_type="pipe",
            role="steam",
        ),
        entity(
            "steam-2",
            "pipe",
            3,
            0,
            entity_type="pipe",
            role="steam",
        ),
        entity(
            "steam-branch-north",
            "pipe",
            3,
            -2,
            entity_type="pipe",
            role="steam",
        ),
        entity(
            "steam-engine-north",
            "pipe",
            3,
            -3,
            entity_type="pipe",
            role="steam",
        ),
        entity(
            "steam-join-north",
            "pipe",
            3,
            -1,
            entity_type="pipe",
            role="steam",
        ),
        entity(
            "steam-join-south",
            "pipe",
            3,
            1,
            entity_type="pipe",
            role="steam",
        ),
        entity(
            "steam-branch-south",
            "pipe",
            3,
            2,
            entity_type="pipe",
            role="steam",
        ),
        entity(
            "steam-engine-south",
            "pipe",
            3,
            3,
            entity_type="pipe",
            role="steam",
        ),
        entity(
            "engine-north",
            "steam-engine",
            6,
            -3,
            direction=4,
            entity_type="generator",
            width=5,
            height=3,
            role="steam-engine",
        ),
        entity(
            "engine-south",
            "steam-engine",
            6,
            3,
            direction=4,
            entity_type="generator",
            width=5,
            height=3,
            role="steam-engine",
        ),
        entity(
            "pole",
            "small-electric-pole",
            4,
            0,
            entity_type="electric-pole",
            role="power-output",
        ),
    )
    return OwnedTemplate(
        id="steam-one-boiler-two-engine-v1",
        capability="steam-power",
        variant="one-boiler-two-engine",
        ir=BlueprintIR(
            "Factorio Companion starter steam block",
            entities=entities,
            ports=(
                BlueprintPort(
                    "water-input",
                    "fluid",
                    "input",
                    Position(0, 4),
                    8,
                    3600,
                ),
                BlueprintPort(
                    "fuel-input",
                    "item",
                    "input",
                    Position(-5, -3),
                    12,
                    120,
                ),
                BlueprintPort(
                    "power-output",
                    "power",
                    "output",
                    Position(4, 0),
                    4,
                    1800,
                ),
            ),
        ),
        service_margin=2,
        rotations=(0, 1, 2, 3),
        throughput_per_minute=1800,
        requirements={
            "boiler_count": 1,
            "steam_engine_count": 2,
            "power_output_kw": 1800,
        },
        parameters={},
    )


def double_steam_block() -> OwnedTemplate:
    single = steam_block().ir
    entities = []
    for prefix, offset_y in (("north", -6), ("south", 6)):
        for value in single.entities:
            copied = replace(
                value,
                id=f"{prefix}-{value.id}",
                position=value.position.offset(0, offset_y),
            )
            if (
                prefix == "north"
                and value.metadata.get("template_role")
                == "fuel-buffer"
            ):
                copied = replace(
                    copied,
                    metadata={
                        **copied.metadata,
                        "template_role": "fuel-reserve",
                    },
                )
            entities.append(copied)
    water_tiles = {
        *((-7, y) for y in range(-2, 12)),
        *((x, -2) for x in range(-6, 1)),
        *((x, 10) for x in range(-6, 1)),
    }
    entities.extend(
        entity(
            f"water-trunk-{index:02d}",
            "pipe",
            x,
            y,
            entity_type="pipe",
            role="water-input",
        )
        for index, (x, y) in enumerate(sorted(water_tiles), 1)
    )
    entities.extend(
        (
            entity(
                "power-link-north",
                "small-electric-pole",
                2,
                -2,
                entity_type="electric-pole",
                role="power-output",
            ),
            entity(
                "power-link-south",
                "small-electric-pole",
                2,
                2,
                entity_type="electric-pole",
                role="power-output",
            ),
        )
    )
    entities.extend(
        entity(
            f"steam-link-{index:02d}",
            "pipe",
            3,
            y,
            entity_type="pipe",
            role="steam",
        )
        for index, y in enumerate(range(-2, 3), 1)
    )
    return OwnedTemplate(
        id="steam-two-boiler-four-engine-v1",
        capability="steam-power",
        variant="two-boiler-four-engine",
        ir=BlueprintIR(
            "Factorio Companion extended starter steam block",
            entities=tuple(entities),
            ports=(
                BlueprintPort(
                    "water-input",
                    "fluid",
                    "input",
                    Position(-7, 12),
                    8,
                    7200,
                ),
                BlueprintPort(
                    "fuel-input-reserve",
                    "item",
                    "input",
                    Position(-5, -9),
                    12,
                    120,
                ),
                BlueprintPort(
                    "fuel-input",
                    "item",
                    "input",
                    Position(-5, 3),
                    12,
                    120,
                ),
                BlueprintPort(
                    "power-output",
                    "power",
                    "output",
                    Position(4, 0),
                    4,
                    3600,
                ),
            ),
        ),
        service_margin=2,
        rotations=(0, 1, 2, 3),
        throughput_per_minute=3600,
        requirements={
            "boiler_count": 2,
            "fuel_buffer_count": 2,
            "steam_engine_count": 4,
            "power_output_kw": 3600,
        },
        parameters={},
    )


def starter_depot() -> OwnedTemplate:
    entities = (
        entity(
            "supply-chest",
            "wooden-chest",
            0,
            0,
            entity_type="container",
            role="supply-depot",
        ),
        entity(
            "input-inserter",
            "burner-inserter",
            -1,
            0,
            direction=4,
            entity_type="inserter",
            role="depot-input",
        ),
        *belt_row(
            "supply",
            0,
            -4,
            -2,
            role="supply-input",
        ),
        entity(
            "pole",
            "small-electric-pole",
            1,
            1,
            entity_type="electric-pole",
            role="power",
        ),
    )
    return OwnedTemplate(
        id="starter-depot-v1",
        capability="starter-depot",
        variant="wooden-chest",
        ir=BlueprintIR(
            "Factorio Companion starter supply depot",
            entities=entities,
            ports=(
                BlueprintPort(
                    "supply-input",
                    "item",
                    "input",
                    Position(-5, 0),
                    12,
                    900,
                ),
                BlueprintPort(
                    "worker-access",
                    "item",
                    "bidirectional",
                    Position(0, 2),
                    8,
                    1000,
                ),
                BlueprintPort(
                    "power",
                    "power",
                    "input",
                    Position(1, 1),
                    4,
                    1,
                ),
            ),
        ),
        service_margin=2,
        rotations=(0, 1, 2, 3),
        throughput_per_minute=900,
        requirements={"bootstrap_legal": True},
        parameters={},
    )


def templates() -> tuple[OwnedTemplate, ...]:
    return (
        solid_one_input(),
        solid_two_input(),
        solid_three_input(),
        fluid_cell(False),
        fluid_cell(True),
        furnace_row(),
        steam_block(),
        double_steam_block(),
        starter_depot(),
    )


def template_record(value: OwnedTemplate) -> dict[str, Any]:
    value.ir.validate().require()
    bounds = value.ir.bounds
    if bounds is None:
        raise ValueError(f"template {value.id} has no geometry")
    ordered_entities = sorted(value.ir.entities, key=lambda item: item.id)
    entity_roles = {
        str(index): str(item.metadata.get("template_role", ""))
        for index, item in enumerate(ordered_entities, 1)
        if item.metadata.get("template_role")
    }
    return {
        "id": value.id,
        "version": 1,
        "capability": value.capability,
        "variant": value.variant,
        "blueprint_string": NativeBlueprintCodec().encode(value.ir),
        "width": int(math.ceil(bounds.width)),
        "height": int(math.ceil(bounds.height)),
        "service_margin": value.service_margin,
        "ports": [port.to_dict() for port in value.ir.ports],
        "rotations": list(value.rotations),
        "throughput_per_minute": value.throughput_per_minute,
        "requirements": value.requirements,
        "parameters": value.parameters,
        "entity_roles": entity_roles,
    }


def manifest() -> dict[str, Any]:
    records = sorted(
        (
            GeometryTemplateSpec.from_dict(
                template_record(value)
            ).to_dict()
            for value in templates()
        ),
        key=lambda value: value["id"],
    )
    canonical = {
        "manifest_schema": 1,
        "templates": records,
    }
    manifest_hash = hashlib.sha256(
        json.dumps(
            canonical,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    return {
        "manifest_schema": 1,
        "manifest_hash": manifest_hash,
        "templates": records,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build the owned compact geometry-template manifest."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail when the checked-in manifest is not current.",
    )
    parser.add_argument(
        "--draftsman",
        action="store_true",
        help=(
            "Also import and validate every owned template with the "
            "optional Draftsman backend."
        ),
    )
    args = parser.parse_args()
    if args.draftsman:
        adapter = DraftsmanBlueprintAdapter()
        if not adapter.available:
            raise SystemExit(
                "Draftsman validation requested but factorio-draftsman "
                "is not installed"
            )
        codec = NativeBlueprintCodec()
        for value in templates():
            codec.decode(adapter.encode(value.ir))
    output = args.output.resolve()
    rendered = json.dumps(
        manifest(),
        indent=2,
        sort_keys=True,
    ) + "\n"
    if args.check:
        if not output.exists() or output.read_text(
            encoding="utf-8"
        ) != rendered:
            raise SystemExit(
                f"{output} is stale; run this script without --check"
            )
        return 0
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(rendered, encoding="utf-8")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
