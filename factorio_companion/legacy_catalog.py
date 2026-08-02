from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from factorio_companion.domain.factory import (
    CatalogEntry,
    CatalogLedger,
    CatalogProfile,
    CatalogTarget,
    LegacyPrototypeMap,
)
from factorio_companion.domain.technology import (
    TechnologySpec,
)

DEFAULT_PROFILE_PATH = (
    Path(__file__).with_name("data") / "base-1.0.0-catalog.json"
)
PRE_SPACE_SCIENCE = {
    "automation-science-pack",
    "logistic-science-pack",
    "military-science-pack",
    "chemical-science-pack",
    "production-science-pack",
    "utility-science-pack",
}
CORRIDOR_ITEMS = {
    "transport-belt",
    "fast-transport-belt",
    "express-transport-belt",
    "underground-belt",
    "fast-underground-belt",
    "express-underground-belt",
    "splitter",
    "fast-splitter",
    "express-splitter",
    "pipe",
    "pipe-to-ground",
    "rail",
    "rail-signal",
    "rail-chain-signal",
    "small-electric-pole",
    "medium-electric-pole",
    "big-electric-pole",
    "substation",
}
UNIQUE_ITEMS = {
    "artillery-wagon",
    "car",
    "cargo-wagon",
    "fluid-wagon",
    "locomotive",
    "rocket-silo",
    "satellite",
    "spidertron",
    "tank",
}
UNIQUE_GROUP_HINTS = {
    "armor",
    "equipment",
    "gun",
    "vehicle",
}
CONSUMABLE_GROUP_HINTS = {
    "ammo",
    "capsule",
    "combat",
}
CONSUMABLE_ITEMS = {
    "cliff-explosives",
    "concrete",
    "explosives",
    "hazard-concrete",
    "landfill",
    "refined-concrete",
    "refined-hazard-concrete",
    "repair-pack",
    "stone-wall",
}
MILITARY_ITEM_HINTS = {
    "ammo",
    "artillery",
    "atomic-bomb",
    "cannon-shell",
    "capsule",
    "combat-shotgun",
    "defender",
    "destroyer",
    "discharge-defense",
    "flamethrower",
    "grenade",
    "gun-turret",
    "land-mine",
    "laser-turret",
    "military-science-pack",
    "personal-laser-defense",
    "piercing",
    "poison",
    "rocket-launcher",
    "shotgun",
    "slowdown",
    "submachine-gun",
    "tank",
    "uranium-rounds",
}


class LegacyCatalogError(ValueError):
    pass


@dataclass(frozen=True)
class CatalogBatch:
    id: str
    catalog_id: str
    item: str
    recipe: str
    amount: int
    permission_class: str
    mechanic_family: str
    behavior_check: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "catalog_id": self.catalog_id,
            "item": self.item,
            "recipe": self.recipe,
            "amount": self.amount,
            "permission_class": self.permission_class,
            "mechanic_family": self.mechanic_family,
            "behavior_check": self.behavior_check,
        }


