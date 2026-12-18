from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

from factorio_companion.bootstrap.blueprints import ir_from_build_actions
from factorio_companion.bootstrap.environment import (
    guaranteed_natural_output,
    is_removable_wreck,
    natural_key,
    natural_obstacles_for_plan,
    occupied_tiles,
)
from factorio_companion.bootstrap.geometry import distance, point_in_site
from factorio_companion.bootstrap.plans import bootstrap_plan, mission_stage
from factorio_companion.bootstrap.types import (
    TEMPORARY_FURNACE_COUNT,
    BootstrapSite,
    CraftStep,
    FreshBootstrapError,
    HandCraftProjection,
)
from factorio_companion.domain.mission import MissionStage, MissionState
from factorio_companion.domain.planning import PlanAction, PlanRevision
from factorio_companion.geometry_templates import (
    GeometryTemplateRegistry,
    make_layout_contract,
)
from factorio_companion.models import Direction, Position
from factorio_companion.planning.catalog import PrototypeCatalog, RecipeSpec


@dataclass
class _InventoryBuild:
    mission: MissionState
    bootstrap_id: str
    stage: MissionStage
    stage_suffix: str
    plan_suffix: str
    action_prefix: str
    site: BootstrapSite
    site_context: dict[str, Any]
    catalog: PrototypeCatalog
    projection: HandCraftProjection
    iron_ore_to_smelt: int
    copper_ore_to_smelt: int
    mine_amounts: dict[str, int]
    sources_by_item: dict[str, list[dict[str, Any]]]
    build_temporary_furnaces: bool
    furnace_positions: tuple[Position, ...]
    clear_plan: PlanRevision | None
    clear_wrecks: bool
    actions: list[PlanAction]
    previews: list[dict[str, Any]]
    required: Counter[str]


def hand_recipes_by_product(
    catalog: PrototypeCatalog,
) -> dict[str, RecipeSpec]:
    result: dict[str, RecipeSpec] = {}
    for recipe in sorted(catalog.recipes.values(), key=lambda value: value.name):
        if (
            not recipe.enabled
            or recipe.category
            not in {"crafting", "basic-crafting", "advanced-crafting"}
            or any(value.type != "item" for value in recipe.ingredients)
            or any(
                value.type != "item" or value.probability != 1 or value.amount <= 0
                for value in recipe.products
            )
        ):
            continue
        for product in recipe.products:
            result.setdefault(product.name, recipe)
    return result


def project_hand_crafting(
    catalog: PrototypeCatalog,
    targets: dict[str, int],
    *,
    initial_inventory: dict[str, int] | None = None,
    boundary_items: Iterable[str] = (
        "coal",
        "copper-plate",
        "iron-plate",
        "stone",
        "wood",
    ),
) -> HandCraftProjection:
    boundaries = set(boundary_items)
    inventory = Counter(
        {
            str(name): max(0, int(count))
            for name, count in (initial_inventory or {}).items()
        }
    )
    needed_boundaries: Counter[str] = Counter()
    steps: list[CraftStep] = []
    active: set[str] = set()
    recipes = hand_recipes_by_product(catalog)

    def consume(item: str, amount: int) -> None:
        if amount <= 0:
            return
        available = min(amount, inventory[item])
        inventory[item] -= available
        deficit = amount - available
        if deficit <= 0:
            return
        if item in boundaries:
            needed_boundaries[item] += deficit
            return
        recipe = recipes.get(item)
        if recipe is None:
            raise FreshBootstrapError(
                f"no enabled deterministic hand recipe produces {item}"
            )
        if item in active:
            raise FreshBootstrapError(f"hand-craft recipe cycle reaches {item}")
        active.add(item)
        product = next(value for value in recipe.products if value.name == item)
        output = max(1, int(round(product.amount)))
        craft_count = math.ceil(deficit / output)
        for ingredient in sorted(
            recipe.ingredients,
            key=lambda value: (value.name, value.amount),
        ):
            consume(
                ingredient.name,
                int(math.ceil(ingredient.amount * craft_count)),
            )
        active.remove(item)
        produced = output * craft_count
        inventory[item] += produced
        steps.append(CraftStep(recipe.name, item, craft_count, produced))
        inventory[item] -= deficit

    normalized = {
        str(name): max(0, int(count))
        for name, count in targets.items()
        if int(count) > 0
    }
    for item, amount in sorted(normalized.items()):
        consume(item, amount)
    return HandCraftProjection(
        normalized,
        dict(sorted(needed_boundaries.items())),
        tuple(steps),
        {name: count for name, count in sorted(inventory.items()) if count > 0},
    )


