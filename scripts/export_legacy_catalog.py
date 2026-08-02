from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.copilot_models import (
    CatalogEntry,
    CatalogProfile,
    LegacyPrototypeMap,
    TechnologySpec,
)
from factorio_companion.legacy_catalog import (
    classify_stock,
    is_military_item,
)

DEFAULT_OUTPUT = (
    ROOT / "factorio_companion" / "data" / "base-1.0.0-catalog.json"
)
PREFIX = "FC_LEGACY_EXPORT|"

ITEM_REPLACEMENTS: dict[str, tuple[str, str, str]] = {
    "artillery-targeting-remote": (
        "artillery-turret",
        "artillery-remote-control",
        "Factorio 2.0 exposes artillery targeting through remote view.",
    ),
    "discharge-defense-remote": (
        "discharge-defense-equipment",
        "discharge-defense-remote-control",
        "Factorio 2.0 exposes equipment activation through remote controls.",
    ),
    "effectivity-module": (
        "efficiency-module",
        "efficiency-module-effect",
        "Factorio 2.0 renamed effectivity modules to efficiency modules.",
    ),
    "effectivity-module-2": (
        "efficiency-module-2",
        "efficiency-module-effect",
        "Factorio 2.0 renamed effectivity modules to efficiency modules.",
    ),
    "effectivity-module-3": (
        "efficiency-module-3",
        "efficiency-module-effect",
        "Factorio 2.0 renamed effectivity modules to efficiency modules.",
    ),
    "empty-barrel": (
        "barrel",
        "barrel-container-equivalence",
        "Factorio 2.0 renamed the empty barrel item to barrel.",
    ),
    "filter-inserter": (
        "fast-inserter",
        "configured-filter-inserter",
        "Factorio 2.0 gives fast inserters configurable filters.",
    ),
    "fusion-reactor-equipment": (
        "fission-reactor-equipment",
        "portable-reactor-output",
        "The base-game portable power equipment was renamed in Factorio 2.0.",
    ),
    "green-wire": (
        "copper-cable",
        "green-circuit-wire-connection",
        "Factorio 2.0 creates green circuit wire through the connection tool.",
    ),
    "logistic-chest-active-provider": (
        "active-provider-chest",
        "logistic-chest-mode",
        "Factorio 2.0 shortened logistics chest prototype names.",
    ),
    "logistic-chest-buffer": (
        "buffer-chest",
        "logistic-chest-mode",
        "Factorio 2.0 shortened logistics chest prototype names.",
    ),
    "logistic-chest-passive-provider": (
        "passive-provider-chest",
        "logistic-chest-mode",
        "Factorio 2.0 shortened logistics chest prototype names.",
    ),
    "logistic-chest-requester": (
        "requester-chest",
        "logistic-chest-mode",
        "Factorio 2.0 shortened logistics chest prototype names.",
    ),
    "logistic-chest-storage": (
        "storage-chest",
        "logistic-chest-mode",
        "Factorio 2.0 shortened logistics chest prototype names.",
    ),
    "pistol": (
        "submachine-gun",
        "legacy-handgun-stock",
        "Factorio 2.0 retains the pistol prototype but no longer exposes its recipe.",
    ),
    "red-wire": (
        "copper-cable",
        "red-circuit-wire-connection",
        "Factorio 2.0 creates red circuit wire through the connection tool.",
    ),
    "rocket-control-unit": (
        "processing-unit",
        "rocket-part-control-input",
        "Factorio 2.0 rocket parts use processing units directly.",
    ),
    "satellite": (
        "rocket-silo",
        "space-science-launch",
        "Factorio 2.0 base launches a completed rocket without a satellite item.",
    ),
    "stack-filter-inserter": (
        "bulk-inserter",
        "configured-filter-inserter",
        "Factorio 2.0 bulk inserters provide the legacy stack-filter role.",
    ),
    "stack-inserter": (
        "bulk-inserter",
        "bulk-inserter-throughput",
        "The legacy stack inserter was renamed bulk inserter.",
    ),
    "spidertron-remote": (
        "spidertron",
        "spidertron-remote-control",
        "Factorio 2.0 controls spidertrons through the remote view.",
    ),
}

