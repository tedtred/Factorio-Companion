"""Model-visible catalog tools.

These are read-only and take names, never coordinates. They are how a model
learns a mod pack it has never seen: it searches by what the player said, then
reads recipes, uses and unlocks from the running game.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from factorio_companion.foreman_tools import (
    ForemanToolRegistry,
    ForemanToolSpec,
    ToolContext,
    ToolPermission,
)

from .catalog_index import CatalogIndex

IndexProvider = Callable[[str], CatalogIndex]


def _schema(name: str, description: str, argument: str, hint: str) -> dict[str, Any]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {argument: {"type": "string", "description": hint}},
            "required": [argument],
        },
        "strict": True,
    }


CATALOG_TOOLS: tuple[dict[str, Any], ...] = (
    _schema(
        "search_catalog",
        "Find items, fluids, buildings and technologies by the words a player "
        "used. Always call this before naming a prototype; mods rename things.",
        "query",
        "Words from the player's request, such as 'tungsten plate'.",
    ),
    _schema(
        "what_makes",
        "List every recipe that produces a prototype, with ingredients, machines "
        "and the technology that unlocks it. Never answer recipes from memory.",
        "name",
        "Exact prototype name from search_catalog.",
    ),
    _schema(
        "what_uses",
        "List the recipes that consume a prototype as an ingredient.",
        "name",
        "Exact prototype name from search_catalog.",
    ),
    _schema(
        "what_unlocks",
        "Name the technologies that unlock a prototype's recipes and the "
        "unresearched prerequisites still in the way.",
        "name",
        "Exact prototype name from search_catalog.",
    ),
    _schema(
        "describe_prototype",
        "Describe one item, building or technology from live game data: size, "
        "stack size, crafting categories, what it makes and where it is used.",
        "name",
        "Exact prototype or technology name from search_catalog.",
    ),
)


def catalog_tool_handlers(
    provider: IndexProvider,
) -> dict[str, Callable[[dict[str, Any], ToolContext], dict[str, Any]]]:
    def index_for(arguments: dict[str, Any], context: ToolContext) -> CatalogIndex:
        return provider(str(arguments.get("force") or context.force or "player"))

    def search(arguments: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        index = index_for(arguments, context)
        query = str(arguments.get("query", ""))
        matches = index.search(query)
        result: dict[str, Any] = {
            "ok": True,
            "query": query,
            "matches": [match.to_dict() for match in matches],
            "technologies": list(index.search_technologies(query)),
        }
        if not matches or matches[0].score < 60:
            # Internal names are often shorter than the name on screen.
            result["similar_names"] = [
                match.to_dict() for match in index.suggest(query)
            ]
            result["note"] = (
                "No close match. Mods use short internal names, so check "
                "similar_names with describe_prototype, or search again with "
                "one distinctive word, before telling the player it does not exist."
            )
        return result

    def makes(arguments: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        index = index_for(arguments, context)
        name = str(arguments.get("name", ""))
        recipes = index.recipes_making(name)
        return {
            "ok": True,
            "name": name,
            "recipes": [index.recipe_payload(recipe) for recipe in recipes[:8]],
            "note": ""
            if recipes
            else "no recipe produces this; it may be a raw resource",
        }

    def uses(arguments: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        index = index_for(arguments, context)
        name = str(arguments.get("name", ""))
        return {
            "ok": True,
            "name": name,
            "recipes": [
                index.recipe_payload(recipe)
                for recipe in index.recipes_using(name)[:16]
            ],
        }

    def unlocks(arguments: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        index = index_for(arguments, context)
        name = str(arguments.get("name", ""))
        entries = []
        for recipe in index.recipes_making(name):
            for technology in index.unlocking_technologies(recipe.name):
                entries.append(
                    {
                        "recipe": recipe.name,
                        "technology": technology,
                        "missing_research": list(index.missing_research(technology)),
                    }
                )
        return {
            "ok": True,
            "name": name,
            "already_unlocked": any(r.enabled for r in index.recipes_making(name)),
            "unlocked_by": entries,
        }

    def describe(arguments: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        return index_for(arguments, context).describe(str(arguments.get("name", "")))

    return {
        "search_catalog": search,
        "what_makes": makes,
        "what_uses": uses,
        "what_unlocks": unlocks,
        "describe_prototype": describe,
    }


def register_catalog_tools(
    registry: ForemanToolRegistry, provider: IndexProvider
) -> None:
    handlers = catalog_tool_handlers(provider)
    for schema in CATALOG_TOOLS:
        registry.register(
            ForemanToolSpec.from_openai_schema(
                schema,
                permission=ToolPermission.READ,
                group="conversation",
                max_result_bytes=24 * 1024,
            ),
            handlers[str(schema["name"])],
        )