def temporary_smelting_fuel(
    catalog: PrototypeCatalog,
    iron_plates: int,
    copper_plates: int,
) -> int:
    fuel = 0
    for input_item, output_item, amount in (
        ("iron-ore", "iron-plate", iron_plates),
        ("copper-ore", "copper-plate", copper_plates),
    ):
        input_spec = catalog.items.get(input_item)
        output_spec = catalog.items.get(output_item)
        batch_limit = min(
            input_spec.stack_size if input_spec is not None else 50,
            output_spec.stack_size if output_spec is not None else 100,
        )
        full_batches, remainder = divmod(max(0, int(amount)), batch_limit)
        fuel += full_batches * math.ceil(batch_limit / 10)
        if remainder:
            fuel += math.ceil(remainder / 10)
    return fuel


def temporary_furnace_positions_for_site(
    site: BootstrapSite,
    context: dict[str, Any],
) -> tuple[Position, ...]:
    hard = occupied_tiles(context)
    center_x = int(round(site.center.x))
    center_y = int(round(site.center.y))
    for row_offset in range(-32, 33, 4):
        positions = tuple(
            Position(center_x - 14 + index * 4, center_y + row_offset)
            for index in range(TEMPORARY_FURNACE_COUNT)
        )
        if all(
            point_in_site(value, site)
            and not (
                {
                    (x, y)
                    for x in range(int(value.x) - 1, int(value.x) + 2)
                    for y in range(int(value.y) - 1, int(value.y) + 2)
                }
                & hard
            )
            for value in positions
        ):
            return positions
    raise FreshBootstrapError("no temporary furnace row fits the selected site")


def burner_drill_position(context: dict[str, Any]) -> Position:
    samples = (context.get("resource_samples_by_name") or {}).get("coal", ())
    if not samples:
        raise FreshBootstrapError("survey has no coal for the burner seed")
    sample = Position.from_dict(samples[-1].get("position"))
    return Position(round(sample.x), round(sample.y))


def resource_patch_contract(
    site_context: dict[str, Any],
    name: str,
    position: Position,
) -> dict[str, Any]:
    candidates = []
    for patch in (site_context.get("resource_patches_by_name") or {}).get(name, ()):
        bounds = dict(patch.get("bounding_box") or {})
        left = float(bounds.get("left", bounds.get("left_top_x", math.inf)))
        top = float(bounds.get("top", bounds.get("left_top_y", math.inf)))
        right = float(bounds.get("right", bounds.get("right_bottom_x", -math.inf)))
        bottom = float(bounds.get("bottom", bounds.get("right_bottom_y", -math.inf)))
        if left <= position.x <= right and top <= position.y <= bottom:
            candidates.append(
                (
                    str(patch.get("id", "")),
                    {"left": left, "top": top, "right": right, "bottom": bottom},
                )
            )
    if not candidates:
        return {}
    patch_id, bounds = min(candidates, key=lambda value: value[0])
    return {"resource_patch_id": patch_id, "resource_patch_bounds": bounds}


