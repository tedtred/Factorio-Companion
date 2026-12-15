"""Player slang for catalog names.

This is the one place where community nicknames live. An entry only applies
when its target exists in the live catalog, so a mod that removes or renames
the prototype simply loses the nickname. Planning code never reads this.
"""

from __future__ import annotations

NICKNAMES: dict[str, str] = {
    "red science": "automation-science-pack",
    "red science pack": "automation-science-pack",
    "green science": "logistic-science-pack",
    "green science pack": "logistic-science-pack",
    "blue science": "chemical-science-pack",
    "blue science pack": "chemical-science-pack",
    "black science": "military-science-pack",
    "grey science": "military-science-pack",
    "gray science": "military-science-pack",
    "purple science": "production-science-pack",
    "yellow science": "utility-science-pack",
    "white science": "space-science-pack",
    "green circuit": "electronic-circuit",
    "green chip": "electronic-circuit",
    "red circuit": "advanced-circuit",
    "red chip": "advanced-circuit",
    "blue circuit": "processing-unit",
    "blue chip": "processing-unit",
    "belt": "transport-belt",
    "yellow belt": "transport-belt",
    "red belt": "fast-transport-belt",
    "blue belt": "express-transport-belt",
    "gear": "iron-gear-wheel",
    "cable": "copper-cable",
    "wire": "copper-cable",
    "pole": "small-electric-pole",
    "wall": "stone-wall",
    "turret": "gun-turret",
    "ammo": "firearm-magazine",
    "engine": "engine-unit",
    "electric engine": "electric-engine-unit",
    "solar": "solar-panel",
    "assembler": "assembling-machine-1",
    "chest": "wooden-chest",
}

NUMBER_WORDS: dict[str, int] = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "twelve": 12,
    "twenty": 20,
    "a couple of": 2,
    "a few": 3,
}

QUALITY_WORDS = ("uncommon", "rare", "epic", "legendary", "quality")
