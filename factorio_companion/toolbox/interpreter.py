"""Deterministic request interpreter.

``CatalogReasoner`` is the reasoner the companion uses when no model is
configured, and the fallback when a model call fails. It reads the request
against the live catalog and ends every request in one of the honest ways:
typed work for a planner, an answer from the catalog, one clarifying question,
or a refusal that names what is missing. It never raises for player input.

It only handles phrasings it can parse exactly. A model reasoner covers freer
language with the same catalog tools and the same decision vocabulary.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Protocol

from factorio_companion.domain.orders import parse_site_order
from factorio_companion.models import BridgeEvent, BuildIntent, WorldSnapshot
from factorio_companion.reasoners import (
    MAX_REQUEST_PARTS,
    Reasoner,
    ReasonerDecision,
)

from .catalog_index import CatalogIndex, Resolution, display_name, tokens
from .lexicon import NUMBER_WORDS, QUALITY_WORDS
from .operations import SELF_CONTAINED_TYPES
from .stock_orders import (
    STARTER_MALL,
    production_obstacle,
    resolve_stock_order,
    standing_stock_request,
)

_RATE = re.compile(
    r"(?P<count>\d+(?:\.\d+)?)\s*(?:x\s+)?(?P<item>[a-z][a-z0-9 \-]*?)\s*"
    r"(?:per|a|an|each|every|/)\s*(?P<unit>minute|min|second|sec|hour|hr)s?\b"
)
_REPLACE = re.compile(
    r"\b(?:replace|swap)\s+(?:all\s+)?(?:the\s+|my\s+)?(?P<old>[a-z0-9 \-]+?)\s+"
    r"(?:with|for)\s+(?P<new>[a-z0-9 \-]+?)[.!]?$"
)
_PLAIN_WORDS = ("normal ", "regular ", "basic ", "ordinary ", "plain ")


def _plain(phrase: str) -> str:
    for word in _PLAIN_WORDS:
        phrase = phrase.replace(word, "")
    return phrase.strip()


_RECIPE_QUESTION = re.compile(
    r"(?:what do i need|what does it take|what is needed|what's needed|"
    r"how do i|how can i|how to|recipe for|ingredients (?:for|of))"
    r".*?(?:\bmake|\bcraft|\bbuild|\bproduce|\bfor|\bof)\s+"
    r"(?:an?\s+|the\s+|some\s+)?(?P<item>[a-z0-9 \-]+?)\s*\??$"
)
_USE_QUESTION = re.compile(
    r"what(?:'s| is| are| does)\s+(?:an?\s+|the\s+)?(?P<item>[a-z0-9 \-]+?)\s+"
    r"(?:used for|for|do|good for)\s*\??$"
)
_PLACE = re.compile(
    r"^(?:please\s+)?(?:put up|put down|place|build|add|set up|drop|install)\s+"
    r"(?P<count>\d+|a couple of|a few|an?|one|two|three|four|five|six|seven|eight|"
    r"nine|ten|twelve|twenty)?\s*(?:more\s+)?(?P<item>[a-z][a-z0-9 \-]*?)"
    r"(?:\s+(?:near|next to|beside|by|at)\s+(?:the\s+|my\s+)?(?P<near>[a-z ]+?))?"
    r"\s*[.!]?$"
)

_TRANSFER = re.compile(
    r"^(?:please\s+)?(?:belt|move|send|carry|transfer|run)\s+"
    r"(?:the\s+|my\s+|some\s+)?(?P<item>[a-z][a-z0-9 \-]*?)\s+from\s+"
    r"(?:my\s+|the\s+)?(?P<source>[a-z0-9 \-]+?)\s+(?:in)?to\s+"
    r"(?:an?\s+|another\s+|one\s+)?(?:new\s+)?(?:buffer\s+|storage\s+)?"
    r"(?P<chest>[a-z0-9 \-]*?chest)"
    r"(?:\s+(?:beside|next to|near|by|at)\s+(?:the\s+|my\s+)?(?P<near>[a-z ]+?))?"
    r"\s*[.!]?$"
)

_MALL_ITEM = re.compile(
    r"(?P<count>\d+)\s+(?P<item>[a-z][a-z0-9 \-]*?)"
    r"(?=\s+and\b|,|\s+ready\b|\s+stocked\b|\s+in stock\b|\s+on hand\b|[.!]?$)"
)

_SIDE = re.compile(r"\b(north|south|east|west)(?:ern)?\b")
_WALL_WORD = re.compile(r"\bwall(?:s|ed|ing)?\b")
_TURRET_WORD = re.compile(r"\b(?:turret(?:s|ed)?|guns?)\b")
_DEFEND_WORD = re.compile(
    r"\b(?:fortify|fortif(?:y|ied|ication)s?|defend|defen[cs]es?|protect|secure)\b"
)

_RESEARCH = re.compile(
    r"^(?:please\s+)?(?:research|unlock)\s+(?:to\s+)?(?:the\s+)?"
    r"(?P<technology>[a-z][a-z0-9 \-]*?)(?:\s+(?:technology|tech|research))?\s*[.!]?$"
)

_GREETINGS = frozenset({"hello", "hi", "hey", "help", "status"})
_COMBAT = (
    "kill",
    "attack",
    "destroy the",
    "fight",
    "hunt",
    "clear the nest",
    "wipe out",
    "wipe the",
    "take out the",
    "exterminate",
    "raid",
    "assault",
)
_SITE_WORK = {
    "upgrade": "upgrading entities in place",
    "replace": "replacing existing entities",
    "clear out": "removing existing entities",
    "remove": "removing existing entities",
    "tear": "removing existing entities",
    "deconstruct": "removing existing entities",
    "demolish": "removing existing entities",
    "repair": "repairing damaged entities",
    "put ammunition": "supplying ammunition to turrets",
    "ammo in": "supplying ammunition to turrets",
    "double": "extending an existing production line",
    "expand my": "extending an existing production line",
    "next to the existing": "extending an existing production line",
    "more assemblers": "extending an existing production line",
}
_UNITS_PER_MINUTE = {
    "minute": 1.0,
    "min": 1.0,
    "second": 60.0,
    "sec": 60.0,
    "hour": 1 / 60,
    "hr": 1 / 60,
}

CAPABILITIES_REPLY = (
    "I can build a production line when you give me a product and a rate, for "
    "example '60 red science per minute'. I can place standalone buildings such "
    "as radars, solar panels, turrets and chests and wire them to power. I can "
    "answer recipe, usage and research questions from this game's own data, "
    "including modded items. Everything I build waits for your approval first."
)


UNRECOGNIZED_REPLY = (
    "I'm not sure what you want built. Tell me a product and a rate, such "
    "as '60 red science per minute', or a building and how many, such as "
    "'place 2 radars'."
)

SEVERAL_THINGS_REPLY = (
    "That is more than one thing at once. Tell me one building and how many, "
    "such as 'place 40 solar panels', or one product and a rate."
)

# Where one message may hold several requests. Tried from the coarsest cut to
# the finest, and a cut is only taken when every piece stands on its own.
_SENTENCE_BREAK = re.compile(r"(?<=[.!?;])\s+|\s*;\s*")
_CLAUSE_BREAK = re.compile(
    r"\s*,\s*(?:and\s+(?:then\s+|also\s+)?|then\s+|also\s+|plus\s+)?"
    r"|\s+(?:and\s+then|and\s+also|then|also)\s+"
)
_AND_BREAK = re.compile(r"\s+(?:and|plus)\s+")
_PART_LEAD = re.compile(
    r"^(?:and\s+|then\s+|also\s*,?\s+|plus\s+|oh\s+and\s+|please\s+)+",
    re.IGNORECASE,
)
_PART_TAIL = re.compile(
    r"(?:\s*,)?\s+(?:while you(?:'re| are) at it|as well|too|on top(?: of that)?|"
    r"after that|when you(?:'re| are) done|please)\s*[.!]?$",
    re.IGNORECASE,
)
_LEADING_VERB = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+)?"
    r"(put up|put down|place|build|add|set up|install|make|produce|keep|"
    r"research|repair|upgrade|remove|clear out)\b",
    re.IGNORECASE,
)


# A piece that starts with a number or an article can borrow the verb of the
# first piece: "place 2 radars and 4 lamps".
_COUNTED = re.compile(
    r"^(?:\d+|an?|the|some|another|one|two|three|four|five|six|seven|eight|"
    r"nine|ten|a few|a couple of)\s+\S",
    re.IGNORECASE,
)
_FILLER_PARTS = frozenset({"also", "and", "then", "plus", "please", "oh", "ok", "okay"})


def _clean_part(text: str) -> str:
    part = _PART_LEAD.sub("", text.strip())
    part = _PART_TAIL.sub("", part)
    part = part.strip(" ,;").rstrip(".!").strip()
    return "" if part.lower().rstrip(".!") in _FILLER_PARTS else part


def split_candidates(raw: str) -> list[list[str]]:
    """Ways to cut one message into requests, coarsest first."""

    text = " ".join(raw.split())
    candidates: list[list[str]] = []
    pieces = [text]
    for pattern in (_SENTENCE_BREAK, _CLAUSE_BREAK, _AND_BREAK):
        pieces = [
            cut for piece in pieces for cut in pattern.split(piece) if cut.strip()
        ]
        parts = [part for part in (_clean_part(piece) for piece in pieces) if part]
        if 2 <= len(parts) <= MAX_REQUEST_PARTS and parts not in candidates:
            candidates.append(parts)
    return candidates


class CatalogSource(Protocol):
    def index(self, force: str) -> CatalogIndex: ...

    def supply(self, force: str) -> dict[str, int]: ...

    def inputs(self, force: str) -> set[str]: ...

    def observe(self, category: str, force: str, surface: str) -> dict[str, Any]: ...


def _reply(text: str) -> ReasonerDecision:
    return ReasonerDecision("reply", text, "", "", 1.0)


def _ask(text: str) -> ReasonerDecision:
    return ReasonerDecision("ask_clarifying_question", text, "", "", 1.0)


def _refuse(text: str, missing: str) -> ReasonerDecision:
    return ReasonerDecision("refuse", text, "", "", 1.0, missing_capability=missing)


def _listing(names: tuple[str, ...] | list[str], limit: int = 6) -> str:
    shown = [display_name(name) for name in names[:limit]]
    if len(names) > limit:
        shown.append(f"{len(names) - limit} more")
    if len(shown) <= 1:
        return "".join(shown)
    return ", ".join(shown[:-1]) + " and " + shown[-1]


def _amount(value: float) -> str:
    return f"{value:g}"


def _fortify_side(text: str) -> str | None:
    """The compass side of a 'wall and turret the west side' order, if it is one."""

    side = _SIDE.search(text)
    if side is None or text.endswith("?") or re.search(r"\d", text):
        return None
    if parse_site_order(text) is not None or _RATE.search(text) is not None:
        return None
    if any(word in text for word in _COMBAT):
        return None
    if not (
        _WALL_WORD.search(text)
        or _TURRET_WORD.search(text)
        or _DEFEND_WORD.search(text)
    ):
        return None
    return side.group(1)


def _unrecognized(decision: ReasonerDecision) -> bool:
    return decision.intent == "ask_clarifying_question" and decision.reply in {
        UNRECOGNIZED_REPLY,
        SEVERAL_THINGS_REPLY,
    }


def _with_text(event: BridgeEvent, text: str) -> BridgeEvent:
    return BridgeEvent(
        id=event.id,
        type=event.type,
        tick=event.tick,
        payload={**event.payload, "text": text},
    )


def _stocked_entity(
    index: CatalogIndex, supply: dict[str, int], types: tuple[str, ...]
) -> str:
    """The entity of one of these prototype types the depot holds most of."""

    stocked = [
        (supply.get(spec.item or spec.name, 0), spec.name)
        for spec in index.catalog.entities.values()
        if spec.type in types and supply.get(spec.item or spec.name, 0) > 0
    ]
    if not stocked:
        return ""
    return min(stocked, key=lambda value: (-value[0], value[1]))[1]


class CatalogReasoner:
    def __init__(
        self,
        source: CatalogSource,
        mission_reasoner: Reasoner | None = None,
        is_mission_request: Callable[[str], bool] | None = None,
    ) -> None:
        self._source = source
        self._mission_reasoner = mission_reasoner
        self._is_mission_request = is_mission_request

    def interpret_order(
        self, event: BridgeEvent, snapshot: WorldSnapshot
    ) -> BuildIntent:
        decision = self.decide(event, snapshot, [])
        return BuildIntent(
            goal=decision.skill, title=decision.title, rationale=decision.reply
        )

    def decide(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        active_executions: list[Any] | None = None,
    ) -> ReasonerDecision:
        """Decide one message, splitting it when it holds several requests.

        A message is only split when every piece is something this
        interpreter recognizes by itself. "Wall and turret the west side"
        stays whole because "wall" alone is no request.
        """

        raw = str(event.payload.get("text", "")).strip()
        # The finest cut that works wins: a coarser one would fold two jobs
        # into one piece and the second would be dropped without a word.
        for parts in reversed(split_candidates(raw)):
            parts = [
                part for part in parts if part.lower().rstrip("!.") not in _GREETINGS
            ]
            if len(parts) < 2:
                continue
            resolved = self._standalone_parts(event, snapshot, parts)
            if resolved is not None:
                return ReasonerDecision(
                    "several_requests", "", "", raw[:64], 1.0, parts=resolved
                )
        return self._decide_one(event, snapshot, active_executions)

    def _standalone_parts(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        parts: list[str],
    ) -> tuple[str, ...] | None:
        """The parts as stand-alone requests, or None when one is not one."""

        verb = _LEADING_VERB.match(parts[0])
        resolved: list[str] = []
        for part in parts:
            options = [part]
            if (
                verb is not None
                and _COUNTED.match(part)
                and not _LEADING_VERB.match(part)
            ):
                # "Place 2 radars and 4 lamps": the second part borrows the verb.
                options.append(f"{verb.group(1)} {part}")
            chosen = next(
                (
                    option
                    for option in options
                    if not _unrecognized(
                        self._decide_one(_with_text(event, option), snapshot, [])
                    )
                ),
                None,
            )
            if chosen is None:
                return None
            resolved.append(chosen)
        return tuple(resolved)

    def _decide_one(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        active_executions: list[Any] | None = None,
    ) -> ReasonerDecision:
        raw = str(event.payload.get("text", "")).strip()
        text = " ".join(raw.lower().split())
        force = str(event.payload.get("force") or "player")
        surface = str(event.payload.get("surface") or "nauvis")
        if not text or text.rstrip("!.") in _GREETINGS:
            return _reply("I'm here. " + CAPABILITIES_REPLY)
        if re.search(r"what can you do|what do you do|how do you work", text):
            return _reply(CAPABILITIES_REPLY)
        side = _fortify_side(text)
        research = _RESEARCH.match(text) if side is None else None
        if research is not None:
            decision = self._research(raw, research.group("technology"), force)
            if decision is not None:
                return decision
        if (
            side is None
            and self._mission_reasoner is not None
            and self._is_mission_request is not None
            and self._is_mission_request(text)
        ):
            return self._mission_reasoner.decide(
                event, snapshot, active_executions or []
            )
        if any(word in text for word in _COMBAT) and re.search(
            r"biter|nest|enemy|enemies|spawner|worm|spitter", text
        ):
            return _refuse(
                "I don't fight. I can build and supply defences such as walls and "
                "turrets, but attacking enemies is outside what I'm allowed to do.",
                "autonomous combat",
            )
        try:
            index = self._source.index(force)
        except Exception as exc:
            return _refuse(
                f"I could not read this game's catalog, so I can't plan that: {exc}",
                "catalog access",
            )
        question = self._question(text, index, force, surface)
        if question is not None:
            return question
        swap = _REPLACE.search(text)
        if swap is not None:
            old = index.resolve(_plain(swap.group("old")))
            new = index.resolve(_plain(swap.group("new")))
            if old.found and new.found:
                return ReasonerDecision(
                    intent="site_work",
                    reply=(
                        f"I'll look for {display_name(old.name)} here and draft a "
                        f"plan to swap them for {display_name(new.name)}."
                    ),
                    skill="",
                    title=raw[:64],
                    confidence=0.8,
                    site_operation="upgrade",
                    site_target=display_name(old.name),
                    site_upgrade_to=display_name(new.name),
                )
        if side is not None:
            return self._fortify(raw, text, side, index, force)
        transfer = _TRANSFER.match(text)
        if transfer is not None:
            return self._transfer(raw, transfer, index, force)
        if self._mission_reasoner is not None and parse_site_order(text) is not None:
            # Remove, upgrade, repair and ammunition orders have their own
            # typed planner.
            return self._mission_reasoner.decide(
                event, snapshot, active_executions or []
            )
        for phrase, missing in _SITE_WORK.items():
            if phrase in text:
                return _refuse(
                    f"I can't do that yet: {missing} is not something I can plan. "
                    "I can build new production and place standalone buildings.",
                    missing,
                )
        stock = standing_stock_request(text)
        if stock is not None:
            return self._stock(raw, [stock], index, force)
        if re.search(r"\bmall\b", text):
            wanted = [
                (match.group("item"), int(match.group("count")))
                for match in _MALL_ITEM.finditer(text)
            ]
            if not wanted and re.search(
                r"\b(?:starter|startup|start-up|basic|first|early)\b", text
            ):
                return self._stock(raw, list(STARTER_MALL), index, force, mall=True)
            if not wanted:
                return _ask(
                    "Which items should the mall keep ready, and how many of "
                    "each? For example 'a mall that keeps 50 yellow belts and 50 "
                    "inserters ready'. Or say 'set up a starter mall' for belts, "
                    "underground belts, inserters and assemblers."
                )
            return self._stock(
                raw,
                wanted,
                index,
                force,
                mall=True,
                robots=bool(re.search(r"\b(?:ro)?bots?\b|\brobotic\b", text)),
            )
        rate = _RATE.search(text)
        if rate is not None:
            return self._production(raw, rate, index)
        place = _PLACE.match(text)
        if place is not None:
            decision = self._place(raw, place, index, force)
            if decision is not None:
                return decision
        return ReasonerDecision(
            "ask_clarifying_question", UNRECOGNIZED_REPLY, "", "", 0.0
        )

    # -- questions --------------------------------------------------------

    def _question(
        self, text: str, index: CatalogIndex, force: str, surface: str
    ) -> ReasonerDecision | None:
        recipe = _RECIPE_QUESTION.search(text)
        if recipe is not None:
            return self._recipe_answer(recipe.group("item"), index)
        usage = _USE_QUESTION.search(text)
        if usage is not None:
            return self._usage_answer(usage.group("item"), index)
        if "research" in text and re.search(r"what|which|next|should", text):
            return self._research_answer(index)
        if re.search(r"\bpower\b|electric", text) and re.search(
            r"^(is|are|how|what|do|does)\b|\?$", text
        ):
            return self._power_answer(force, surface)
        if text.startswith("why") or "not working" in text or "not making" in text:
            return _refuse(
                "I can't diagnose an individual machine yet. I can read production, "
                "power and logistics totals, but not why one machine is idle.",
                "per-machine diagnosis",
            )
        return None

    def _unknown(self, resolution: Resolution) -> ReasonerDecision:
        if resolution.ambiguous:
            names = [match.name for match in resolution.candidates]
            return _ask(
                f"'{resolution.phrase}' could be {_listing(names)}. Which one do "
                "you mean?"
            )
        return _refuse(
            f"Nothing called '{resolution.phrase}' exists in this game's catalog, "
            "so I can't work with it. Check the name, or tell me what it is made from.",
            f"unknown prototype: {resolution.phrase}",
        )

    def _recipe_answer(self, phrase: str, index: CatalogIndex) -> ReasonerDecision:
        resolution = index.resolve(phrase)
        if not resolution.found:
            return self._unknown(resolution)
        recipes = index.recipes_making(resolution.name)
        name = display_name(resolution.name)
        if not recipes:
            return _reply(
                f"No recipe makes {name} in this game. It is a raw resource or "
                "comes from somewhere other than crafting."
            )
        recipe = recipes[0]
        parts = [
            f"{_amount(part.amount)} {display_name(part.name)}"
            for part in recipe.ingredients
        ]
        made = next(
            (p.amount for p in recipe.products if p.name == resolution.name), 1.0
        )
        text = (
            f"{_amount(made)} {name} takes {', '.join(parts) or 'nothing'} and "
            f"{_amount(recipe.energy)} seconds"
        )
        machines = index.machines_for(recipe)
        if machines:
            text += f", crafted in {_listing(machines, 3)}"
        text += "."
        if not recipe.enabled:
            technologies = index.unlocking_technologies(recipe.name)
            if technologies:
                text += (
                    f" The recipe is locked until you research "
                    f"{_listing(technologies, 3)}."
                )
            else:
                text += " The recipe is not unlocked yet."
        if len(recipes) > 1:
            others = [value.name for value in recipes[1:]]
            text += f" Other recipes also make it: {_listing(others, 3)}."
        return _reply(text)

    def _usage_answer(self, phrase: str, index: CatalogIndex) -> ReasonerDecision:
        resolution = index.resolve(phrase)
        if not resolution.found:
            return self._unknown(resolution)
        details = index.describe(resolution.name)
        name = display_name(resolution.name)
        sentences: list[str] = []
        products = details.get("example_products") or []
        if products:
            sentences.append(
                f"The {name} is a crafting machine. It makes {_listing(products, 10)}."
            )
        elif details.get("entity_type"):
            sentences.append(
                f"The {name} is a {display_name(str(details['entity_type']))} building."
            )
        used = details.get("used_in") or []
        if used:
            sentences.append(f"It is an ingredient in {_listing(used, 8)}.")
        if not sentences:
            sentences.append(
                f"{name.capitalize()} exists in this game, but no recipe uses it and "
                "it is not a crafting machine, so the game data does not say more."
            )
        return _reply(" ".join(sentences))

    def _research_answer(self, index: CatalogIndex) -> ReasonerDecision:
        ready = index.available_research()
        if not ready:
            return _reply(
                "Nothing is available to research right now. Every technology is "
                "either done or waiting on a prerequisite or a trigger."
            )
        lines = []
        for spec in ready[:3]:
            unlocks = index.technology_unlocks(spec.name)
            packs = _listing(tuple(spec.science_ingredients), 4)
            line = display_name(spec.name)
            if packs:
                line += f" ({_amount(spec.unit_count)} x {packs})"
            else:
                line += " (unlocked by doing something in the world, not by science)"
            if unlocks:
                line += f", which unlocks {_listing(unlocks, 3)}"
            lines.append(line)
        return _reply(
            "The cheapest technologies you can research now are: "
            + "; ".join(lines)
            + f". {len(ready)} are available in total."
        )

    def _power_answer(self, force: str, surface: str) -> ReasonerDecision:
        try:
            data = dict(self._source.observe("power", force, surface).get("data") or {})
        except Exception as exc:
            return _refuse(
                f"I could not read the power network: {exc}", "power observation"
            )
        power = dict(data.get("power") or {})
        machines = dict(data.get("machine_status") or {})
        satisfaction = float(power.get("satisfaction", 1.0))
        generated_kw = float(power.get("generated_watts", 0)) / 1000
        unpowered = int(machines.get("no_power", 0)) + int(machines.get("low_power", 0))
        state = "healthy" if satisfaction >= 0.99 and unpowered == 0 else "short"
        return _reply(
            f"Your power network looks {state}: electric satisfaction is "
            f"{satisfaction:.0%}, about {generated_kw:,.0f} kW is being generated, "
            f"and {unpowered} of {int(machines.get('total', 0))} sampled machines "
            "are low on power."
        )

    def _research(self, raw: str, phrase: str, force: str) -> ReasonerDecision | None:
        """A 'research oil processing' order, when it names one technology."""

        try:
            index = self._source.index(force)
        except Exception:
            return None
        wanted = frozenset(tokens(phrase))
        name = phrase.strip().replace(" ", "-")
        if name not in index.technologies:
            name = next(
                (
                    value
                    for value in index.search_technologies(phrase, limit=3)
                    if frozenset(tokens(value)) == wanted
                ),
                "",
            )
        spec = index.technologies.get(name)
        if spec is None:
            return None
        shown = display_name(name)
        if spec.researched:
            return _reply(f"{shown.capitalize()} is already researched.")
        missing = index.missing_research(name)
        triggered = [
            value for value in missing if index.technologies[value].research_trigger
        ]
        steps = f"That takes {_listing(missing)}." if len(missing) > 1 else ""
        if triggered:
            steps += (
                f" {_listing(triggered).capitalize()} unlocks from something done "
                "in the world, not from science, so I'll plan that step as a build."
            )
        return ReasonerDecision(
            intent="create_mission",
            reply=(
                f"I'll plan the research for {shown}. {steps.strip()} You will get "
                "the mission to approve first, and your labs do the science."
            ).replace("  ", " "),
            skill="",
            title=f"Research {shown}",
            confidence=0.9,
            mission_kind="technology_progression",
            mission_objective=raw,
            completion_target=name,
            allow_research=True,
        )

    # -- work -------------------------------------------------------------

    def _production(
        self, raw: str, match: re.Match[str], index: CatalogIndex
    ) -> ReasonerDecision:
        phrase = match.group("item").strip()
        for word in ("of ", "more ", "extra "):
            if phrase.startswith(word):
                phrase = phrase[len(word) :]
        quality = next((w for w in QUALITY_WORDS if re.search(rf"\b{w}\b", phrase)), "")
        if quality:
            return _refuse(
                "I can't plan for item quality yet. I can build the same line at "
                "normal quality if you ask without the quality.",
                "quality-aware production",
            )
        rate = float(match.group("count")) * _UNITS_PER_MINUTE[match.group("unit")]
        resolution = index.resolve(phrase)
        if not resolution.found:
            return self._unknown(resolution)
        name = display_name(resolution.name)
        obstacle = production_obstacle(index, resolution.name)
        if obstacle is not None:
            return obstacle
        # A recipe that takes a fluid is planned like any other. The mission
        # is checked before it is staged, and that check names a missing
        # fluid supply or a machine no layout covers yet.
        return ReasonerDecision(
            intent="create_mission",
            reply=(
                f"I'll plan a line for {_amount(rate)} {name} per minute. You will "
                "get the plan to approve before anything is built."
            ),
            skill="",
            title=f"{_amount(rate)} {name} per minute",
            confidence=0.9,
            mission_kind="production_campaign",
            mission_objective=raw,
            completion_target=resolution.name,
            completion_amount=rate,
            allow_research=False,
        )

    def _place(
        self, raw: str, match: re.Match[str], index: CatalogIndex, force: str
    ) -> ReasonerDecision | None:
        phrase = match.group("item").strip()
        for filler in ("some ", "new ", "another ", "the ", "my ", "more "):
            if phrase.startswith(filler):
                phrase = phrase[len(filler) :]
        if re.search(r"\b(and|for|with|that|to|from)\b", phrase):
            return _ask(SEVERAL_THINGS_REPLY)
        count_text = (match.group("count") or "a").strip()
        count = (
            int(count_text) if count_text.isdigit() else NUMBER_WORDS.get(count_text, 1)
        )
        matches = index.search(phrase, limit=4)
        if not matches:
            return self._unknown(Resolution(phrase))
        best = matches[0]
        if best.score < 90:
            if best.score < 60:
                return None
            return _ask(
                f"Did you mean {_listing([m.name for m in matches], 3)}? Tell me "
                "the exact building and how many."
            )
        entity = next(
            (
                value
                for value in index.catalog.entities.values()
                if value.item == best.name or value.name == best.name
            ),
            None,
        )
        if entity is None:
            return None
        name = display_name(entity.name)
        if count > 200:
            return _ask(f"{count} {name} is a lot. How many do you really want?")
        stock = self._source.supply(force).get(entity.item, 0)
        if stock < count:
            recipes = index.recipes_making(entity.item)
            locked = next((r for r in recipes if not r.enabled), None)
            if locked is not None and not any(r.enabled for r in recipes):
                technologies = index.unlocking_technologies(locked.name)
                needed = index.missing_research(technologies[0]) if technologies else ()
                return _refuse(
                    f"I can't place a {name}: it is not unlocked. It needs the "
                    f"research {_listing(needed or technologies, 4) or 'for it'}, "
                    "and there is none in the depot.",
                    f"locked recipe: {locked.name}",
                )
            return _refuse(
                f"I can't place {count} {name}: the depot holds {stock}. Add "
                f"{count - stock} more to a supply chest and ask again.",
                f"missing material: {entity.item}",
            )
        if entity.type not in SELF_CONTAINED_TYPES:
            return _refuse(
                f"I can't place a {name} on its own yet. A "
                f"{display_name(entity.type)} needs connections such as belts, "
                "pipes, rails or fuel that I can only build as part of a "
                "production line.",
                f"standalone placement of {entity.type}",
            )
        near = (match.group("near") or "").strip()
        anchor = "player" if near in {"me", "here"} else "depot"
        return ReasonerDecision(
            intent="create_mission",
            reply=(
                f"I'll place {count} {name} near the {anchor} and connect "
                "power where it is needed. You will get the plan to approve first."
            ),
            skill="",
            title=f"Place {count} {name}",
            confidence=0.9,
            mission_kind="composed_operations",
            mission_objective=raw,
            allow_research=False,
            operations=(
                {
                    "op": "place",
                    "id": "placement-1",
                    "entity": entity.name,
                    "count": count,
                    "near": anchor,
                },
            ),
        )

    def _transfer(
        self,
        raw: str,
        match: re.Match[str],
        index: CatalogIndex,
        force: str,
    ) -> ReasonerDecision:
        """Belt an item from its registered input chest into a new chest."""

        resolution = index.resolve(match.group("item").strip())
        if not resolution.found:
            return self._unknown(resolution)
        item = resolution.name
        name = display_name(item)
        if item not in self._source.inputs(force):
            return _refuse(
                f"No chest is registered as an input for {name}, so I have "
                f"nothing to take it from. Select the chest and run '/fc input "
                f"add {item} <rate>', then ask again.",
                f"registered input: {item}",
            )
        supply = self._source.supply(force)
        wanted = match.group("chest").strip()
        chest = ""
        if wanted not in {"chest", ""}:
            named = index.resolve(wanted)
            spec = index.catalog.entities.get(named.name) if named.found else None
            if spec is None or spec.type not in {"container", "logistic-container"}:
                return self._unknown(Resolution(wanted, candidates=named.candidates))
            chest = spec.name
            if supply.get(spec.item or spec.name, 0) < 1:
                return _refuse(
                    f"I can't build a {display_name(chest)}: the depot holds "
                    "none. Add one to a supply chest and ask again.",
                    f"missing material: {spec.item or spec.name}",
                )
        else:
            chest = _stocked_entity(index, supply, ("container",))
            if not chest:
                return _refuse(
                    "I can't build the new chest: the depot holds no chests. "
                    "Add one to a supply chest and ask again.",
                    "missing material: chest",
                )
        near = (match.group("near") or "").strip()
        anchor = "player" if near in {"me", "here"} else "depot"
        return ReasonerDecision(
            intent="create_mission",
            reply=(
                f"I'll belt {name} from your registered {name} chest into a new "
                f"{display_name(chest)} near the {anchor}, with an inserter at "
                "each end wired to power. You will get the plan to approve first."
            ),
            skill="",
            title=f"Belt {name} into a new chest"[:64],
            confidence=0.9,
            mission_kind="composed_operations",
            mission_objective=raw,
            allow_research=False,
            operations=(
                {
                    "op": "transfer",
                    "id": "transfer-1",
                    "item": item,
                    "entity": chest,
                    "near": anchor,
                },
            ),
        )

    def _fortify(
        self, raw: str, text: str, side: str, index: CatalogIndex, force: str
    ) -> ReasonerDecision:
        """A wall line, a turret line, or both along one side of the base."""

        defend = _DEFEND_WORD.search(text) is not None
        want_wall = defend or _WALL_WORD.search(text) is not None
        want_turret = defend or _TURRET_WORD.search(text) is not None
        supply = self._source.supply(force)
        wall = _stocked_entity(index, supply, ("wall",)) if want_wall else ""
        turret = _stocked_entity(index, supply, ("ammo-turret",)) if want_turret else ""
        missing = []
        if want_wall and not wall:
            missing.append("walls")
        if want_turret and not turret:
            missing.append("gun turrets")
        if missing:
            return _refuse(
                f"I can't build that line yet: the depot holds no "
                f"{' or '.join(missing)}. Add some to a supply chest and ask again.",
                f"missing material: {' and '.join(missing)}",
            )
        parts = [display_name(name) for name in (wall, turret) if name]
        line = " and ".join(parts)
        return ReasonerDecision(
            intent="create_mission",
            reply=(
                f"I'll run a {line} line along the {side} side of your base, "
                "sized to the base and to what the depot holds"
                + (", and load the turrets with ammunition" if turret else "")
                + ". You will get the plan to approve first."
            ),
            skill="",
            title=f"Defend the {side} side",
            confidence=0.9,
            mission_kind="composed_operations",
            mission_objective=raw,
            allow_research=False,
            operations=(
                {
                    "op": "fortify",
                    "id": f"{side}-line",
                    "side": side,
                    "wall": wall,
                    "turret": turret,
                },
            ),
        )

    def _stock(
        self,
        raw: str,
        wanted: list[tuple[str, int]] | list[tuple[str, int, float]],
        index: CatalogIndex,
        force: str,
        *,
        mall: bool = False,
        robots: bool = False,
    ) -> ReasonerDecision:
        return resolve_stock_order(
            ReasonerDecision(
                intent="keep_stocked",
                reply="",
                skill="",
                title=raw[:64],
                confidence=0.9,
                stock_targets=tuple(
                    {
                        "item": str(entry[0]).strip(),
                        "count": entry[1],
                        **({"rate": entry[2]} if len(entry) > 2 else {}),
                    }
                    for entry in wanted
                ),
                stock_mall=mall,
                stock_robots=robots,
            ),
            index,
            self._source.supply(force),
            raw,
        )