def _prepare_inventory_build(
    mission: MissionState,
    bootstrap_id: str,
    bootstrap_inventory: dict[str, int],
    site: BootstrapSite,
    site_context: dict[str, Any],
    catalog: PrototypeCatalog,
    *,
    stage_suffix: str,
    plan_suffix: str,
    targets: dict[str, int],
    forced_plate_output: dict[str, int] | None,
    build_temporary_furnaces: bool,
    furnace_positions: tuple[Position, ...],
    clear_plan: PlanRevision | None,
    clear_wrecks: bool,
    material_sources: Iterable[dict[str, Any]],
) -> _InventoryBuild:
    projection_inventory = dict(bootstrap_inventory)
    if build_temporary_furnaces:
        projection_inventory["stone-furnace"] = max(
            0, projection_inventory.get("stone-furnace", 0) - 1
        )
        projection_inventory["burner-mining-drill"] = max(
            0, projection_inventory.get("burner-mining-drill", 0) - 1
        )
    # Raw ore asked for as ore is mined and kept, never smelted.
    held = dict(bootstrap_inventory)
    kept_ore = {
        name: max(0, int(targets.get(name, 0)) - int(held.get(name, 0)))
        for name in ("iron-ore", "copper-ore")
    }
    targets = {name: count for name, count in targets.items() if name not in kept_ore}
    projection = project_hand_crafting(
        catalog, targets, initial_inventory=projection_inventory
    )
    forced = Counter(
        {
            str(name): max(0, int(count))
            for name, count in (forced_plate_output or {}).items()
        }
    )
    iron_plates = projection.boundary_items.get("iron-plate", 0) + forced["iron-plate"]
    copper_plates = (
        projection.boundary_items.get("copper-plate", 0) + forced["copper-plate"]
    )
    projection = replace(
        projection,
        boundary_items={
            **projection.boundary_items,
            **{
                name: projection.boundary_items.get(name, 0) + count
                for name, count in forced.items()
                if count > 0
            },
        },
    )
    sources_by_item: dict[str, list[dict[str, Any]]] = {}
    for source in material_sources:
        item = str(source.get("item", ""))
        if item:
            sources_by_item.setdefault(item, []).append(dict(source))
    for item in sources_by_item:
        sources_by_item[item].sort(
            key=lambda value: (
                float(value.get("position", {}).get("y", 0)),
                float(value.get("position", {}).get("x", 0)),
                str(value.get("id", "")),
            )
        )
    iron_ore = 0 if sources_by_item.get("iron-plate") else iron_plates
    copper_ore = 0 if sources_by_item.get("copper-plate") else copper_plates
    mine_amounts = {
        "iron-plate": iron_plates - iron_ore,
        "copper-plate": copper_plates - copper_ore,
        "iron-ore": iron_ore + kept_ore["iron-ore"],
        "copper-ore": copper_ore + kept_ore["copper-ore"],
        "stone": projection.boundary_items.get("stone", 0)
        + ((TEMPORARY_FURNACE_COUNT - 1) * 5 if build_temporary_furnaces else 0),
        "coal": projection.boundary_items.get("coal", 0)
        + temporary_smelting_fuel(catalog, iron_ore, copper_ore)
        + (8 if build_temporary_furnaces else 0),
    }
    action_prefix = "bootstrap-" + "".join(
        value if value.isalnum() or value == "-" else "-" for value in plan_suffix
    ).strip("-")
    return _InventoryBuild(
        mission,
        bootstrap_id,
        mission_stage(mission, stage_suffix),
        stage_suffix,
        plan_suffix,
        action_prefix,
        site,
        site_context,
        catalog,
        projection,
        iron_ore,
        copper_ore,
        mine_amounts,
        sources_by_item,
        build_temporary_furnaces,
        furnace_positions,
        clear_plan,
        clear_wrecks,
        [],
        [],
        Counter(),
    )


def _resource_position(build: _InventoryBuild, name: str, offset: int = 0) -> Position:
    samples = (build.site_context.get("resource_samples_by_name") or {}).get(name, ())
    if not samples:
        raise FreshBootstrapError(f"survey has no {name} mining sample")
    return Position.from_dict(samples[min(offset, len(samples) - 1)].get("position"))