RECIPE_REPLACEMENTS: dict[str, str] = {
    "empty-barrel": "barrel",
}

TECHNOLOGY_REPLACEMENTS: dict[str, tuple[str, str]] = {
    "advanced-electronics": (
        "advanced-circuit",
        "Factorio 2.0 names the technology after its unlocked circuit.",
    ),
    "advanced-electronics-2": (
        "processing-unit",
        "Factorio 2.0 names the technology after its unlocked circuit.",
    ),
    "combat-robotics": (
        "defender",
        "Factorio 2.0 splits combat robot unlocks by capsule.",
    ),
    "combat-robotics-2": (
        "distractor",
        "Factorio 2.0 splits combat robot unlocks by capsule.",
    ),
    "combat-robotics-3": (
        "destroyer",
        "Factorio 2.0 splits combat robot unlocks by capsule.",
    ),
    "effectivity-module": (
        "efficiency-module",
        "Factorio 2.0 renamed effectivity modules.",
    ),
    "effectivity-module-2": (
        "efficiency-module-2",
        "Factorio 2.0 renamed effectivity modules.",
    ),
    "effectivity-module-3": (
        "efficiency-module-3",
        "Factorio 2.0 renamed effectivity modules.",
    ),
    "follower-robot-count-6": (
        "follower-robot-count-5",
        "Factorio 2.0 folds the final finite legacy level into level five.",
    ),
    "fusion-reactor-equipment": (
        "fission-reactor-equipment",
        "Factorio 2.0 renamed the portable base-game reactor equipment.",
    ),
    "gates": (
        "gate",
        "Factorio 2.0 uses the singular technology name.",
    ),
    "laser-turrets": (
        "laser-turret",
        "Factorio 2.0 uses the singular technology name.",
    ),
    "optics": (
        "lamp",
        "Factorio 2.0 names the technology after the lamp unlock.",
    ),
    "rail-signals": (
        "railway",
        "Factorio 2.0 includes rail signals in the railway technology.",
    ),
    "rocket-control-unit": (
        "processing-unit",
        "Factorio 2.0 uses processing units directly in rocket parts.",
    ),
    "stone-walls": (
        "stone-wall",
        "Factorio 2.0 uses the singular technology name.",
    ),
    "stack-inserter": (
        "bulk-inserter",
        "Factorio 2.0 renamed the legacy stack-inserter technology.",
    ),
    "tanks": (
        "tank",
        "Factorio 2.0 uses the singular technology name.",
    ),
    "turrets": (
        "gun-turret",
        "Factorio 2.0 names the technology after the gun turret.",
    ),
}
for _level in range(1, 7):
    TECHNOLOGY_REPLACEMENTS[f"energy-weapons-damage-{_level}"] = (
        f"laser-weapons-damage-{_level}",
        "Factorio 2.0 renamed the legacy energy-weapons bonus.",
    )
for _level in range(1, 8):
    TECHNOLOGY_REPLACEMENTS[f"laser-turret-speed-{_level}"] = (
        f"laser-shooting-speed-{_level}",
        "Factorio 2.0 renamed the laser firing-speed bonus.",
    )