class LegacyCatalog:
    def __init__(self, profile: CatalogProfile):
        self.profile = profile
        self.entries = {
            entry.legacy_name: entry
            for entry in sorted(
                profile.entries,
                key=lambda value: value.legacy_name,
            )
        }
        self._validate_profile()

    @classmethod
    def load(
        cls,
        path: str | Path = DEFAULT_PROFILE_PATH,
    ) -> LegacyCatalog:
        source = Path(path)
        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise LegacyCatalogError(
                f"legacy catalog manifest does not exist: {source}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise LegacyCatalogError(
                f"legacy catalog manifest is invalid JSON: {source}"
            ) from exc
        return cls(CatalogProfile.from_dict(payload))

    def bind_runtime(
        self,
        catalog: dict[str, Any],
        technologies: Iterable[TechnologySpec | dict[str, Any]] = (),
    ) -> LegacyCatalog:
        items = {
            str(value.get("name", "")): dict(value)
            for value in catalog.get("items", [])
            if value.get("name")
        }
        recipes = {
            str(value.get("name", "")): dict(value)
            for value in catalog.get("recipes", [])
            if value.get("name")
        }
        technology_names = {
            (
                value.name
                if isinstance(value, TechnologySpec)
                else str(value.get("name", ""))
            )
            for value in technologies
        }
        item_mappings = {
            mapping.legacy_name: mapping
            for mapping in self.profile.item_mappings
        }
        technology_mappings = {
            mapping.legacy_name: mapping
            for mapping in self.profile.technology_mappings
        }
        bound_entries: list[CatalogEntry] = []
        missing: list[str] = []
        for entry in self.profile.entries:
            mapping = item_mappings.get(entry.legacy_name)
            current_name = (
                mapping.current_name
                if mapping is not None
                else entry.current_name or entry.legacy_name
            )
            current_recipe = entry.recipe
            if current_recipe not in recipes:
                if current_name in recipes:
                    current_recipe = current_name
                elif mapping is not None and mapping.current_name in recipes:
                    current_recipe = mapping.current_name
            if current_name not in items:
                missing.append(
                    f"item {entry.legacy_name}->{current_name}"
                )
                continue
            if current_recipe not in recipes:
                missing.append(
                    f"recipe {entry.recipe}->{current_recipe}"
                )
                continue
            item = items[current_name]
            mapped_technologies = tuple(
                technology_mappings.get(name, _identity_mapping(name, "technology")).current_name
                for name in entry.technologies
            )
            unknown_technologies = [
                name
                for name in mapped_technologies
                if technology_names and name not in technology_names
            ]
            if unknown_technologies:
                missing.append(
                    f"technology {entry.legacy_name}: "
                    f"{', '.join(unknown_technologies)}"
                )
                continue
            bound_entries.append(
                replace(
                    entry,
                    current_name=current_name,
                    recipe=current_recipe,
                    technologies=mapped_technologies,
                    item_group=str(
                        item.get("subgroup")
                        or item.get("group")
                        or entry.item_group
                    ),
                    stack_size=max(
                        1,
                        int(item.get("stack_size", entry.stack_size)),
                    ),
                    mapping_kind=(
                        mapping.mapping_kind
                        if mapping is not None
                        else entry.mapping_kind
                    ),
                    behavior_check=(
                        mapping.behavior_check
                        if mapping is not None
                        and mapping.behavior_check
                        else entry.behavior_check
                    ),
                )
            )
        if missing:
            raise LegacyCatalogError(
                "legacy catalog has unmapped runtime prototypes: "
                + "; ".join(sorted(missing))
            )
        mapped_finite = tuple(
            technology_mappings.get(
                name,
                _identity_mapping(name, "technology"),
            ).current_name
            for name in self.profile.finite_technologies
        )
        if technology_names:
            unknown = sorted(set(mapped_finite) - technology_names)
            if unknown:
                raise LegacyCatalogError(
                    "legacy finite technologies have no runtime mapping: "
                    + ", ".join(unknown)
                )
        profile = replace(
            self.profile,
            entries=tuple(bound_entries),
            finite_technologies=mapped_finite,
            declared_hash="",
        )
        return LegacyCatalog(profile)

    def targets(
        self,
        *,
        downstream_demand: dict[str, float] | None = None,
        include_military: bool = True,
    ) -> tuple[CatalogTarget, ...]:
        demand = downstream_demand or {}
        return tuple(
            self._target(entry, demand)
            for entry in self.entries.values()
            if include_military or not entry.military
        )

    def initialize_ledger(
        self,
        mission_id: str,
        *,
        downstream_demand: dict[str, float] | None = None,
        include_military: bool = True,
    ) -> CatalogLedger:
        return CatalogLedger(
            mission_id=mission_id,
            profile_id=self.profile.id,
            profile_hash=self.profile.manifest_hash,
            targets=self.targets(
                downstream_demand=downstream_demand,
                include_military=include_military,
            ),
        )

    def update_ledger(
        self,
        ledger: CatalogLedger,
        *,
        current_stock: dict[str, int],
        produced_totals: dict[str, int],
        measured_rates: dict[str, float] | None = None,
        behavior_checks: dict[str, bool] | None = None,
        researched_technologies: Iterable[str] = (),
        launch_count: int | None = None,
        final_launch_tick: int | None = None,
    ) -> CatalogLedger:
        if ledger.profile_hash != self.profile.manifest_hash:
            raise LegacyCatalogError(
                "catalog ledger does not match the active manifest hash"
            )
        rates = measured_rates or {}
        checks = {
            **ledger.behavior_checks,
            **(behavior_checks or {}),
        }
        completed: list[str] = []
        for target in ledger.targets:
            produced = int(produced_totals.get(target.item, 0))
            stocked = int(current_stock.get(target.item, 0))
            enough_stock = (
                target.stock_amount <= 0
                or stocked >= target.stock_amount
            )
            enough_rate = (
                target.minimum_rate_per_minute <= 0
                or float(rates.get(target.item, 0))
                >= target.minimum_rate_per_minute
            )
            behavior_ok = (
                not target.behavior_check
                or bool(checks.get(target.behavior_check, False))
            )
            if produced > 0 and enough_stock and enough_rate and behavior_ok:
                completed.append(target.catalog_id or target.item)
        complete = len(completed) == len(ledger.targets)
        return replace(
            ledger,
            current_stock={
                str(name): int(value)
                for name, value in current_stock.items()
            },
            produced_totals={
                str(name): int(value)
                for name, value in produced_totals.items()
            },
            behavior_checks=checks,
            researched_technologies=tuple(
                sorted(set(str(value) for value in researched_technologies))
            ),
            completed_items=tuple(sorted(completed)),
            launch_count=(
                ledger.launch_count
                if launch_count is None
                else int(launch_count)
            ),
            final_launch_tick=(
                ledger.final_launch_tick
                if final_launch_tick is None
                else int(final_launch_tick)
            ),
            status="complete" if complete else "working",
        )

    def pending_batches(
        self,
        ledger: CatalogLedger,
        *,
        limit: int = 25,
    ) -> tuple[CatalogBatch, ...]:
        completed = set(ledger.completed_items)
        target_by_id = {
            target.catalog_id or target.item: target
            for target in ledger.targets
        }
        result: list[CatalogBatch] = []
        for entry in self.entries.values():
            if entry.legacy_name in completed:
                continue
            target = target_by_id.get(entry.legacy_name)
            if target is None:
                continue
            missing = max(
                1,
                target.stock_amount
                - int(ledger.current_stock.get(entry.current_name, 0)),
            )
            result.append(
                CatalogBatch(
                    id=(
                        f"{ledger.mission_id}:catalog:"
                        f"{len(result):04d}:{entry.current_name}"
                    ),
                    catalog_id=entry.legacy_name,
                    item=entry.current_name,
                    recipe=entry.recipe,
                    amount=missing,
                    permission_class=target.permission_class,
                    mechanic_family=entry.mechanic_family,
                    behavior_check=target.behavior_check,
                )
            )
            if len(result) >= max(1, min(100, int(limit))):
                break
        return tuple(result)

    def finite_research_plan(
        self,
        technologies: Iterable[TechnologySpec],
        *,
        include_military: bool,
    ) -> tuple[str, ...]:
        by_name = {technology.name: technology for technology in technologies}
        requested = [
            name
            for name in self.profile.finite_technologies
            if name in by_name
            and not by_name[name].researched
            and (include_military or not by_name[name].military)
        ]
        visiting: set[str] = set()
        visited: set[str] = set()
        order: list[str] = []

        def visit(name: str) -> None:
            technology = by_name.get(name)
            if technology is None or technology.researched or name in visited:
                return
            if name in visiting:
                raise LegacyCatalogError(
                    f"technology prerequisite cycle includes {name}"
                )
            visiting.add(name)
            for prerequisite in sorted(technology.prerequisites):
                visit(prerequisite)
            visiting.remove(name)
            visited.add(name)
            order.append(name)

        for name in requested:
            visit(name)
        return tuple(order)

    def legacy_science_bill(
        self,
        runtime_technologies: Iterable[TechnologySpec],
        *,
        include_military: bool,
    ) -> dict[str, float]:
        """Return the exact finite 1.0 science bill still owed at runtime."""
        runtime = {
            technology.name: technology
            for technology in runtime_technologies
        }
        mappings = {
            mapping.legacy_name: mapping.current_name
            for mapping in self.profile.technology_mappings
        }
        bill: dict[str, float] = {}
        for technology in self.profile.legacy_technologies:
            if technology.military and not include_military:
                continue
            current_name = mappings.get(
                technology.name,
                technology.name,
            )
            current = runtime.get(current_name)
            if current is not None and current.researched:
                continue
            for science, amount in technology.science_ingredients.items():
                bill[science] = bill.get(science, 0.0) + (
                    max(0.0, technology.unit_count)
                    * max(0.0, float(amount))
                )
        return dict(sorted(bill.items()))

    def required_legacy_launches(
        self,
        runtime_technologies: Iterable[TechnologySpec],
        *,
        include_military: bool,
        science_per_launch: int = 1000,
    ) -> int:
        if science_per_launch <= 0:
            raise LegacyCatalogError(
                "science per launch must be positive"
            )
        space_science = self.legacy_science_bill(
            runtime_technologies,
            include_military=include_military,
        ).get("space-science-pack", 0.0)
        return max(1, math.ceil(space_science / science_per_launch))

    @staticmethod
    def targets_hash(targets: Iterable[CatalogTarget]) -> str:
        encoded = json.dumps(
            [target.to_dict() for target in targets],
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def research_hash(technologies: Iterable[str]) -> str:
        encoded = json.dumps(
            list(technologies),
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _target(
        self,
        entry: CatalogEntry,
        demand: dict[str, float],
    ) -> CatalogTarget:
        item = entry.current_name
        stock_class = entry.stock_class or classify_stock(entry)
        permission = "military" if entry.military else "construction"
        if item in PRE_SPACE_SCIENCE:
            return CatalogTarget(
                item=item,
                target_kind="rate",
                catalog_id=entry.legacy_name,
                stock_amount=max(entry.stack_size, 120),
                target_rate_per_minute=60.0,
                minimum_rate_per_minute=54.0,
                stock_class="science",
                behavior_check=entry.behavior_check,
                permission_class=permission,
            )
        approved_rate = max(0.0, float(demand.get(item, 0))) * 1.25
        if approved_rate > 0:
            amount = math.ceil(approved_rate * 2)
            amount = max(entry.stack_size, amount)
            amount = min(entry.stack_size * 10, amount)
            return CatalogTarget(
                item=item,
                target_kind="rate-stock",
                catalog_id=entry.legacy_name,
                stock_amount=amount,
                target_rate_per_minute=approved_rate,
                minimum_rate_per_minute=approved_rate * 0.9,
                stock_class="intermediate",
                behavior_check=entry.behavior_check,
                permission_class=permission,
            )
        multiplier = {
            "corridor": 10,
            "general": 2,
            "consumable": 5,
        }.get(stock_class)
        if multiplier is not None:
            amount = entry.stack_size * multiplier
        elif stock_class == "module":
            amount = 10
        else:
            amount = 1
        return CatalogTarget(
            item=item,
            target_kind="stock",
            catalog_id=entry.legacy_name,
            stock_amount=amount,
            stock_class=stock_class,
            behavior_check=entry.behavior_check,
            permission_class=permission,
        )

    def _validate_profile(self) -> None:
        if not self.profile.id:
            raise LegacyCatalogError("catalog profile ID is required")
        if self.profile.difficulty != "normal":
            raise LegacyCatalogError(
                "the legacy campaign supports normal recipe difficulty only"
            )
        if not self.profile.entries:
            raise LegacyCatalogError(
                "legacy catalog must contain at least one craftable item"
            )
        names = [entry.legacy_name for entry in self.profile.entries]
        if any(not name for name in names) or len(names) != len(set(names)):
            raise LegacyCatalogError(
                "legacy catalog item names must be nonempty and unique"
            )
        for entry in self.profile.entries:
            if not entry.recipe or not entry.current_name:
                raise LegacyCatalogError(
                    f"catalog entry {entry.legacy_name} requires an item and recipe"
                )
            if entry.product_amount <= 0:
                raise LegacyCatalogError(
                    f"catalog entry {entry.legacy_name} has invalid output"
                )
        for mappings, prototype_type in (
            (self.profile.item_mappings, "item"),
            (self.profile.technology_mappings, "technology"),
        ):
            seen: set[str] = set()
            for mapping in mappings:
                if (
                    not mapping.legacy_name
                    or not mapping.current_name
                    or mapping.legacy_name in seen
                ):
                    raise LegacyCatalogError(
                        f"{prototype_type} mappings must be complete and unique"
                    )
                if mapping.prototype_type != prototype_type:
                    raise LegacyCatalogError(
                        f"{mapping.legacy_name} has the wrong mapping type"
                    )
                if mapping.mapping_kind not in {
                    "exact",
                    "renamed",
                    "replaced",
                }:
                    raise LegacyCatalogError(
                        f"{mapping.legacy_name} has an invalid mapping kind"
                    )
                if (
                    mapping.mapping_kind == "replaced"
                    and not mapping.behavior_check
                ):
                    raise LegacyCatalogError(
                        f"replacement {mapping.legacy_name} needs a behavior check"
                    )
                seen.add(mapping.legacy_name)
        if (
            self.profile.declared_hash
            and self.profile.declared_hash != self.profile.manifest_hash
        ):
            raise LegacyCatalogError(
                "legacy catalog manifest hash does not match its contents"
            )


def classify_stock(entry: CatalogEntry) -> str:
    item = entry.current_name
    group = entry.item_group.lower()
    if item in CORRIDOR_ITEMS:
        return "corridor"
    if item in UNIQUE_ITEMS or any(
        hint in group for hint in UNIQUE_GROUP_HINTS
    ):
        return "unique"
    if "module" in item or "module" in group:
        return "module"
    if item in CONSUMABLE_ITEMS or any(
        hint in group for hint in CONSUMABLE_GROUP_HINTS
    ):
        return "consumable"
    return "general"


def is_military_item(name: str, group: str = "") -> bool:
    normalized = f"{name} {group}".lower()
    return any(hint in normalized for hint in MILITARY_ITEM_HINTS)


def _identity_mapping(
    name: str,
    prototype_type: str,
) -> LegacyPrototypeMap:
    return LegacyPrototypeMap(
        legacy_name=name,
        current_name=name,
        prototype_type=prototype_type,
    )