def _emit_material_acquisition(build: _InventoryBuild) -> None:
    previous_mining = ""
    for item, amount in sorted(build.mine_amounts.items()):
        if amount <= 0:
            continue
        sources = build.sources_by_item.get(item, [])
        if sources:
            rates = [
                max(0.0, float(value.get("rate_per_minute", 0))) for value in sources
            ]
            total_rate = sum(rates)
            if total_rate <= 0:
                rates = [1.0 for _ in sources]
                total_rate = float(len(sources))
            allocations = [math.floor(amount * rate / total_rate) for rate in rates]
            for index in range(amount - sum(allocations)):
                allocations[index % len(allocations)] += 1
            for source_index, (source, allocation) in enumerate(
                zip(sources, allocations, strict=True), 1
            ):
                if allocation <= 0:
                    continue
                position = Position.from_dict(source.get("position"))
                source_id = str(source.get("id", source_index))
                action = PlanAction(
                    f"{build.action_prefix}-withdraw-{item}-{source_index:02d}",
                    "transfer_inventory",
                    (
                        f"Withdraw {allocation} {item} from registered material "
                        "production."
                    ),
                    {
                        "bootstrap_id": build.bootstrap_id,
                        "bootstrap_phase": build.stage_suffix,
                        "position": position.to_dict(),
                        "source_kind": "entity",
                        "source_entity": str(source.get("entity", "wooden-chest")),
                        "source_position": position.to_dict(),
                        "source_inventory": "chest",
                        "destination_kind": "worker",
                        "items": {item: allocation},
                        "wait_for_items": True,
                        "source_endpoint_id": source_id,
                    },
                    depends_on=((previous_mining,) if previous_mining else ()),
                    idempotency_key=(
                        f"{build.mission.spec.id}:{build.stage.id}:"
                        f"{build.plan_suffix}:withdraw:{item}:{source_id}"
                    ),
                )
                build.actions.append(action)
                previous_mining = action.id
            continue
        position = _resource_position(build, item)
        action = PlanAction(
            f"{build.action_prefix}-mine-{item}",
            "mine_entity",
            f"Physically hand-mine {amount} {item}.",
            {
                "bootstrap_id": build.bootstrap_id,
                "bootstrap_phase": build.stage_suffix,
                "entity": item,
                "resource": item,
                "item": item,
                "amount": amount,
                "position": position.to_dict(),
                **resource_patch_contract(build.site_context, item, position),
            },
            depends_on=((previous_mining,) if previous_mining else ()),
            idempotency_key=(
                f"{build.mission.spec.id}:{build.stage.id}:"
                f"{build.plan_suffix}:mine:{item}"
            ),
        )
        build.actions.append(action)
        previous_mining = action.id


def _emit_natural_clearance(build: _InventoryBuild) -> None:
    needed_wood = build.projection.boundary_items.get("wood", 0)
    sorted_trees = sorted(
        (
            value
            for value in build.site_context.get("blockers", ())
            if str(value.get("type", "")) == "tree"
        ),
        # Nearest to the site first: the survey can list trees hundreds of
        # tiles apart, and the worker has to walk to each one.
        key=lambda value: (
            round(
                distance(
                    build.site.center,
                    Position.from_dict(value.get("position")),
                ),
                3,
            ),
            float(value.get("position", {}).get("y", 0)),
            float(value.get("position", {}).get("x", 0)),
            str(value.get("name", "")),
            int(value.get("unit_number", 0) or 0),
        ),
    )
    power_obstacles = (
        natural_obstacles_for_plan(
            build.clear_plan,
            build.site_context,
            build.catalog,
            include_wrecks=build.clear_wrecks,
        )
        if build.clear_plan is not None
        else ()
    )
    selected = {natural_key(value): value for value in power_obstacles}
    if needed_wood > 0 and build.clear_plan is None:
        if not sorted_trees:
            raise FreshBootstrapError(
                f"survey exposes no usable trees for {needed_wood} wood"
            )
        first_tree = sorted_trees[0]
        build.actions.append(
            PlanAction(
                f"{build.action_prefix}-gather-wood",
                "mine_entity",
                f"Physically gather {needed_wood} wood from surveyed trees.",
                {
                    "bootstrap_id": build.bootstrap_id,
                    "bootstrap_phase": build.stage_suffix,
                    "entity": str(first_tree.get("name", "")),
                    "unit_number": int(first_tree.get("unit_number", 0) or 0),
                    "item": "wood",
                    "amount": needed_wood,
                    "position": Position.from_dict(
                        first_tree.get("position")
                    ).to_dict(),
                    "natural_targets": [
                        {
                            "entity": str(value.get("name", "")),
                            "unit_number": int(value.get("unit_number", 0) or 0),
                            "type": "tree",
                            "position": Position.from_dict(
                                value.get("position")
                            ).to_dict(),
                        }
                        for value in sorted_trees
                    ],
                },
                idempotency_key=(
                    f"{build.mission.spec.id}:{build.stage.id}:{build.plan_suffix}:wood"
                ),
            )
        )
    else:
        guaranteed_wood = sum(
            guaranteed_natural_output(value, "wood")
            for value in selected.values()
            if str(value.get("type", "")) == "tree"
        )
        for tree in sorted_trees:
            if guaranteed_wood >= needed_wood:
                break
            key = natural_key(tree)
            if key in selected:
                continue
            selected[key] = tree
            guaranteed_wood += guaranteed_natural_output(tree, "wood")
        if guaranteed_wood < needed_wood:
            raise FreshBootstrapError(
                f"surveyed trees guarantee {guaranteed_wood} of "
                f"{needed_wood} required wood"
            )
    _emit_selected_natural(build, selected)


