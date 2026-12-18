"""Standing stock orders: "keep 200 red belts in the depot", "set up a mall".

A reasoner only names the items and how many to keep. Everything else is
decided here from live data, so a model cannot get it wrong:

* the depot is counted, and an item already at its level ends the request
  with an answer instead of a build or a refusal,
* each short item becomes one production stage whose output chest is
  registered as depot supply and which is verified by the stock it reaches,
* a robot mall leaves each product in a passive provider chest when the
  depot holds one, and ends with a stage that places a roboport beside the
  output chests and loads it with the depot's robots, so the mission cannot
  complete without one.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from factorio_companion.models import BridgeEvent, BuildIntent, WorldSnapshot
from factorio_companion.reasoners import Reasoner, ReasonerDecision

from .catalog_index import CatalogIndex, display_name
from .operations import OUTPUT_ANCHOR, ROBOTS_PER_ROBOPORT

MISSION_KIND = "stock_campaign"
MAX_ITEMS = 8
MAX_COUNT = 10_000
MINIMUM_RATE = 10.0
MAXIMUM_RATE = 30.0
# A level is reached in about this many minutes of production.
FILL_MINUTES = 10.0
# A level below twice the minimum rate is reached in about this many minutes.
SMALL_FILL_MINUTES = 2.0

# "Set up a starter mall": the building basics a young base runs out of
# first, as (item, level to keep, items per minute). The rates are small on
# purpose. A base fresh from its start makes about 60 iron plates a minute,
# and these four lines together draw about 43 of them.
STARTER_MALL = (
    ("transport-belt", 200, 4.0),
    ("underground-belt", 20, 1.0),
    ("inserter", 30, 2.0),
    ("assembling-machine-1", 10, 0.5),
)


_STANDING_ORDER = re.compile(
    r"keep\s+(?:my\s+|the\s+)?(?:depot\s+)?(?:stocked\s+with\s+)?(?:at least\s+)?"
    r"(?P<count>\d+)\s+(?P<item>[a-z][a-z0-9 \-]*?)"
    r"(?:\s+(?:in|at)\s+(?:my\s+|the\s+)?depot|\s+in stock|\s+stocked)?\s*[.!]?$"
)
_RATE_WORDS = re.compile(r"per (?:minute|second|hour)|/\s*(?:min|m|s|sec)\b|a minute")
# What a reasoner returns when it plans a production line itself.
_PRODUCTION_INTENTS = frozenset({"create_goal", "create_mission", "create_task"})


def standing_stock_request(text: str) -> tuple[str, int] | None:
    """The item phrase and level of a plain "keep N of X in the depot" order."""

    words = " ".join(text.lower().split())
    if not words.startswith("keep") or _RATE_WORDS.search(words):
        return None
    match = _STANDING_ORDER.search(words)
    if match is None:
        return None
    return match.group("item"), int(match.group("count"))


class StockSource(Protocol):
    def index(self, force: str) -> CatalogIndex: ...

    def supply(self, force: str) -> dict[str, int]: ...


@dataclass(frozen=True)
class StockTarget:
    item: str
    count: int
    have: int
    # The chest the line leaves its product in; empty for the usual one.
    output_chest: str = ""
    # Items per minute when the order names one; otherwise from the level.
    asked_rate: float = 0.0

    @property
    def rate(self) -> float:
        if self.asked_rate > 0:
            return min(MAXIMUM_RATE, self.asked_rate)
        return stock_rate(self.count)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "item": self.item,
            "count": self.count,
            "rate": self.rate,
        }
        if self.output_chest:
            data["output_chest"] = self.output_chest
        return data


def stock_rate(count: int) -> float:
    """Items per minute for a line that keeps ``count`` in stock.

    A handful of something is not a factory order: "keep 2 haulers" gets a
    line that makes one a minute, not ten. The usual floor only applies once
    the level itself is worth a line that size.
    """

    floor = min(MINIMUM_RATE, max(1.0, count / SMALL_FILL_MINUTES))
    return min(MAXIMUM_RATE, max(floor, count / FILL_MINUTES))


def _refuse(text: str, missing: str) -> ReasonerDecision:
    return ReasonerDecision("refuse", text, "", "", 1.0, missing_capability=missing)


def _listing(parts: list[str]) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def production_obstacle(index: CatalogIndex, name: str) -> ReasonerDecision | None:
    """A refusal when no belt-fed line can make ``name`` right now."""

    shown = display_name(name)
    recipes = index.recipes_making(name)
    if not recipes:
        return _refuse(
            f"No recipe makes {shown}, so I can't build a production line for "
            "it. Mining and pumping raw resources is a different kind of job.",
            f"no recipe for {name}",
        )
    recipe = recipes[0]
    if not recipe.enabled:
        technologies = index.unlocking_technologies(recipe.name)
        needed = index.missing_research(technologies[0]) if technologies else ()
        names = [display_name(value) for value in (needed or technologies)[:4]]
        detail = (
            f"it needs the research {_listing(names)}"
            if names
            else "its recipe is not unlocked"
        )
        return _refuse(
            f"I can't build {shown} yet because {detail}. Research that first "
            "and ask again.",
            f"locked recipe: {recipe.name}",
        )
    return None


def resolve_stock_order(
    decision: ReasonerDecision,
    index: CatalogIndex,
    supply: Mapping[str, int],
    request: str = "",
) -> ReasonerDecision:
    """Turn a ``keep_stocked`` decision into an answer, a refusal or a mission."""

    raw_targets = list(decision.stock_targets)
    if not raw_targets:
        return ReasonerDecision(
            "ask_clarifying_question",
            "Which item should I keep in stock, and how many?",
            "",
            "",
            1.0,
        )
    if len(raw_targets) > MAX_ITEMS:
        return _refuse(
            f"I can keep at most {MAX_ITEMS} items stocked in one order. Split "
            "the list and ask again.",
            "stock orders with many items",
        )
    targets: list[StockTarget] = []
    seen: set[str] = set()
    for raw in raw_targets:
        phrase = str(raw.get("item", "")).strip()
        try:
            count = int(raw.get("count", 0))
        except (TypeError, ValueError):
            count = 0
        name = phrase if phrase in index.catalog.items else ""
        if not name:
            resolution = index.resolve(phrase)
            if resolution.ambiguous:
                names = [display_name(match.name) for match in resolution.candidates]
                return ReasonerDecision(
                    "ask_clarifying_question",
                    f"'{phrase}' could be {_listing(names[:6])}. Which one should "
                    "I keep in stock?",
                    "",
                    "",
                    1.0,
                )
            if not resolution.found:
                return _refuse(
                    f"Nothing called '{phrase}' exists in this game's catalog, so "
                    "I can't keep it in stock. Check the name.",
                    f"unknown prototype: {phrase}",
                )
            name = resolution.name
        if not 1 <= count <= MAX_COUNT:
            return ReasonerDecision(
                "ask_clarifying_question",
                f"How many {display_name(name)} should I keep in stock? Give me "
                f"a number between 1 and {MAX_COUNT}.",
                "",
                "",
                1.0,
            )
        if name in seen:
            continue
        seen.add(name)
        try:
            asked_rate = max(0.0, float(raw.get("rate", 0) or 0))
        except (TypeError, ValueError):
            asked_rate = 0.0
        targets.append(
            StockTarget(name, count, int(supply.get(name, 0)), asked_rate=asked_rate)
        )

    build = [
        target
        for target in targets
        if decision.stock_mall or target.have < target.count
    ]
    stocked = [target for target in targets if target not in build]
    stocked_text = _listing(
        [
            f"{target.have} {display_name(target.item)} (you asked for {target.count})"
            for target in stocked
        ]
    )
    if not build and not decision.stock_robots:
        return ReasonerDecision(
            "reply",
            f"The depot already holds {stocked_text}, which is enough. Nothing "
            "needs building.",
            "",
            "",
            1.0,
        )
    for target in build:
        obstacle = production_obstacle(index, target.item)
        if obstacle is not None:
            return obstacle

    operations: tuple[dict[str, Any], ...] = ()
    provider = ""
    robots: list[str] = []
    if decision.stock_robots:
        roboports = sorted(
            entity.name
            for entity in index.catalog.entities.values()
            if entity.type == "roboport"
        )
        held = [
            name
            for name in roboports
            if supply.get(index.catalog.entities[name].item or name, 0) > 0
        ]
        if not held:
            return _refuse(
                "A robot mall needs a roboport and the depot holds none. Add one "
                "to a supply chest and ask again, or ask for a mall without "
                "robots.",
                "missing material: roboport",
            )
        roboport_stock = supply.get(index.catalog.entities[held[0]].item or held[0], 0)
        # One roboport beside each line's output chest, as far as the depot's
        # roboports go. The planner drops one whose chest another covers.
        anchors = [f"{OUTPUT_ANCHOR}{target.item}" for target in build] or ["depot"]
        operations = tuple(
            {
                "op": "place",
                "id": f"mall-roboport-{number}",
                "entity": held[0],
                "count": 1,
                "near": anchor,
                "arrangement": "grid",
            }
            for number, anchor in enumerate(anchors[:roboport_stock], start=1)
        )
        providers = sorted(
            entity.name
            for entity in index.catalog.entities.values()
            if entity.type == "logistic-container"
            and entity.logistic_mode == "passive-provider"
            and entity.available
            and supply.get(entity.item or entity.name, 0) >= len(build) > 0
        )
        if providers:
            provider = providers[0]
            build = [replace(target, output_chest=provider) for target in build]
        robots = sorted(
            display_name(entity.item or entity.name) + "s"
            for entity in index.catalog.entities.values()
            if entity.type in ROBOTS_PER_ROBOPORT
            and supply.get(entity.item or entity.name, 0) > 0
        )

    sentences: list[str] = []
    if build:
        lines = _listing(
            [
                f"{display_name(target.item)} at {target.rate:g} per minute until "
                f"{target.count} are in stock"
                for target in build
            ]
        )
        chest = f"a {display_name(provider)}" if provider else "a chest"
        sentences.append(
            f"I'll build a line for {lines}. Each line ends in {chest} that is "
            "registered as depot supply, and it keeps running after that."
        )
    if operations:
        where = "beside the output chests" if build else "beside the depot"
        loading = (
            f"load it with the depot's {_listing(robots)}"
            if robots
            else "leave it empty, because the depot holds no robots"
        )
        sentences.append(
            f"Then I'll place a {display_name(str(operations[0]['entity']))} "
            f"{where}, connect it to power and {loading}."
        )
        if build and not provider:
            sentences.append(
                "The depot holds no passive provider chests, so robots cannot "
                "take from the output chests until you swap them."
            )
    if stocked:
        sentences.append(
            f"The depot already holds {stocked_text}, so that needs no work."
        )
    sentences.append("Nothing is built until you approve the mission.")
    title = decision.title or (
        "Keep "
        + _listing([display_name(target.item) for target in targets])
        + " stocked"
    )
    return ReasonerDecision(
        intent="create_mission",
        reply=" ".join(sentences),
        skill="",
        title=title[:64],
        confidence=decision.confidence or 0.9,
        mission_kind=MISSION_KIND,
        mission_objective=request or title,
        allow_research=False,
        operations=operations,
        stock_targets=tuple(target.to_dict() for target in build),
        stock_mall=decision.stock_mall,
        stock_robots=decision.stock_robots,
    )


class StockOrderReasoner:
    """Resolves ``keep_stocked`` decisions from any reasoner against live data."""

    def __init__(self, reasoner: Reasoner, source: StockSource) -> None:
        self._reasoner = reasoner
        self._source = source

    def decide(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        active_executions: list[Any] | None = None,
    ) -> ReasonerDecision:
        decision = self._reasoner.decide(event, snapshot, active_executions or [])
        text = str(event.payload.get("text", "")).strip()
        standing = None
        if (
            decision.intent in _PRODUCTION_INTENTS
            and decision.mission_kind != MISSION_KIND
        ):
            standing = standing_stock_request(text)
        if decision.intent != "keep_stocked" and standing is None:
            return decision
        force = str(event.payload.get("force") or "player")
        try:
            index = self._source.index(force)
            supply = self._source.supply(force)
        except Exception as exc:
            if standing is not None:
                return decision
            return _refuse(
                f"I could not read the depot and this game's catalog, so I can't "
                f"plan that: {exc}",
                "catalog access",
            )
        if standing is not None:
            # The player asked for a stock level and the reasoner planned a
            # line measured only by its rate. That line would be reported done
            # long before the depot holds the level, so it becomes a stock
            # order, which is verified by what the depot holds.
            phrase, count = standing
            named = decision.target_item or decision.completion_target
            item = named if named in index.catalog.items else phrase
            if item not in index.catalog.items and not index.resolve(item).found:
                return decision
            decision = ReasonerDecision(
                "keep_stocked",
                "",
                "",
                decision.title,
                decision.confidence,
                stock_targets=({"item": item, "count": count},),
            )
        return resolve_stock_order(decision, index, supply, text)

    def interpret_order(
        self, event: BridgeEvent, snapshot: WorldSnapshot
    ) -> BuildIntent:
        return self._reasoner.interpret_order(event, snapshot)
