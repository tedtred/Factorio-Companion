# Mod-aware planning

The generic production planner takes every fact from the prototype catalog
the running game exports. It does not know any item, recipe or machine by
name, so a modded chain is planned the same way as a vanilla one.

## What the planner reads

`fc/catalog.lua` exports, per force:

| Catalog | Used for |
| --- | --- |
| `recipes` | Ingredients and products, with chance, ranged and extra yields, fluid temperatures, every crafting category |
| `machines` | Speed, footprint, fluid ports, energy source, accepted fuel categories, fixed recipe |
| `items` | Stack size, fuel value and fuel category |
| `fluids` | Default and maximum temperature |
| `entities` | Belt speed, underground reach and pairing, inserter reach and speed, chest size, pole reach |
| `mods` | Name and version of every active mod |

## The recipe solver

`planning/recipe_solver.py` is an exact linear solver, the formulation
Factory Planner and Helmod use. One model covers:

- **Byproducts.** A second product is credited to whatever consumes it. What
  is left over is reported as surplus.
- **Chance and ranged yields.** Planned at the long-run average.
- **Loops and catalysts**, such as Kovarex enrichment.
- **Alternative recipes.** The preferred recipe is tried first. Alternatives
  are used only when the preferred one cannot work, so adding a mod with side
  recipes does not change plans for ordinary chains. `goal.constraints`
  may pin a choice: `{"recipes": {"<material>": "<recipe>"}}`.
- **Fluid temperatures.** A consumer with a temperature window is only fed
  by a recipe or a registered supply inside that window.

Arithmetic uses fractions, so the same catalog and request give the same
rates on every machine.

## Roles, not names

`planning/roles.py` answers questions such as "slowest belt that carries 900
items per minute" or "fastest electric inserter that reaches two tiles" from
prototype properties. The base-game prototypes the layouts were certified
with are a preference, never a requirement.

When a mod removes or renames a basic entity, `bind_roles` lets the resolved
prototype stand in during planning and rewrites the finished plan to name the
real entity and its real placement item.

## Machines

- An electric machine is preferred over a fuel-burning one.
- A fuel-burning machine gets its fuel as one more inserter-fed input. The
  plan needs a registered input chest carrying an accepted fuel.
- Furnaces are planned like assembling machines; the game picks their recipe
  from the input.
- Compact layouts are drawn for 3x3 machines. A recipe that only has a
  machine of another size is refused with that reason.

## What is refused, and why

Every refusal names the missing ability:

| Case | Message |
| --- | --- |
| Recipe with a second output | `... has byproducts (...); the rates are solved, but no layout can carry a second output away from the machine yet` |
| Machine that is not 3x3 | `... is made in ..., which is 2x2; compact layouts are only drawn for 3x3 machines so far` |
| No fuel registered for a burner machine | `... burns fuel ...; register an input chest of fuel (...)` |
| Fluid supply outside the window | `... needs N/min of X at T degrees or hotter; the registered X supply is ...` |

## Testing a mod set offline

Dump the catalog of the running game, mods included:

```text
python scripts/dump_catalog.py --unlock-all --output tests/fixtures/catalogs/my-pack.json
```

The command prints a coverage report: how many craftable items have solved
rates, how many reach a buildable production graph, and each refusal family
with an example. `planning/pack_report.py` produces the same report in tests.

`tests/fixtures/catalogs/aai-industry.json` is AAI Industry 0.7.5 on base
2.1.20. It was converted from FactorioLab's published data with
`scripts/import_factoriolab_catalog.py`, with entity geometry supplied by
`aai-industry.overlay.json`. A live dump should replace it once one is
captured, since a live dump is exactly what the planner sees in game.

## Not verified in a running game yet

The work in this document is covered by offline tests against catalogs. It
has not been run in Factorio. In particular the new catalog fields in
`fc/catalog.lua`, fuel delivery to burner machines, furnace blocks and plans
with renamed basic entities need a headless run.