def _emit_selected_natural(
    build: _InventoryBuild,
    selected: dict[str, dict[str, Any]],
) -> None:
    ordered = sorted(
        selected.values(),
        key=lambda value: (
            float(value.get("position", {}).get("y", 0)),
            float(value.get("position", {}).get("x", 0)),
            str(value.get("name", "")),
            int(value.get("unit_number", 0) or 0),
        ),
    )
    for index, natural in enumerate(ordered, 1):
        is_tree = str(natural.get("type", "")) == "tree"
        is_wreck = is_removable_wreck(natural)
        item = "wood" if is_tree else "stone"
        output_amount = max(1, guaranteed_natural_output(natural, item))
        payload: dict[str, Any] = {
            "bootstrap_id": build.bootstrap_id,
            "bootstrap_phase": build.stage_suffix,
            "entity": str(natural.get("name", "")),
            "unit_number": int(natural.get("unit_number", 0) or 0),
            "amount": output_amount,
            "position": Position.from_dict(natural.get("position")).to_dict(),
        }
        if is_wreck:
            payload["remove_only"] = True
            payload["neutral_wreck"] = True
        else:
            payload["item"] = item
        build.actions.append(
            PlanAction(
                f"{build.action_prefix}-clear-natural-{index:03d}",
                "mine_entity",
                (
                    "Physically clear one approved neutral crash-site wreck."
                    if is_wreck
                    else "Physically clear one approved natural bootstrap obstacle."
                ),
                payload,
                idempotency_key=(
                    f"{build.mission.spec.id}:{build.stage.id}:"
                    f"{build.plan_suffix}:natural:{natural_key(natural)}"
                ),
            )
        )


def _emit_temporary_infrastructure(build: _InventoryBuild) -> list[str]:
    craft_furnaces: PlanAction | None = None
    if build.build_temporary_furnaces:
        build.furnace_positions = temporary_furnace_positions_for_site(
            build.site, build.site_context
        )
        craft_furnaces = PlanAction(
            f"{build.action_prefix}-craft-temporary-furnaces",
            "hand_craft",
            "Hand-craft the temporary burner-smelting bank.",
            {
                "bootstrap_id": build.bootstrap_id,
                "bootstrap_phase": build.stage_suffix,
                "recipe": "stone-furnace",
                "item": "stone-furnace",
                "count": TEMPORARY_FURNACE_COUNT - 1,
                "amount": TEMPORARY_FURNACE_COUNT - 1,
                "position": build.site.center.to_dict(),
            },
            idempotency_key=(
                f"{build.mission.spec.id}:{build.stage.id}:"
                f"{build.plan_suffix}:craft-temp-furnaces"
            ),
        )
        build.actions.append(craft_furnaces)
    elif (
        build.iron_ore_to_smelt > 0 or build.copper_ore_to_smelt > 0
    ) and not build.furnace_positions:
        raise FreshBootstrapError(
            "physical inventory preparation requires the persisted temporary "
            "furnace positions"
        )
    furnace_build_ids: list[str] = []
    positions = build.furnace_positions if build.build_temporary_furnaces else ()
    for index, position in enumerate(positions, 1):
        action_id = f"{build.action_prefix}-build-furnace-{index:02d}"
        build.actions.append(
            PlanAction(
                action_id,
                "build",
                "Build a temporary physical stone furnace.",
                {
                    "bootstrap_id": build.bootstrap_id,
                    "bootstrap_phase": build.stage_suffix,
                    "entity": "stone-furnace",
                    "item": "stone-furnace",
                    "position": position.to_dict(),
                    "direction": Direction.NORTH,
                    "template_id": "furnace-row-v1",
                    "template_role": "temporary-furnace",
                },
                depends_on=((craft_furnaces.id,) if index > 1 else ()),
                idempotency_key=(
                    f"{build.mission.spec.id}:{build.stage.id}:"
                    f"{build.plan_suffix}:furnace:{index}"
                ),
            )
        )
        build.previews.append(
            {
                "name": "stone-furnace",
                "position": position.to_dict(),
                "direction": Direction.NORTH,
                "role": "temporary-furnace",
            }
        )
        furnace_build_ids.append(action_id)
        build.required["stone-furnace"] += 1
    if build.build_temporary_furnaces:
        _emit_burner_seed(build)
    return furnace_build_ids


