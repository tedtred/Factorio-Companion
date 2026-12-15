from __future__ import annotations

import re
from dataclasses import dataclass

_SKILL_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("fix_power", ("power", "electric", "steam", "brownout")),
    ("expand_smelting", ("smelting", "iron", "copper", "steel", "furnace")),
    ("start_red_science", ("red science", "automation science")),
    ("start_green_science", ("green science", "logistic science")),
    ("defend_base", ("defend", "defense", "turret", "wall", "biters")),
    (
        "progress_to_blue_science",
        ("blue science", "chemical science", "oil", "progress"),
    ),
)


def choose_skill(text: str) -> str:
    normalized = text.lower()
    for skill, aliases in _SKILL_ALIASES:
        if any(alias in normalized for alias in aliases):
            return skill
    if "red" in normalized:
        return "start_red_science"
    if "green" in normalized:
        return "start_green_science"
    if "blue" in normalized or "start" in normalized or "bootstrap" in normalized:
        return "progress_to_blue_science"
    return "fix_power"


@dataclass(frozen=True, slots=True)
class SiteOrder:
    """A request to change what is already built.

    The operation is remove, upgrade, repair, load_ammo, or refuel.
    """

    operation: str
    target: str = ""
    radius: float = 0.0
    upgrade_to: str = ""


_QUESTION_PREFIXES = (
    "how ",
    "why ",
    "what ",
    "when ",
    "where ",
    "should ",
    "is ",
    "are ",
    "does ",
    "do i ",
    "can i ",
)
_REMOVE = re.compile(
    r"\b(remove|deconstruct|demolish|dismantle|delete|tear (?:out|down|up)|"
    r"get rid of|clear out|clear away|clear)\b"
)
_UPGRADE = re.compile(r"\bupgrade\b")
_REPAIR = re.compile(r"\b(repair|heal|patch up|fix up)\b")
_AMMO = re.compile(r"\b(ammo|ammunition|magazines?|rounds|bullets|shells)\b")
_AMMO_VERB = re.compile(
    r"\b(put|load|reload|fill|refill|supply|resupply|stock|restock|give|add|"
    r"feed|arm|rearm|top up)\b"
)
_TURRET = re.compile(r"\b((?:[a-z]+ )?turrets?|guns?)\b")
_REFUEL = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+)?(?:go\s+(?:and\s+)?)?"
    r"(?:refuel|re-fuel|fuel up|fuel|gas up)\s+(?P<target>.+)$"
)
_FUEL_INTO = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+)?"
    r"(?:put|load|add|top up)\s+(?:some\s+|more\s+)?(?:fuel|coal|wood)\s+"
    r"(?:in|into|in to)\s+(?P<target>.+)$"
)
_RADIUS = re.compile(
    r"(?:within|radius(?: of)?|around|in a)\s+(\d+(?:\.\d+)?)|"
    r"(\d+(?:\.\d+)?)\s*(?:tiles?|squares?)"
)
_RATE_WORDS = re.compile(r"\bper (?:minute|second|hour)\b|\ba minute\b|/\s*min\b")
_TARGET_STOP = re.compile(
    r"\b(within|near|nearby|around|here|there|at|in|inside|from|next|by|"
    r"please|for|so|and then|that|which)\b|[.,;!?]"
)
_FILLER = frozenset(
    {
        "the",
        "my",
        "our",
        "all",
        "of",
        "these",
        "this",
        "those",
        "that",
        "every",
        "any",
        "old",
        "existing",
        "damaged",
        "broken",
        "up",
        "out",
        "some",
    }
)
# Things site work never touches; these orders belong to other planners.
_NOT_SITE_TARGETS = frozenset(
    {
        "tree",
        "trees",
        "rock",
        "rocks",
        "cliff",
        "cliffs",
        "biter",
        "biters",
        "nest",
        "nests",
        "enemy",
        "enemies",
        "pollution",
        "power",
        "research",
    }
)
# Common player nicknames for vanilla belt tiers.
_NICKNAMES = {"red": "fast", "blue": "express", "green": "turbo"}


def parse_site_order(text: str) -> SiteOrder | None:
    """Recognize plain remove, upgrade, and repair orders without a model."""

    lowered = " ".join(text.lower().split())
    if not lowered or lowered.endswith("?") or lowered.startswith(_QUESTION_PREFIXES):
        return None
    turret = _TURRET.search(lowered)
    if (
        turret is not None
        and _AMMO.search(lowered) is not None
        and _AMMO_VERB.search(lowered) is not None
    ):
        radius_match = _RADIUS.search(lowered)
        radius = (
            float(radius_match.group(1) or radius_match.group(2))
            if radius_match
            else 0.0
        )
        words = [
            word
            for word in turret.group(1).split()
            if word not in _FILLER and word not in {"in", "into", "to", "with"}
        ]
        target = " ".join(words)
        if target in {"gun", "guns"}:
            target = "turret"
        return SiteOrder("load_ammo", target, radius)
    refuel = _REFUEL.match(lowered) or _FUEL_INTO.match(lowered)
    if refuel is not None and _RATE_WORDS.search(lowered) is None:
        radius_match = _RADIUS.search(lowered)
        radius = (
            float(radius_match.group(1) or radius_match.group(2))
            if radius_match
            else 0.0
        )
        return SiteOrder("refuel", _clean_phrase(refuel.group("target")), radius)
    match = _UPGRADE.search(lowered)
    operation = "upgrade"
    if match is None:
        match = _REPAIR.search(lowered)
        operation = "repair"
    if match is None:
        match = _REMOVE.search(lowered)
        operation = "remove"
    if match is None:
        return None
    radius_match = _RADIUS.search(lowered)
    radius = (
        float(radius_match.group(1) or radius_match.group(2)) if radius_match else 0.0
    )
    rest = lowered[match.end() :]
    upgrade_to = ""
    if operation == "upgrade":
        rest, separator, destination = rest.partition(" to ")
        if separator:
            upgrade_to = _clean_phrase(destination)
    target = _clean_phrase(rest)
    if set(target.split()) & _NOT_SITE_TARGETS:
        return None
    return SiteOrder(operation, target, radius, upgrade_to)


def _clean_phrase(value: str) -> str:
    stop = _TARGET_STOP.search(value)
    if stop is not None:
        value = value[: stop.start()]
    words = [
        _NICKNAMES.get(word, word)
        for word in value.split()
        if word not in _FILLER and not word.replace(".", "").isdigit()
    ]
    return " ".join(words[:4])
