from __future__ import annotations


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