def _emit_burner_seed(build: _InventoryBuild) -> None:
    position = burner_drill_position(build.site_context)
    drill_action = PlanAction(
        f"{build.action_prefix}-build-burner-drill",
        "build",
        "Place the live Freeplay burner mining drill as the starter seed.",
        {
            "bootstrap_id": build.bootstrap_id,
            "bootstrap_phase": build.stage_suffix,
            "entity": "burner-mining-drill",
            "item": "burner-mining-drill",
            "position": position.to_dict(),
            "direction": Direction.EAST,
            "template_role": "burner-seed",
        },
        idempotency_key=(
            f"{build.mission.spec.id}:{build.stage.id}:{build.plan_suffix}:burner-seed"
        ),
    )
    build.actions.append(drill_action)
    build.previews.append(
        {
            "name": "burner-mining-drill",
            "position": position.to_dict(),
            "direction": Direction.EAST,
            "role": "burner-seed",
        }
    )
    build.required["burner-mining-drill"] += 1
    build.actions.append(
        PlanAction(
            f"{build.action_prefix}-fuel-burner-drill",
            "transfer_inventory",
            "Fuel the physical burner mining seed.",
            {
                "bootstrap_id": build.bootstrap_id,
                "bootstrap_phase": build.stage_suffix,
                "position": position.to_dict(),
                "source_kind": "worker",
                "destination_kind": "entity",
                "destination_entity": "burner-mining-drill",
                "destination_position": position.to_dict(),
                "destination_inventory": "fuel",
                "items": {"coal": 8},
            },
            depends_on=(drill_action.id,),
            idempotency_key=(
                f"{build.mission.spec.id}:{build.stage.id}:"
                f"{build.plan_suffix}:fuel-burner-seed"
            ),
        )
    )


def _emit_smelting_batches(
    build: _InventoryBuild,
    furnace_build_ids: list[str],
) -> None:
    for item, total in (
        ("iron-ore", build.iron_ore_to_smelt),
        ("copper-ore", build.copper_ore_to_smelt),
    ):
        output_item = "iron-plate" if item == "iron-ore" else "copper-plate"
        input_spec = build.catalog.items.get(item)
        output_spec = build.catalog.items.get(output_item)
        batch_limit = min(
            input_spec.stack_size if input_spec is not None else 50,
            output_spec.stack_size if output_spec is not None else 100,
        )
        remaining = total
        cycle = 0
        prior_unload_by_furnace: dict[int, str] = {}
        while remaining > 0:
            cycle += 1
            cycle_unloads: list[PlanAction] = []
            for furnace_index, position in enumerate(build.furnace_positions, 1):
                amount = min(batch_limit, remaining)
                if amount <= 0:
                    break
                suffix = f"{item}-{cycle:02d}-{furnace_index:02d}"
                load_id = f"{build.action_prefix}-load-{suffix}"
                fuel_id = f"{build.action_prefix}-fuel-{suffix}"
                unload_id = f"{build.action_prefix}-unload-{suffix}"
                dependencies: list[str] = []
                if furnace_build_ids:
                    dependencies.append(furnace_build_ids[furnace_index - 1])
                if furnace_index in prior_unload_by_furnace:
                    dependencies.append(prior_unload_by_furnace[furnace_index])
                build.actions.append(
                    PlanAction(
                        load_id,
                        "transfer_inventory",
                        f"Load {amount} {item} into a physical furnace.",
                        _furnace_transfer_payload(build, position, item, amount),
                        depends_on=tuple(dependencies),
                        idempotency_key=(
                            f"{build.mission.spec.id}:{build.stage.id}:"
                            f"{build.plan_suffix}:load:{suffix}"
                        ),
                    )
                )
                build.actions.append(
                    PlanAction(
                        fuel_id,
                        "transfer_inventory",
                        "Fuel the temporary furnace for its approved batch.",
                        _furnace_fuel_payload(build, position, amount),
                        depends_on=(load_id,),
                        idempotency_key=(
                            f"{build.mission.spec.id}:{build.stage.id}:"
                            f"{build.plan_suffix}:fuel:{suffix}"
                        ),
                    )
                )
                cycle_unloads.append(
                    PlanAction(
                        unload_id,
                        "transfer_inventory",
                        f"Collect {amount} physically smelted {output_item}.",
                        _furnace_unload_payload(build, position, output_item, amount),
                        depends_on=(fuel_id,),
                        idempotency_key=(
                            f"{build.mission.spec.id}:{build.stage.id}:"
                            f"{build.plan_suffix}:unload:{suffix}"
                        ),
                    )
                )
                prior_unload_by_furnace[furnace_index] = unload_id
                remaining -= amount
            build.actions.extend(cycle_unloads)


