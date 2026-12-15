"""Lookup over the live prototype catalog.

Everything here is derived from what the running game exported, so it works
the same for vanilla and for any mod set. The model is told to answer recipe
and technology questions from these lookups and never from memory.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from factorio_companion.domain.technology import TechnologySpec
from factorio_companion.planning.catalog import PrototypeCatalog, RecipeSpec

from .lexicon import NICKNAMES

_WORD = re.compile(r"[a-z0-9]+")


def tokens(text: str) -> tuple[str, ...]:
    """Lower-case words with a naive singular form, so "gears" meets "gear"."""

    words = _WORD.findall(text.lower().replace("_", " "))
    return tuple(_singular(word) for word in words)


def _singular(word: str) -> str:
    if len(word) > 3 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


_STEM_SUFFIXES = ("er", "or", "ing", "ed")
# A match on word stems ("zone scanner" for zone-scan) counts for this much
# less than the same match on whole words, so an exact name always wins.
_STEM_PENALTY = 8.0


def _stem(word: str) -> str:
    """The word without a common ending, so "scanner" meets "scan"."""

    for suffix in _STEM_SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            stem = word[: -len(suffix)]
            if len(stem) >= 4 and stem[-1] == stem[-2]:
                stem = stem[:-1]
            return stem
    return word


def stems(words: Iterable[str]) -> frozenset[str]:
    return frozenset(_stem(word) for word in words)


def display_name(name: str) -> str:
    return name.replace("-", " ")


@dataclass(frozen=True)
class Match:
    name: str
    kind: str
    score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": display_name(self.name),
            "kind": self.kind,
            "score": round(self.score, 1),
        }


@dataclass(frozen=True)
class Resolution:
    """The result of turning a player's phrase into one catalog name."""

    phrase: str
    name: str = ""
    kind: str = ""
    candidates: tuple[Match, ...] = ()

    @property
    def found(self) -> bool:
        return bool(self.name)

    @property
    def ambiguous(self) -> bool:
        return not self.name and len(self.candidates) > 1