EXPORT_LUA = r'''
local prefix = "FC_LEGACY_EXPORT|"

local function safe(value)
  local result = tostring(value or ""):gsub("|", "/")
  result = result:gsub("[\r\n]", " ")
  return result
end

local function join(values)
  table.sort(values)
  return table.concat(values, ",")
end

for prototype_type, values in pairs(data.raw) do
  for name, prototype in pairs(values) do
    if prototype.stack_size ~= nil then
      log(prefix .. "ITEM|" .. safe(name) .. "|" ..
        safe(prototype.stack_size) .. "|" ..
        safe(prototype.subgroup) .. "|" .. safe(prototype_type))
    end
  end
end

for name, recipe in pairs(data.raw.recipe or {}) do
  local normal = recipe.normal or recipe
  local hidden = normal.hidden == true or recipe.hidden == true
  local enabled = normal.enabled
  if enabled == nil then enabled = recipe.enabled end
  if enabled == nil then enabled = true end
  local ingredients = {}
  for _, ingredient in ipairs(normal.ingredients or recipe.ingredients or {}) do
    local ingredient_name = ingredient.name or ingredient[1]
    local ingredient_amount = ingredient.amount or ingredient[2] or 0
    local ingredient_type = ingredient.type or "item"
    table.insert(ingredients,
      safe(ingredient_type) .. ":" .. safe(ingredient_name) .. ":" ..
      safe(ingredient_amount))
  end
  local products = normal.results or recipe.results
  if products == nil and (normal.result or recipe.result) ~= nil then
    products = {{
      name = normal.result or recipe.result,
      amount = normal.result_count or recipe.result_count or 1,
      type = "item"
    }}
  end
  products = products or {}
  local product_count = #products
  for _, product in ipairs(products) do
    local product_name = product.name or product[1]
    local product_type = product.type or "item"
    local amount = product.amount or product[2]
    if amount == nil then
      amount = ((product.amount_min or 0) + (product.amount_max or 0)) / 2
    end
    log(prefix .. "RECIPE|" .. safe(name) .. "|" ..
      safe(product_name) .. "|" .. safe(product_type) .. "|" ..
      safe(amount or 0) .. "|" .. safe(product.probability or 1) .. "|" ..
      safe(normal.category or recipe.category or "crafting") .. "|" ..
      safe(enabled) .. "|" .. safe(hidden) .. "|" ..
      safe(product_count) .. "|" ..
      safe(product.catalyst_amount or 0) .. "|" .. join(ingredients))
  end
end

for name, technology in pairs(data.raw.technology or {}) do
  local prerequisites = {}
  for _, prerequisite in pairs(technology.prerequisites or {}) do
    table.insert(prerequisites, safe(prerequisite))
  end
  local unlocks = {}
  for _, effect in ipairs(technology.effects or {}) do
    if effect.type == "unlock-recipe" and effect.recipe ~= nil then
      table.insert(unlocks, safe(effect.recipe))
    end
  end
  local science = {}
  local unit = technology.unit or {}
  for _, ingredient in ipairs(unit.ingredients or {}) do
    table.insert(science,
      safe(ingredient.name or ingredient[1]) .. ":" ..
      safe(ingredient.amount or ingredient[2] or 0))
  end
  log(prefix .. "TECH|" .. safe(name) .. "|" ..
    safe(technology.hidden == true) .. "|" ..
    safe(technology.upgrade == true) .. "|" ..
    safe(technology.max_level or "") .. "|" ..
    join(prerequisites) .. "|" .. join(unlocks) .. "|" .. join(science) .. "|" ..
    safe(unit.count or 0) .. "|" .. safe(unit.time or 0))
end
'''


@dataclass(frozen=True)
class ExportedItem:
    name: str
    stack_size: int
    subgroup: str
    prototype_type: str


@dataclass(frozen=True)
class ExportedRecipe:
    name: str
    product: str
    product_type: str
    amount: float
    probability: float
    category: str
    enabled: bool
    hidden: bool
    product_count: int
    catalyst_amount: float
    ingredients: tuple[tuple[str, str, float], ...]


@dataclass(frozen=True)
class ExportedTechnology:
    name: str
    hidden: bool
    upgrade: bool
    max_level: str
    prerequisites: tuple[str, ...]
    unlocks: tuple[str, ...]
    science: tuple[tuple[str, float], ...]
    unit_count: float
    unit_time: float

    @property
    def finite(self) -> bool:
        return self.max_level.lower() != "infinite"


@dataclass(frozen=True)
class Export:
    items: dict[str, ExportedItem]
    recipes: dict[str, tuple[ExportedRecipe, ...]]
    technologies: dict[str, ExportedTechnology]


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        command,
        cwd=ROOT,
        check=False,
        text=True,
        capture_output=True,
    )
    if completed.returncode:
        raise RuntimeError(
            f"command failed with exit code {completed.returncode}:\n"
            f"{completed.stdout}\n{completed.stderr}"
        )
    return completed


