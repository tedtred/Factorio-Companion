"""Convert a FactorioLab data set into a planner catalog fixture.

FactorioLab (https://github.com/factoriolab/factoriolab, MIT) publishes
recipe dumps for many mod packs. They are enough to exercise the recipe
solver against a real mod set without running the game. They do not carry
entity geometry, so an overlay file supplies machine types, fluid ports and
the logistics entities (belts, inserters, poles, chests, pipes).

A live dump from ``scripts/dump_catalog.py`` is always the better fixture:
it is exactly what the planner sees in the player's own game.

Usage:
    python scripts/import_factoriolab_catalog.py data.json \
        --overlay tests/fixtures/catalogs/aai-industry.overlay.json \
        --base-catalog tests/fixtures/catalogs/base-2.1.25.json \
        --output tests/fixtures/catalogs/aai-industry.json
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

SKIPPED_FLAGS = {"technology", "mining", "burn", "infinite"}


def convert(
    data: dict[str, Any],
    overlay: dict[str, Any],
    base_catalog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """``base_catalog`` is a live dump whose geometry is reused for shared prototypes."""
    live = base_catalog or {}
    items_by_id = {str(item["id"]): item for item in data["items"]}
    base_machines = {str(value["name"]): value for value in live.get("machines", [])}
    machine_overlay: dict[str, dict[str, Any]] = {
        **{
            name: {
                "entity_type": value.get("entity_type", "assembling-machine"),
                "fluidboxes": value.get("fluidboxes", []),
                "collision_box": value.get("collision_box"),
            }
            for name, value in base_machines.items()
        },
        **overlay.get("machines", {}),
    }

    def fluid_identity(material: str) -> tuple[str, float | None]:
        """FactorioLab splits a fluid by temperature into separate ids."""
        item = items_by_id.get(material, {})
        base = str(item.get("icon") or material)
        match = re.search(r"\((-?\d+(?:\.\d+)?)°C\)", str(item.get("name", "")))
        if base != material and base in items_by_id and match:
            return base, float(match.group(1))
        return material, None

    def is_fluid(material: str) -> bool:
        return "fluid" in items_by_id.get(material, {}).get("types", [])

    recipes = []
    for recipe in sorted(data["recipes"], key=lambda value: str(value["id"])):
        producers = [str(value) for value in recipe.get("producers", [])]
        if SKIPPED_FLAGS & set(recipe.get("flags", [])):
            continue
        if not producers or any(name not in machine_overlay for name in producers):
            continue
        ingredients = []
        for material, amount in sorted(recipe.get("in", {}).items()):
            if is_fluid(material):
                name, temperature = fluid_identity(material)
                entry: dict[str, Any] = {
                    "name": name,
                    "type": "fluid",
                    "amount": amount,
                    "fluidbox_index": 1
                    + sum(1 for value in ingredients if value["type"] == "fluid"),
                }
                if temperature is not None:
                    entry["minimum_temperature"] = temperature
                ingredients.append(entry)
            else:
                ingredients.append(
                    {"name": material, "type": "item", "amount": amount}
                )
        products = []
        for material, amount in sorted(recipe.get("out", {}).items()):
            if is_fluid(material):
                name, temperature = fluid_identity(material)
                entry = {"name": name, "type": "fluid", "amount": amount}
                if temperature is not None:
                    entry["temperature"] = temperature
                products.append(entry)
            else:
                products.append({"name": material, "type": "item", "amount": amount})
        if not products:
            continue
        recipes.append(
            {
                "name": str(recipe["id"]),
                "energy": recipe.get("time", 0.5),
                "enabled": True,
                "initially_locked": "locked" in recipe.get("flags", []),
                "categories": ["made-in:" + "+".join(sorted(producers))],
                "ingredients": ingredients,
                "products": products,
            }
        )

    categories_by_machine: dict[str, set[str]] = {}
    for recipe in recipes:
        category = recipe["categories"][0]
        for name in category.removeprefix("made-in:").split("+"):
            categories_by_machine.setdefault(name, set()).add(category)

    machines = []
    for name in sorted(categories_by_machine):
        machine = items_by_id[name]["machine"]
        extra = machine_overlay[name]
        width, height = machine.get("size", [3, 3])
        burner = bool(machine.get("fuelTypes"))
        machines.append(
            {
                "name": name,
                "item": name,
                "entity_type": extra.get("entity_type", "assembling-machine"),
                "crafting_speed": machine.get("speed", 1),
                "categories": sorted(categories_by_machine[name]),
                "collision_box": extra.get("collision_box")
                or {
                    "left_top": {"x": -width / 2 + 0.1, "y": -height / 2 + 0.1},
                    "right_bottom": {"x": width / 2 - 0.1, "y": height / 2 - 0.1},
                },
                "energy_usage_kw": machine.get("burner" if burner else "usage", 0),
                "energy_source": "burner" if burner else "electric",
                "fuel_categories": sorted(machine.get("fuelTypes", [])),
                "fluidboxes": extra.get("fluidboxes", []),
                "available": True,
            }
        )

    base_fluids = {
        str(value["name"]): {
            "default_temperature": value.get("default_temperature", 15),
            "max_temperature": value.get("max_temperature", 100),
        }
        for value in live.get("fluids", [])
    }
    items = []
    fluids = []
    for item in sorted(data["items"], key=lambda value: str(value["id"])):
        name = str(item["id"])
        if "fluid" in item.get("types", []):
            base, temperature = fluid_identity(name)
            if base == name:
                fluids.append(
                    {
                        "name": name,
                        **(
                            overlay.get("fluids", {}).get(name)
                            or base_fluids.get(name)
                            or {"default_temperature": 15, "max_temperature": 100}
                        ),
                    }
                )
            continue
        fuel = item.get("fuel") or {}
        items.append(
            {
                "name": name,
                "localised_name": item.get("name", ""),
                "stack_size": item.get("stack", 100),
                "available": True,
                **(
                    {
                        "fuel_value_kj": float(fuel["value"]) * 1000,
                        "fuel_categories": sorted(fuel.get("types") or []),
                    }
                    if fuel.get("value")
                    else {}
                ),
            }
        )

    return {
        "source": {
            "kind": "factoriolab",
            "mods": data.get("version", {}),
            "note": (
                "Recipes, machines and items come from FactorioLab's published "
                "dump. Geometry comes from a live base-game dump plus the overlay. Every recipe is "
                "marked enabled, as on a force that has finished research."
            ),
        },
        "recipes": recipes,
        "machines": machines,
        "items": items,
        "fluids": fluids,
        "entities": sorted(
            {
                str(value["name"]): value
                for value in (*live.get("entities", []), *overlay.get("entities", []))
            }.values(),
            key=lambda value: str(value["name"]),
        ),
        "resources": [],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("data", type=Path, help="FactorioLab data.json")
    parser.add_argument("--overlay", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--base-catalog",
        type=Path,
        help="live dump whose machine and entity geometry is reused",
    )
    args = parser.parse_args()
    catalog = convert(
        json.loads(args.data.read_text(encoding="utf-8")),
        json.loads(args.overlay.read_text(encoding="utf-8")),
        json.loads(args.base_catalog.read_text(encoding="utf-8"))
        if args.base_catalog
        else None,
    )
    args.output.write_text(
        json.dumps(catalog, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(
        f"wrote {args.output}: {len(catalog['recipes'])} recipes, "
        f"{len(catalog['machines'])} machines, {len(catalog['items'])} items"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