def _furnace_transfer_payload(
    build: _InventoryBuild,
    position: Position,
    item: str,
    amount: int,
) -> dict[str, Any]:
    return {
        "bootstrap_id": build.bootstrap_id,
        "bootstrap_phase": build.stage_suffix,
        "position": position.to_dict(),
        "source_kind": "worker",
        "destination_kind": "entity",
        "destination_entity": "stone-furnace",
        "destination_position": position.to_dict(),
        "destination_inventory": "furnace-source",
        "items": {item: amount},
    }


def _furnace_fuel_payload(
    build: _InventoryBuild,
    position: Position,
    amount: int,
) -> dict[str, Any]:
    payload = _furnace_transfer_payload(build, position, "coal", math.ceil(amount / 10))
    payload["destination_inventory"] = "fuel"
    return payload


def _furnace_unload_payload(
    build: _InventoryBuild,
    position: Position,
    output_item: str,
    amount: int,
) -> dict[str, Any]:
    return {
        "bootstrap_id": build.bootstrap_id,
        "bootstrap_phase": build.stage_suffix,
        "position": position.to_dict(),
        "source_kind": "entity",
        "source_entity": "stone-furnace",
        "source_position": position.to_dict(),
        "source_inventory": "furnace-result",
        "destination_kind": "worker",
        "items": {output_item: amount},
        "wait_for_items": True,
    }


def _emit_crafting_and_transfers(
    build: _InventoryBuild,
    terminal_transfers: tuple[dict[str, Any], ...],
) -> None:
    previous_craft = ""
    for index, step in enumerate(build.projection.steps, 1):
        action = PlanAction(
            f"{build.action_prefix}-craft-{index:04d}-{step.item}",
            "hand_craft",
            f"Hand-craft {step.output_amount} {step.item}.",
            {
                "bootstrap_id": build.bootstrap_id,
                "bootstrap_phase": build.stage_suffix,
                "recipe": step.recipe,
                "item": step.item,
                "count": step.craft_count,
                "amount": step.output_amount,
                "position": build.site.center.to_dict(),
            },
            depends_on=((previous_craft,) if previous_craft else ()),
            idempotency_key=(
                f"{build.mission.spec.id}:{build.stage.id}:"
                f"{build.plan_suffix}:craft:{index}:{step.recipe}"
            ),
        )
        build.actions.append(action)
        previous_craft = action.id
    previous_transfer = previous_craft
    for index, transfer in enumerate(terminal_transfers, 1):
        items = {
            str(name): max(0, int(count))
            for name, count in (transfer.get("items") or {}).items()
            if int(count) > 0
        }
        if not items:
            continue
        position = Position.from_dict(
            transfer.get("destination_position") or transfer.get("position")
        )
        action = PlanAction(
            f"{build.action_prefix}-terminal-transfer-{index:02d}",
            "transfer_inventory",
            str(
                transfer.get("description")
                or "Transfer the approved bootstrap phase stock."
            ),
            {
                "bootstrap_id": build.bootstrap_id,
                "bootstrap_phase": build.stage_suffix,
                "position": position.to_dict(),
                "source_kind": "worker",
                "destination_kind": "entity",
                "destination_entity": str(transfer.get("destination_entity", "")),
                "destination_position": position.to_dict(),
                "destination_inventory": str(
                    transfer.get("destination_inventory", "chest")
                ),
                "items": items,
                "wait_for_items": bool(transfer.get("wait_for_items", False)),
            },
            depends_on=((previous_transfer,) if previous_transfer else ()),
            idempotency_key=(
                f"{build.mission.spec.id}:{build.stage.id}:"
                f"{build.plan_suffix}:terminal-transfer:{index}"
            ),
        )
        build.actions.append(action)
        previous_transfer = action.id


