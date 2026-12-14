"""Compile remove, upgrade, and repair requests against an existing factory.

The planner never invents a target: every action is bound to an entity the mod
reported (unit number, name, and position), and every upgrade target and
repair tool comes from live prototypes. Removal plans are high risk and are
only ever staged for the player's own explicit approval.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from factorio_companion.domain.actions import Point
from factorio_companion.domain.enums import RiskLevel
from factorio_companion.domain.factory_model import (
    FactoryEntity,
    FactoryScan,
    SiteOperation,
    SupplyDepot,
    UpgradeStep,
)
from factorio_companion.domain.gameplay import GoalSpec, RiskAssessment
from factorio_companion.domain.planning import (
    PlanAction,
    PlanRevision,
    VerificationSpec,
    WorkPackage,
)
from factorio_companion.models import Position

PLANNER_VERSION = "site-work-v1"
VERIFICATION_DOMAIN = "site-work"
MAX_SITE_ACTIONS = 400
MAX_SITE_RADIUS = 256.0
DEFAULT_RADIUS = {
    SiteOperation.REMOVE: 8.0,
    SiteOperation.UPGRADE: 32.0,
    SiteOperation.REPAIR: 64.0,
}
# A worker carries eighty stacks; return to the depot well before that.
STOW_AFTER_STACKS = 40
ASSUMED_STACK_SIZE = 50
UPGRADES_PER_SUPPLY_TRIP = 200

# Never removed, whatever the request says.
PROTECTED_TYPES = frozenset(
    {
        "character",
        "car",
        "spider-vehicle",
        "locomotive",
        "cargo-wagon",
        "fluid-wagon",
        "artillery-wagon",
    }
)

# Player words for prototype types. Names and types from the live game are
# matched first, so this only covers common speech.
TYPE_ALIASES: dict[str, tuple[str, ...]] = {
    "belt": ("transport-belt", "underground-belt", "splitter"),
    "assembler": ("assembling-machine",),
    "miner": ("mining-drill",),
    "drill": ("mining-drill",),
    "chest": ("container", "logistic-container"),
    "pole": ("electric-pole",),
    "turret": ("ammo-turret", "electric-turret", "fluid-turret"),
    "tank": ("storage-tank",),
    "smelter": ("furnace",),
}

_LOWEST_TIER_WORDS = frozenset({"yellow", "basic", "base", "regular", "normal"})
_EVERYTHING = frozenset({"", "all", "everything", "anything", "entities", "it", "this"})


class SiteWorkRefusal(ValueError):
    """A precise, player-readable reason the request cannot be planned."""


@dataclass(frozen=True, slots=True)
class SiteWorkRequest:
    operation: SiteOperation
    request_id: str
    player_index: int
    force: str
    surface: str
    center: Point
    radius: float = 0.0
    target: str = ""
    upgrade_to: str = ""
    text: str = ""

    def __post_init__(self) -> None:
        if not self.request_id:
            raise ValueError("site work request ID is required")
        if self.radius < 0:
            raise ValueError("site work radius cannot be negative")

    @property
    def effective_radius(self) -> float:
        radius = self.radius or DEFAULT_RADIUS[self.operation]
        return min(MAX_SITE_RADIUS, max(1.0, radius))


@dataclass(frozen=True, slots=True)
class SiteWorkOutcome:
    plan: PlanRevision
    counts: tuple[tuple[str, int], ...]
    skipped: tuple[str, ...] = ()
    limited: bool = False

    @property
    def total(self) -> int:
        return sum(count for _, count in self.counts)


def normalize_term(value: str) -> str:
    term = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    for prefix in ("all-the-", "all-", "the-", "my-", "every-", "these-", "those-"):
        if term.startswith(prefix):
            term = term[len(prefix) :]
    if term.endswith("ies"):
        term = term[:-3] + "y"
    elif term.endswith("ches") or term.endswith("xes"):
        term = term[:-2]
    elif term.endswith("s") and not term.endswith("ss"):
        term = term[:-1]
    return term


def matches_target(
    entity: FactoryEntity,
    target: str,
    upgraded_names: frozenset[str] = frozenset(),
) -> bool:
    """True when a player's word for a target covers this entity.

    `upgraded_names` are entities that are some other entity's upgrade; a
    "basic" or "yellow" qualifier then means the lowest tier.
    """

    term = normalize_term(target)
    if term in _EVERYTHING:
        return True
    if term in {entity.name, entity.type}:
        return True
    tokens = [token for token in term.split("-") if token]
    lowest_tier = bool(set(tokens) & _LOWEST_TIER_WORDS)
    tokens = [token for token in tokens if token not in _LOWEST_TIER_WORDS]
    if lowest_tier and entity.name in upgraded_names:
        return False
    if not tokens:
        return lowest_tier
    kind = tokens[-1]
    if kind in TYPE_ALIASES:
        if entity.type not in TYPE_ALIASES[kind]:
            return False
        return all(token in entity.name for token in tokens[:-1])
    return all(token in entity.name or token in entity.type for token in tokens)


def choose_upgrade(
    chain: tuple[UpgradeStep, ...],
    upgrade_to: str,
) -> UpgradeStep | None:
    usable = tuple(step for step in chain if step.name and step.item)
    if not usable:
        return None
    term = normalize_term(upgrade_to)
    if term in {"", "next", "next-tier", "better"}:
        return usable[0]
    if term in {"best", "max", "maximum", "highest", "top"}:
        return usable[-1]
    for step in usable:
        if term == step.name:
            return step
    tokens = [
        token
        for token in term.split("-")
        if token and token not in TYPE_ALIASES and token not in {"one", "tier"}
    ]
    if not tokens:
        return None
    for step in usable:
        if all(token in step.name for token in tokens):
            return step
    return None


class SiteWorkPlanner:
    """Deterministic compiler for site work on entities that already exist."""

    def compile(
        self,
        request: SiteWorkRequest,
        scan: FactoryScan,
        depots: tuple[SupplyDepot, ...],
    ) -> SiteWorkOutcome:
        if not depots:
            raise SiteWorkRefusal(
                "I need a supply depot on this surface to carry materials to and "
                "from. Select a chest and run /fc supply add, then ask again."
            )
        depot = min(
            depots,
            key=lambda value: (
                _distance(value.position, request.center),
                value.unit_number,
            ),
        )
        selected, skipped = self._select(request, scan)
        if not selected:
            raise SiteWorkRefusal(self._nothing_message(request, skipped))
        selected.sort(
            key=lambda value: (
                _distance(value[0].position, request.center),
                value[0].unit_number,
            )
        )
        limited = len(selected) > MAX_SITE_ACTIONS
        selected = selected[:MAX_SITE_ACTIONS]
        tool = (
            select_repair_tool(scan)
            if request.operation == SiteOperation.REPAIR
            else ("", 0.0)
        )
        actions_by_package = self._packages(request, selected, depot, tool)
        actions = [action for package in actions_by_package for action in package]
        packages = tuple(
            self._work_package(index, package, request.operation)
            for index, package in enumerate(actions_by_package, start=1)
        )
        counts = Counter(entity.name for entity, _ in selected)
        required: Counter[str] = Counter()
        for action in actions:
            if action.manifest_count:
                required[action.manifest_item] += action.manifest_count
        anchor = self._anchor(selected)
        verb = {
            SiteOperation.REMOVE: "Remove",
            SiteOperation.UPGRADE: "Upgrade",
            SiteOperation.REPAIR: "Repair",
        }[request.operation]
        noun = "entity" if len(selected) == 1 else "entities"
        title = (
            f"{verb} {len(selected)} {noun} near "
            f"{request.center.x:.0f}, {request.center.y:.0f}"
        )
        breakdown = ", ".join(
            f"{count} {name}" for name, count in sorted(counts.items())
        )
        summary = f"{verb} {breakdown} within {request.effective_radius:.0f} tiles."
        if limited:
            summary += (
                f" Limited to the nearest {MAX_SITE_ACTIONS}; ask again for the rest."
            )
        risk = self._risk(request.operation, len(selected))
        goal = GoalSpec(
            id=f"fc-site-goal-{request.request_id}",
            text=request.text or title,
            title=title,
            player_index=request.player_index,
            force=request.force,
            surface=request.surface,
            constraints={
                "operation": request.operation.value,
                "target": request.target,
                "upgrade_to": request.upgrade_to,
                "radius": request.effective_radius,
                "allow_deconstruction": request.operation == SiteOperation.REMOVE,
            },
        )
        plan = PlanRevision(
            plan_id=f"fc-site-{request.operation.value}-{request.request_id}",
            revision=1,
            goal=goal,
            title=title,
            summary=summary,
            actions=tuple(actions),
            required_items=dict(sorted(required.items())),
            acceptance_criteria=self._criteria(request.operation),
            risk=risk,
            anchor=Position(anchor.x, anchor.y),
            planner_version=PLANNER_VERSION,
            work_packages=packages,
            verification=VerificationSpec(
                target_item="",
                target_rate_per_minute=0,
                minimum_rate_per_minute=0,
                warmup_ticks=0,
                window_ticks=0,
                deadline_ticks=0,
                domain=VERIFICATION_DOMAIN,
                contracts={
                    "operation": request.operation.value,
                    "entity_counts": dict(sorted(counts.items())),
                    "depot_unit_number": depot.unit_number,
                    "scan_tick": scan.tick,
                },
            ),
        )
        return SiteWorkOutcome(
            plan=plan,
            counts=tuple(sorted(counts.items())),
            skipped=tuple(skipped),
            limited=limited,
        )

    def _select(
        self,
        request: SiteWorkRequest,
        scan: FactoryScan,
    ) -> tuple[list[tuple[FactoryEntity, UpgradeStep | None]], list[str]]:
        selected: list[tuple[FactoryEntity, UpgradeStep | None]] = []
        skipped: Counter[str] = Counter()
        radius = request.effective_radius
        upgraded_names = frozenset(
            step.name for chain in scan.upgrade_chains.values() for step in chain
        )
        for entity in scan.entities:
            if (
                abs(entity.position.x - request.center.x) > radius
                or abs(entity.position.y - request.center.y) > radius
            ):
                continue
            if not matches_target(entity, request.target, upgraded_names):
                continue
            if entity.companion_role:
                skipped[f"the companion's own {entity.companion_role}"] += 1
                continue
            if request.operation == SiteOperation.REMOVE:
                if entity.type in PROTECTED_TYPES:
                    skipped[f"{entity.type} (never removed)"] += 1
                elif not entity.minable:
                    skipped[f"{entity.name} (not minable)"] += 1
                else:
                    selected.append((entity, None))
            elif request.operation == SiteOperation.UPGRADE:
                chain = scan.upgrade_chains.get(entity.name, ())
                step = choose_upgrade(chain, request.upgrade_to)
                if step is None:
                    skipped[f"{entity.name} (no matching upgrade)"] += 1
                else:
                    selected.append((entity, step))
            elif entity.missing_health > 0.5:
                selected.append((entity, None))
        return selected, [f"{count} x {name}" for name, count in sorted(skipped.items())]

    def _packages(
        self,
        request: SiteWorkRequest,
        selected: list[tuple[FactoryEntity, UpgradeStep | None]],
        depot: SupplyDepot,
        tool: tuple[str, float],
    ) -> list[list[PlanAction]]:
        groups = _split_for_workers(selected)
        packages: list[list[PlanAction]] = []
        for index, group in enumerate(groups, start=1):
            ordered = _nearest_neighbor(group, depot.position)
            actions: list[PlanAction] = []
            stacks = 0.0
            stows = 0
            for entity, step in ordered:
                actions.append(self._action(request, entity, step, tool))
                if request.operation != SiteOperation.REMOVE:
                    continue
                stacks += 1 / ASSUMED_STACK_SIZE
                stacks += entity.item_count / ASSUMED_STACK_SIZE
                if stacks >= STOW_AFTER_STACKS:
                    stows += 1
                    actions.append(self._stow(request, depot, index, stows))
                    stacks = 0.0
            if not actions or actions[-1].type != "stow_materials":
                actions.append(self._stow(request, depot, index, stows + 1))
            packages.append(actions)
        return packages

    def _action(
        self,
        request: SiteWorkRequest,
        entity: FactoryEntity,
        step: UpgradeStep | None,
        tool: tuple[str, float],
    ) -> PlanAction:
        payload: dict[str, object] = {
            "entity": entity.name,
            "position": {"x": entity.position.x, "y": entity.position.y},
            "unit_number": entity.unit_number,
            "surface": request.surface,
            "owner_player": request.player_index,
        }
        where = f"{entity.position.x:.1f}, {entity.position.y:.1f}"
        if request.operation == SiteOperation.REMOVE:
            action_type = "deconstruct_entity"
            description = f"Remove {entity.name} at {where}."
            risk = RiskLevel.HIGH
        elif request.operation == SiteOperation.UPGRADE:
            if step is None:
                raise ValueError("upgrade action requires a target step")
            action_type = "upgrade_entity"
            payload["target"] = step.name
            payload["item"] = step.item
            description = f"Upgrade {entity.name} at {where} to {step.name}."
            risk = RiskLevel.LOW
        else:
            action_type = "repair_entity"
            name, durability = tool
            payload["item"] = name
            payload["count"] = max(
                1,
                math.ceil(entity.missing_health / durability) if durability > 0 else 1,
            )
            description = f"Repair {entity.name} at {where}."
            risk = RiskLevel.LOW
        action_id = f"{request.operation.value}-{entity.unit_number}"
        return PlanAction(
            action_id,
            action_type,
            description,
            payload,
            risk=risk,
            idempotency_key=f"site:{request.request_id}:{action_id}",
        )

    @staticmethod
    def _stow(
        request: SiteWorkRequest,
        depot: SupplyDepot,
        package: int,
        sequence: int,
    ) -> PlanAction:
        action_id = f"stow-{package}-{sequence}"
        return PlanAction(
            action_id,
            "stow_materials",
            "Return recovered materials to the depot.",
            {
                "position": {"x": depot.position.x, "y": depot.position.y},
                "depot": depot.name,
                "depot_unit_number": depot.unit_number,
                "owner_player": request.player_index,
            },
            idempotency_key=f"site:{request.request_id}:{action_id}",
        )

    @staticmethod
    def _work_package(
        index: int,
        actions: list[PlanAction],
        operation: SiteOperation,
    ) -> WorkPackage:
        manifest: Counter[str] = Counter()
        for action in actions:
            if action.manifest_count:
                manifest[action.manifest_item] += action.manifest_count
        identifiers = [action.id for action in actions]
        size = (
            UPGRADES_PER_SUPPLY_TRIP
            if operation == SiteOperation.UPGRADE
            else len(identifiers)
        )
        batches = tuple(
            tuple(identifiers[start : start + size])
            for start in range(0, len(identifiers), max(1, size))
        )
        return WorkPackage(
            id=f"package-{index}",
            action_ids=tuple(identifiers),
            required_items=dict(sorted(manifest.items())),
            supply_batches=batches,
        )

    @staticmethod
    def _anchor(
        selected: list[tuple[FactoryEntity, UpgradeStep | None]],
    ) -> Point:
        return Point(
            round(sum(entity.position.x for entity, _ in selected) / len(selected), 1),
            round(sum(entity.position.y for entity, _ in selected) / len(selected), 1),
        )

    @staticmethod
    def _risk(operation: SiteOperation, count: int) -> RiskAssessment:
        if operation == SiteOperation.REMOVE:
            return RiskAssessment(
                RiskLevel.HIGH,
                (
                    f"Removes {count} existing entities.",
                    "Removal cannot be replayed; it always needs its own approval.",
                ),
                requires_reapproval=True,
            )
        if operation == SiteOperation.UPGRADE:
            return RiskAssessment(
                RiskLevel.LOW,
                (f"Replaces {count} entities in place with their upgrade.",),
            )
        return RiskAssessment(RiskLevel.LOW, (f"Repairs {count} damaged entities.",))

    @staticmethod
    def _criteria(operation: SiteOperation) -> tuple[str, ...]:
        if operation == SiteOperation.REMOVE:
            return (
                "Every approved entity is gone and nothing else was touched.",
                "Recovered materials are returned to the depot.",
            )
        if operation == SiteOperation.UPGRADE:
            return (
                "Every approved entity is replaced in place by its upgrade.",
                "Replaced items are returned to the depot.",
            )
        return ("Every approved entity is back at full health.",)

    @staticmethod
    def _nothing_message(request: SiteWorkRequest, skipped: list[str]) -> str:
        what = request.target or "anything"
        radius = f"{request.effective_radius:.0f}"
        if request.operation == SiteOperation.REPAIR:
            message = f"Nothing matching {what} is damaged within {radius} tiles."
        elif request.operation == SiteOperation.UPGRADE:
            message = (
                f"I found nothing matching {what} within {radius} tiles that has "
                "an upgrade"
                + (f" to {request.upgrade_to}." if request.upgrade_to else ".")
            )
        else:
            message = f"I found nothing matching {what} to remove within {radius} tiles."
        if skipped:
            message += " Skipped: " + ", ".join(skipped) + "."
        return message


def select_repair_tool(scan: FactoryScan) -> tuple[str, float]:
    tools = sorted(
        (tool for tool in scan.repair_tools if tool.name),
        key=lambda tool: (-tool.durability, tool.name),
    )
    if not tools:
        raise SiteWorkRefusal(
            "This mod set has no repair tool item, so I cannot repair entities."
        )
    return tools[0].name, tools[0].durability


def _split_for_workers(
    selected: list[tuple[FactoryEntity, UpgradeStep | None]],
) -> list[list[tuple[FactoryEntity, UpgradeStep | None]]]:
    if len(selected) < 24:
        return [selected]
    xs = [entity.position.x for entity, _ in selected]
    ys = [entity.position.y for entity, _ in selected]
    horizontal = max(xs) - min(xs) >= max(ys) - min(ys)
    ordered = sorted(
        selected,
        key=lambda value: (
            value[0].position.x if horizontal else value[0].position.y,
            value[0].position.y if horizontal else value[0].position.x,
            value[0].unit_number,
        ),
    )
    middle = len(ordered) // 2
    return [ordered[:middle], ordered[middle:]]


def _nearest_neighbor(
    group: list[tuple[FactoryEntity, UpgradeStep | None]],
    start: Point,
) -> list[tuple[FactoryEntity, UpgradeStep | None]]:
    remaining = sorted(group, key=lambda value: value[0].unit_number)
    ordered: list[tuple[FactoryEntity, UpgradeStep | None]] = []
    current = start
    while remaining:
        index = min(
            range(len(remaining)),
            key=lambda candidate: (
                _distance(remaining[candidate][0].position, current),
                remaining[candidate][0].unit_number,
            ),
        )
        chosen = remaining.pop(index)
        ordered.append(chosen)
        current = chosen[0].position
    return ordered


def _distance(left: Point, right: Point) -> float:
    return math.hypot(left.x - right.x, left.y - right.y)