class CatalogIndex:
    def __init__(
        self,
        catalog: PrototypeCatalog,
        technologies: Iterable[TechnologySpec] = (),
    ) -> None:
        self.catalog = catalog
        self.technologies = {value.name: value for value in technologies}
        self._kinds: dict[str, str] = {}
        for recipe in catalog.recipes.values():
            for part in (*recipe.ingredients, *recipe.products):
                self._kinds.setdefault(part.name, part.type)
        for name in catalog.items:
            self._kinds[name] = "item"
        for name in catalog.entities:
            self._kinds.setdefault(name, "entity")
        for name in catalog.machines:
            self._kinds.setdefault(name, "entity")
        self._tokens = {name: frozenset(tokens(name)) for name in self._kinds}
        self._stems = {name: stems(have) for name, have in self._tokens.items()}
        self._technology_tokens = {
            name: frozenset(tokens(name)) for name in self.technologies
        }
        self._unlocked_by: dict[str, list[str]] = {}
        for technology in self.technologies.values():
            for effect in technology.effects:
                data = effect.to_dict()
                if data.get("type") == "unlock-recipe" and data.get("recipe"):
                    self._unlocked_by.setdefault(str(data["recipe"]), []).append(
                        technology.name
                    )

    # -- search -----------------------------------------------------------

    def search(self, query: str, limit: int = 8) -> tuple[Match, ...]:
        wanted = frozenset(tokens(query))
        if not wanted:
            return ()
        matches: list[Match] = []
        nickname = NICKNAMES.get(" ".join(tokens(query)))
        if nickname and nickname in self._kinds:
            matches.append(Match(nickname, self._kinds[nickname], 95.0))
        wanted_stems = stems(wanted)
        for name, have in self._tokens.items():
            score = _score(wanted, have)
            if score <= 0:
                # Mods name prototypes in shorthand: the Zone Scanner is
                # zone-scan. Compare word stems before giving up.
                score = max(
                    0.0, _score(wanted_stems, self._stems[name]) - _STEM_PENALTY
                )
            if score > 0 and name != nickname:
                matches.append(Match(name, self._kinds[name], score))
        matches.sort(key=lambda value: (-value.score, len(value.name), value.name))
        return tuple(matches[: max(1, limit)])

    def suggest(self, query: str, limit: int = 8) -> tuple[Match, ...]:
        """Names that share any word with the query, closest first.

        For a search that found nothing. These are guesses to show, never
        names to act on, so ``resolve`` does not use them.
        """

        wanted = stems(tokens(query))
        if not wanted:
            return ()
        found = {match.name for match in self.search(query, limit=limit)}
        matches: list[Match] = []
        for name, have in self._stems.items():
            shared = len(wanted & have)
            if shared and name not in found:
                score = 50.0 * shared / len(wanted | have)
                matches.append(Match(name, self._kinds[name], score))
        matches.sort(key=lambda value: (-value.score, len(value.name), value.name))
        return tuple(matches[: max(1, limit)])

    def resolve(self, phrase: str) -> Resolution:
        """Pick one catalog name for a phrase, or report why that is unsafe."""

        matches = self.search(phrase, limit=6)
        if not matches:
            return Resolution(phrase)
        best = matches[0]
        runner_up = matches[1].score if len(matches) > 1 else 0.0
        if best.score >= 90 or (best.score >= 60 and best.score - runner_up >= 10):
            return Resolution(phrase, best.name, best.kind, matches)
        return Resolution(phrase, candidates=matches)

    def search_technologies(self, query: str, limit: int = 5) -> tuple[str, ...]:
        wanted = frozenset(tokens(query))
        scored = [
            (_score(wanted, have), name)
            for name, have in self._technology_tokens.items()
        ]
        scored = [value for value in scored if value[0] > 0]
        scored.sort(key=lambda value: (-value[0], value[1]))
        return tuple(name for _, name in scored[:limit])

    # -- recipes ----------------------------------------------------------

    def recipes_making(self, name: str) -> tuple[RecipeSpec, ...]:
        recipes = [
            recipe
            for recipe in self.catalog.recipes.values()
            if any(product.name == name for product in recipe.products)
        ]
        recipes.sort(
            key=lambda recipe: (
                not recipe.enabled,
                recipe.name != name,
                len(recipe.products),
                recipe.name,
            )
        )
        return tuple(recipes)

    def recipes_using(self, name: str) -> tuple[RecipeSpec, ...]:
        recipes = [
            recipe
            for recipe in self.catalog.recipes.values()
            if any(part.name == name for part in recipe.ingredients)
        ]
        recipes.sort(key=lambda recipe: (not recipe.enabled, recipe.name))
        return tuple(recipes)

    def machines_for(self, recipe: RecipeSpec) -> tuple[str, ...]:
        return tuple(
            sorted(
                machine.name
                for machine in self.catalog.machines.values()
                if recipe.category in machine.categories
            )
        )

    def unlocking_technologies(self, recipe_name: str) -> tuple[str, ...]:
        return tuple(sorted(self._unlocked_by.get(recipe_name, ())))

    def missing_research(self, technology: str) -> tuple[str, ...]:
        """Unresearched technologies needed for ``technology``, prerequisites first."""

        ordered: list[str] = []
        seen: set[str] = set()

        def visit(name: str) -> None:
            spec = self.technologies.get(name)
            if spec is None or spec.researched or name in seen:
                return
            seen.add(name)
            for prerequisite in spec.prerequisites:
                visit(prerequisite)
            ordered.append(name)

        visit(technology)
        return tuple(ordered)

    def available_research(self) -> tuple[TechnologySpec, ...]:
        """Technologies that can be researched right now, cheapest first."""

        ready = [
            spec
            for spec in self.technologies.values()
            if spec.enabled
            and not spec.researched
            and all(
                self.technologies.get(name) is None
                or self.technologies[name].researched
                for name in spec.prerequisites
            )
        ]
        ready.sort(
            key=lambda spec: (
                spec.unit_count * max(1, len(spec.science_ingredients)),
                spec.name,
            )
        )
        return tuple(ready)

    def technology_unlocks(self, technology: str) -> tuple[str, ...]:
        spec = self.technologies.get(technology)
        if spec is None:
            return ()
        return tuple(
            str(effect.to_dict().get("recipe"))
            for effect in spec.effects
            if effect.to_dict().get("type") == "unlock-recipe"
        )

    # -- tool payloads ----------------------------------------------------

    def recipe_payload(self, recipe: RecipeSpec) -> dict[str, Any]:
        return {
            "recipe": recipe.name,
            "enabled": recipe.enabled,
            "seconds": recipe.energy,
            "category": recipe.category,
            "made_in": list(self.machines_for(recipe)),
            "ingredients": [
                {"name": part.name, "amount": part.amount, "type": part.type}
                for part in recipe.ingredients
            ],
            "products": [
                {
                    "name": part.name,
                    "amount": part.amount,
                    "type": part.type,
                    "probability": part.probability,
                }
                for part in recipe.products
            ],
            "unlocked_by": list(self.unlocking_technologies(recipe.name)),
        }

    def describe(self, name: str) -> dict[str, Any]:
        if name not in self._kinds and name not in self.technologies:
            return {"ok": False, "error": f"{name} is not in this game's catalog"}
        result: dict[str, Any] = {
            "ok": True,
            "name": name,
            "display_name": display_name(name),
            "kind": self._kinds.get(name, "technology"),
        }
        item = self.catalog.items.get(name)
        if item is not None:
            result["stack_size"] = item.stack_size
            result["available"] = item.available
        entity = next(
            (
                value
                for value in self.catalog.entities.values()
                if value.name == name or value.item == name
            ),
            None,
        )
        if entity is not None:
            result["places_entity"] = entity.name
            result["entity_type"] = entity.type
            result["tiles"] = [entity.width, entity.height]
        machine = self.catalog.machines.get(name)
        if machine is not None:
            result["crafting_speed"] = machine.crafting_speed
            result["crafting_categories"] = list(machine.categories)
            result["energy_usage_kw"] = machine.energy_usage_kw
            result["example_products"] = sorted(
                {
                    product.name
                    for recipe in self.catalog.recipes.values()
                    if recipe.category in machine.categories
                    for product in recipe.products
                }
            )[:24]
        result["made_by"] = [recipe.name for recipe in self.recipes_making(name)][:8]
        result["used_in"] = [recipe.name for recipe in self.recipes_using(name)][:24]
        technology = self.technologies.get(name)
        if technology is not None:
            result["technology"] = {
                "researched": technology.researched,
                "prerequisites": list(technology.prerequisites),
                "unlocks_recipes": list(self.technology_unlocks(name)),
                "missing_research": list(self.missing_research(name)),
            }
        return result


def _score(wanted: frozenset[str], have: frozenset[str]) -> float:
    if not wanted or not have:
        return 0.0
    if wanted == have:
        return 100.0
    if wanted < have:
        return 60.0 + 30.0 * len(wanted) / len(have)
    if have < wanted:
        # The phrase has extra words ("yellow transport belt"); a weak match.
        return 40.0 * len(have) / len(wanted)
    return 0.0