def _finalize_inventory_plan(
    build: _InventoryBuild,
    *,
    world_profile_fingerprint: str,
    seed: int,
    title: str,
    summary: str,
) -> PlanRevision:
    if build.actions:
        build.actions[0] = replace(
            build.actions[0],
            payload={
                **build.actions[0].payload,
                "bootstrap_selected_site": build.site.to_dict(),
                "bootstrap_patch_ids": list(build.site.resource_patch_ids),
            },
        )
    ir = ir_from_build_actions(
        f"fresh-{build.plan_suffix}",
        build.actions,
        build.catalog,
        build.mission.capability_fingerprint,
    )
    registry = GeometryTemplateRegistry.load_default()
    contract = make_layout_contract(
        ir,
        registry,
        (),
        capability_fingerprint=build.mission.capability_fingerprint,
        world_profile_fingerprint=world_profile_fingerprint,
        site_context=build.site_context,
        seed=seed,
        production_core_bounds=dict(build.site.bounds),
        catalog=build.catalog,
    )
    return bootstrap_plan(
        build.mission,
        build.stage,
        build.plan_suffix,
        tuple(build.actions),
        anchor=build.site.center,
        title=title,
        summary=summary,
        entity_previews=tuple(build.previews),
        required_items=dict(build.required),
        layout_contract=contract,
    )


def inventory_preparation_plan(
    mission: MissionState,
    bootstrap_id: str,
    bootstrap_inventory: dict[str, int],
    site: BootstrapSite,
    site_context: dict[str, Any],
    catalog: PrototypeCatalog,
    *,
    stage_suffix: str,
    plan_suffix: str,
    targets: dict[str, int],
    world_profile_fingerprint: str,
    seed: int,
    forced_plate_output: dict[str, int] | None = None,
    build_temporary_furnaces: bool = False,
    furnace_positions: tuple[Position, ...] = (),
    clear_plan: PlanRevision | None = None,
    clear_wrecks: bool = False,
    material_sources: Iterable[dict[str, Any]] = (),
    terminal_transfers: tuple[dict[str, Any], ...] = (),
    title: str = "Physical bootstrap inventory preparation",
    summary: str = (
        "Physically gather, smelt, and hand-craft the approved phase stock."
    ),
) -> tuple[PlanRevision, HandCraftProjection]:
    build = _prepare_inventory_build(
        mission,
        bootstrap_id,
        bootstrap_inventory,
        site,
        site_context,
        catalog,
        stage_suffix=stage_suffix,
        plan_suffix=plan_suffix,
        targets=targets,
        forced_plate_output=forced_plate_output,
        build_temporary_furnaces=build_temporary_furnaces,
        furnace_positions=furnace_positions,
        clear_plan=clear_plan,
        clear_wrecks=clear_wrecks,
        material_sources=material_sources,
    )
    _emit_material_acquisition(build)
    _emit_natural_clearance(build)
    furnace_build_ids = _emit_temporary_infrastructure(build)
    _emit_smelting_batches(build, furnace_build_ids)
    _emit_crafting_and_transfers(build, terminal_transfers)
    plan = _finalize_inventory_plan(
        build,
        world_profile_fingerprint=world_profile_fingerprint,
        seed=seed,
        title=title,
        summary=summary,
    )
    return plan, build.projection


def temporary_furnace_positions(plan: PlanRevision) -> tuple[Position, ...]:
    return tuple(
        Position.from_dict(preview.get("position"))
        for preview in plan.entity_previews
        if preview.get("name") == "stone-furnace"
        and preview.get("role") == "temporary-furnace"
    )