def export_image(image: str, factorio_version: str) -> Export:
    with tempfile.TemporaryDirectory(prefix="fc-legacy-export-") as temporary:
        root = Path(temporary)
        mods = root / "mods"
        saves = root / "saves"
        exporter = mods / "factorio-companion-catalog-exporter_1.0.0"
        exporter.mkdir(parents=True)
        saves.mkdir()
        (exporter / "info.json").write_text(
            json.dumps(
                {
                    "name": "factorio-companion-catalog-exporter",
                    "version": "1.0.0",
                    "title": "Factorio Companion Catalog Exporter",
                    "author": "Factorio Companion",
                    "factorio_version": factorio_version,
                    "dependencies": [f"base >= {factorio_version}"],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        (exporter / "data-final-fixes.lua").write_text(
            EXPORT_LUA,
            encoding="utf-8",
        )
        mod_list = [
            {"name": "base", "enabled": True},
            {
                "name": "factorio-companion-catalog-exporter",
                "enabled": True,
            },
        ]
        if factorio_version.startswith("2."):
            mod_list[1:1] = [
                {"name": "elevated-rails", "enabled": False},
                {"name": "quality", "enabled": False},
                {"name": "space-age", "enabled": False},
            ]
        (mods / "mod-list.json").write_text(
            json.dumps(
                {
                    "mods": mod_list
                }
            ),
            encoding="utf-8",
        )
        command = [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{mods.resolve()}:/factorio/mods",
            "-v",
            f"{saves.resolve()}:/factorio/saves",
            "--entrypoint",
            "/opt/factorio/bin/x64/factorio",
            image,
            "--mod-directory",
            "/factorio/mods",
            "--create",
            "/factorio/saves/catalog.zip",
        ]
        completed = run(command)
        return parse_export(completed.stdout + "\n" + completed.stderr)


def parse_export(output: str) -> Export:
    items: dict[str, ExportedItem] = {}
    recipes: dict[str, list[ExportedRecipe]] = {}
    technologies: dict[str, ExportedTechnology] = {}
    for raw_line in output.splitlines():
        marker = raw_line.find(PREFIX)
        if marker < 0:
            continue
        fields = raw_line[marker + len(PREFIX) :].split("|")
        kind = fields[0]
        if kind == "ITEM" and len(fields) >= 5:
            item = ExportedItem(
                name=fields[1],
                stack_size=max(1, int(float(fields[2]))),
                subgroup=fields[3],
                prototype_type=fields[4],
            )
            items[item.name] = item
        elif kind == "RECIPE" and len(fields) >= 12:
            ingredients: list[tuple[str, str, float]] = []
            for encoded in filter(None, fields[11].split(",")):
                parts = encoded.split(":")
                if len(parts) == 3:
                    ingredients.append(
                        (parts[0], parts[1], float(parts[2]))
                    )
            recipe = ExportedRecipe(
                name=fields[1],
                product=fields[2],
                product_type=fields[3],
                amount=float(fields[4]),
                probability=float(fields[5]),
                category=fields[6],
                enabled=fields[7].lower() == "true",
                hidden=fields[8].lower() == "true",
                product_count=int(float(fields[9])),
                catalyst_amount=float(fields[10]),
                ingredients=tuple(ingredients),
            )
            recipes.setdefault(recipe.name, []).append(recipe)
        elif kind == "TECH" and len(fields) >= 10:
            science: list[tuple[str, float]] = []
            for encoded in filter(None, fields[7].split(",")):
                parts = encoded.split(":")
                if len(parts) == 2:
                    science.append((parts[0], float(parts[1])))
            technology = ExportedTechnology(
                name=fields[1],
                hidden=fields[2].lower() == "true",
                upgrade=fields[3].lower() == "true",
                max_level=fields[4],
                prerequisites=tuple(filter(None, fields[5].split(","))),
                unlocks=tuple(filter(None, fields[6].split(","))),
                science=tuple(science),
                unit_count=float(fields[8]),
                unit_time=float(fields[9]),
            )
            technologies[technology.name] = technology
    if not items or not recipes or not technologies:
        raise RuntimeError(
            "Factorio exporter did not produce items, recipes, and technologies"
        )
    return Export(
        items=items,
        recipes={
            name: tuple(values)
            for name, values in recipes.items()
        },
        technologies=technologies,
    )


def build_profile(legacy: Export, runtime: Export) -> CatalogProfile:
    recipe_technologies: dict[str, list[str]] = {}
    for technology in legacy.technologies.values():
        if technology.hidden:
            continue
        for recipe in technology.unlocks:
            recipe_technologies.setdefault(recipe, []).append(
                technology.name
            )
    candidates: list[
        tuple[CatalogEntry, LegacyPrototypeMap, str]
    ] = []
    missing: list[str] = []
    for recipe_name in sorted(legacy.recipes):
        products = legacy.recipes[recipe_name]
        if any(product.hidden for product in products):
            continue
        if (
            not any(product.enabled for product in products)
            and recipe_name not in recipe_technologies
        ):
            continue
        for product in sorted(products, key=lambda value: value.product):
            if product.product_type != "item":
                continue
            legacy_item = legacy.items.get(product.product)
            if legacy_item is None:
                continue
            mapping = mapping_for_item(product.product, runtime)
            if mapping is None:
                missing.append(product.product)
                continue
            current_recipe = RECIPE_REPLACEMENTS.get(
                recipe_name,
                recipe_name,
            )
            if current_recipe not in runtime.recipes:
                if mapping.current_name in runtime.recipes:
                    current_recipe = mapping.current_name
                else:
                    missing.append(f"{product.product} recipe {recipe_name}")
                    continue
            current_item = runtime.items[mapping.current_name]
            mechanic = mechanic_family(product, products)
            entry = CatalogEntry(
                legacy_name=product.product,
                current_name=mapping.current_name,
                recipe=current_recipe,
                product_amount=max(
                    0.000001,
                    product.amount * product.probability,
                ),
                technologies=tuple(
                    sorted(recipe_technologies.get(recipe_name, []))
                ),
                item_group=legacy_item.subgroup,
                mechanic_family=mechanic,
                stack_size=current_item.stack_size,
                military=is_military_item(
                    product.product,
                    legacy_item.subgroup,
                ),
                mapping_kind=mapping.mapping_kind,
                behavior_check=mapping.behavior_check,
            )
            entry = CatalogEntry.from_dict(
                {
                    **entry.to_dict(),
                    "stock_class": classify_stock(entry),
                }
            )
            candidates.append((entry, mapping, recipe_name))
    if missing:
        raise RuntimeError(
            "unmapped Factorio 1.0 catalog entries: "
            + ", ".join(sorted(set(missing)))
        )
    entries_by_name: dict[str, CatalogEntry] = {}
    mappings_by_name: dict[str, LegacyPrototypeMap] = {}
    source_by_name: dict[str, str] = {}
    for entry, mapping, source_recipe in candidates:
        preferred_recipe = {
            "uranium-235": "uranium-processing",
            "uranium-238": "uranium-processing",
        }.get(entry.legacy_name, entry.legacy_name)
        existing_source = source_by_name.get(entry.legacy_name)
        if (
            existing_source is None
            or (
                source_recipe != preferred_recipe,
                source_recipe,
            )
            < (
                existing_source != preferred_recipe,
                existing_source,
            )
        ):
            entries_by_name[entry.legacy_name] = entry
            source_by_name[entry.legacy_name] = source_recipe
        mappings_by_name.setdefault(mapping.legacy_name, mapping)

    technology_mappings: list[LegacyPrototypeMap] = []
    legacy_technologies: list[TechnologySpec] = []
    missing_technologies: list[str] = []
    finite: list[str] = []
    for technology in sorted(
        legacy.technologies.values(),
        key=lambda value: value.name,
    ):
        if technology.hidden or not technology.finite:
            continue
        mapping = mapping_for_technology(technology.name, runtime)
        if mapping is None:
            missing_technologies.append(technology.name)
            continue
        technology_mappings.append(mapping)
        finite.append(technology.name)
        legacy_technologies.append(
            TechnologySpec(
                name=technology.name,
                researched=False,
                enabled=True,
                max_level=(
                    int(technology.max_level)
                    if technology.max_level.isdigit()
                    else 0
                ),
                prerequisites=technology.prerequisites,
                effects=tuple(
                    {
                        "type": "unlock-recipe",
                        "recipe": recipe,
                    }
                    for recipe in technology.unlocks
                ),
                science_ingredients=dict(technology.science),
                unit_count=technology.unit_count,
                unit_time=technology.unit_time,
                military=(
                    "military-science-pack"
                    in dict(technology.science)
                    or is_military_item(technology.name, "technology")
                ),
            )
        )
    if missing_technologies:
        raise RuntimeError(
            "unmapped Factorio 1.0 finite technologies: "
            + ", ".join(missing_technologies)
        )
    return CatalogProfile(
        id="base-1.0-normal",
        source_game_version="1.0.0",
        runtime_game_version="2.0.77",
        difficulty="normal",
        entries=tuple(
            entries_by_name[name] for name in sorted(entries_by_name)
        ),
        item_mappings=tuple(
            mappings_by_name[name] for name in sorted(mappings_by_name)
        ),
        technology_mappings=tuple(technology_mappings),
        finite_technologies=tuple(finite),
        legacy_technologies=tuple(legacy_technologies),
        excluded_prototypes=(),
    )


def mapping_for_item(
    legacy_name: str,
    runtime: Export,
) -> LegacyPrototypeMap | None:
    replacement = ITEM_REPLACEMENTS.get(legacy_name)
    if replacement is not None:
        if replacement[0] not in runtime.items:
            return None
        return LegacyPrototypeMap(
            legacy_name=legacy_name,
            current_name=replacement[0],
            prototype_type="item",
            mapping_kind="replaced",
            behavior_check=replacement[1],
            rationale=replacement[2],
        )
    if legacy_name in runtime.items:
        return LegacyPrototypeMap(
            legacy_name=legacy_name,
            current_name=legacy_name,
            prototype_type="item",
        )
    return None


def mapping_for_technology(
    legacy_name: str,
    runtime: Export,
) -> LegacyPrototypeMap | None:
    if legacy_name in runtime.technologies:
        return LegacyPrototypeMap(
            legacy_name=legacy_name,
            current_name=legacy_name,
            prototype_type="technology",
        )
    replacement = TECHNOLOGY_REPLACEMENTS.get(legacy_name)
    if replacement is None or replacement[0] not in runtime.technologies:
        return None
    return LegacyPrototypeMap(
        legacy_name=legacy_name,
        current_name=replacement[0],
        prototype_type="technology",
        mapping_kind="renamed",
        rationale=replacement[1],
    )


def mechanic_family(
    product: ExportedRecipe,
    products: tuple[ExportedRecipe, ...],
) -> str:
    if product.catalyst_amount > 0:
        return "catalyst"
    if product.probability < 1:
        return "probabilistic"
    if product.product_count > 1:
        return "multi-output"
    if product.category == "smelting":
        return "smelting"
    if product.category == "centrifuging":
        return "centrifuging"
    if product.category == "oil-processing":
        return "oil-processing"
    if any(kind == "fluid" for kind, _, _ in product.ingredients):
        return "fluid-recipe"
    return "fixed-recipe"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Export the official Factorio 1.0 normal craftable catalog and "
            "bind it to real Factorio 2.0 base prototypes."
        )
    )
    parser.add_argument(
        "--legacy-image",
        default="factoriotools/factorio:1.0.0",
    )
    parser.add_argument(
        "--runtime-image",
        default="factoriotools/factorio:2.0.77",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    legacy = export_image(args.legacy_image, "1.0")
    runtime = export_image(args.runtime_image, "2.0")
    profile = build_profile(legacy, runtime)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(
            profile.to_dict(),
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    print(
        f"Wrote {len(profile.entries)} catalog entries and "
        f"{len(profile.finite_technologies)} finite technologies to "
        f"{args.output}"
    )
    print(f"Manifest SHA-256: {profile.manifest_hash}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
