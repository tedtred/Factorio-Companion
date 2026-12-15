# The general toolbox

The toolbox is how the companion handles requests that no hand-written planner
was built for. It has one rule: **the model, or the offline interpreter, says
what and near what. Deterministic code picks every tile.** Nothing in the
toolbox accepts a coordinate, a direction or a command from a model.

## Every request ends honestly

A request now ends in one of five ways. None of them is an exception or
silence.

| Ending | When |
| --- | --- |
| Typed work | A planner can do it. The player still approves the plan first. |
| Answer | The request was a question. Facts come from the live catalog. |
| One question | The request is ambiguous ("set up some science"). |
| Refusal | The companion cannot do it, and says exactly what is missing: an ability, a research or a material. |
| Planner refusal | Typed work was drafted but a planner rejected it. The planner's reason is passed on in plain words. |

`SupervisionResult.outcome` carries the ending (`reply`, `question`,
`refusal`, `proposal`) and `missing_capability` names what a refusal lacks.
The task benchmark scores these directly.

## Catalog tools

`factorio_companion/toolbox/catalog_index.py` indexes the live prototype
catalog and technology tree of the running game, so it covers whatever mods
are loaded. Names are resolved from prototype ids plus a small nickname list
("red science", "red belt", "gear"), never from a fixed item table.

Mods often give a prototype a shorter id than the name on screen: AAI's Zone
Scanner is `zone-scan`. When the words of a phrase match no id, their stems
are compared ("scanner" meets "scan"). A stem match always scores below the
same match on whole words, so an exact name wins. When `search_catalog` still
finds nothing close, it returns `similar_names`, ids that share any word with
the query, for the model to check before it says something does not exist.

The model gets five read-only tools from `toolbox/tools.py`:
`search_catalog`, `what_makes`, `what_uses`, `what_unlocks` and
`describe_prototype`. The system prompt tells it to use them instead of
answering recipes from memory.

## The offline interpreter

`toolbox/interpreter.py` (`CatalogReasoner`) is the reasoner when no model is
configured, and the fallback when a model call fails. It handles only
phrasings it can parse exactly:

- "Build 60 red science per minute" becomes a production mission, after
  checking the item exists, has a recipe, and the recipe is unlocked.
- "Put up a radar" or "place 40 solar panels" becomes composed operations.
- Recipe, usage, research and power questions are answered from the catalog.
- "Wall and turret the west side" becomes a `fortify` operation, when the
  depot holds walls or turrets.
- "Belt iron plates from my iron input chest into a new buffer chest beside
  the depot" becomes a `transfer` operation, when a chest is registered as an
  input for that item and the depot holds a chest to build.
- Remove, upgrade, repair, turret ammunition and vehicle refuel orders are
  passed to the site-work planner.
- A message with several requests is split, see "Several jobs in one message".
- Rocket, rail and campaign requests are passed to the mission reasoner.
- "Research oil processing" becomes a research mission when the words name
  one technology. See "Research past a world trigger" below.
- "Keep 200 red belts stocked" and mall requests become stock orders.
- Everything else gets one clarifying question or a named refusal.

A recipe that takes a fluid is planned like any other. The mission is checked
before it is staged, so a missing registered fluid supply or a machine no
layout covers yet comes back as a named refusal.

When the recipe takes petroleum gas and no gas supply is registered, the
fluid chemistry planner (capabilities/fluid_chemistry.py) takes the order
and builds the whole chain from a crude oil patch in reach: pumpjacks, basic
oil refineries and the chemical plants. Solid ingredients such as coal still
come from a registered input. With no crude in reach the refusal says how many
wells it needs.

## Several jobs in one message

A decision carries one job. "Upgrade the belts and clear out the furnaces" is
two, and the second used to be dropped while the first was reported as done.

A reasoner now answers such a message with `several_requests`: the message cut
into stand-alone requests (at most four; any beyond that are named in the
reply). `ReasonerSupervisorAdapter` sends each one back through the reasoner
and stages it exactly like a message sent alone, under an id of its own, so
every part gets its own plan and its own approval. The reply is every part's
reply in order. The ending is a proposal when any part staged work, a question
when a part needs one, and a refusal only when every part was refused.

Two things are folded together, because two missions planned at the same
moment would pick the same ground:

- Production lines from several parts become one mission with one stage per
  line, built one after another (`extra_targets` on the decision).
- Plain stock orders from several parts become one stock mission.

The model gets the `several_requests` decision tool and writes the parts
itself; what it can settle alone (an answer, a refusal of one part) goes in
the tool's `reply`. The offline interpreter cuts at sentence ends, commas,
"then", "also" and "and", tries the finest cut first, and only takes a cut
when every piece is a request it recognizes by itself. "Wall and turret the
west side" stays whole because "wall" alone is no request. A piece that starts
with a count borrows the first piece's verb ("place 2 radars and 4 lamps").

A read tool that raises no longer ends the model's turn. The model gets the
error as the tool's result and carries on; before, the offline interpreter
silently took over and answered with its "tell me a product and a rate" line.

## Research past a world trigger

Some technologies cost no science. Oil processing unlocks when a pumpjack
pumps crude oil, and nothing behind it can be queued until it has.
	echnology_progression_stages in capabilities/research.py splits a
research path at each such technology: the science before it is one research
stage, the trigger is a construction stage that builds a powered pumpjack on
a surveyed well, and the science after it is queued once the trigger fires.
A trigger no planner can satisfy, such as crafting 50 iron plates for steam
power, is refused up front by name.

## Composed operations

A composed plan is a chain of at most 12 typed steps
(`toolbox/operations.py`). The step kinds are `place`,
`add_machines`, `connect_power`, `fortify` and `transfer`. Three of them:

```json
{"op": "place", "id": "solar", "entity": "solar-panel", "count": 40,
 "near": "depot", "arrangement": "grid"}
```

```json
{"op": "fortify", "id": "west-line", "side": "west",
 "wall": "stone-wall", "turret": "gun-turret"}
```

```json
{"op": "transfer", "id": "buffer", "item": "iron-plate",
 "entity": "steel-chest", "near": "depot"}
```

`transfer` builds a new chest and belts an item into it from the chest
registered as that item's input. An inserter takes the item out of the input
chest, a belt of at most 400 tiles carries it, and a second inserter unloads
it into the new chest. Both inserters are wired to live power. The belt and
inserter are the kinds the depot holds most of.

`fortify` draws a wall line just outside the named edge of the base, with
turrets behind it every ten tiles, each loaded with ten rounds from the depot.
The line is sized to the stock on hand and leaves gaps over blocked tiles.

`near` is `depot`, `player`, `power`, the id of an earlier step, or
`output:<item>` for the chest registered as holding that item. Any
geometry key is rejected. The model drafts a chain with the
`compose_operations` decision tool; the interpreter drafts single-step chains.

`capabilities/composed_operations.py` compiles a chain into an ordinary
approval-gated plan:

1. `toolbox/placer.py` finds the nearest free block inside the approved zone,
   clear of buildings, water and ore, with walking room around it.
2. Entities that draw electricity get one-tile pole lanes. The pole is chosen
   by prototype type from what the depot holds (widest supply area wins), so
   modded poles work.
3. Poles are chained back to the existing network with the bounded wire
   router.
4. The depot is checked for every item. A shortage is reported by item and
   count.

Only prototype types that work once placed and powered are allowed on their
own (radar, lamp, solar panel, accumulator, roboport, beacon, chest, wall,
gate, turret, pole). A lone assembler or furnace is refused, because it needs
belts or pipes that only a production planner lays.

## Stock orders and malls

"Keep 200 red belts in the depot" and "set up a mall" are standing stock
orders. A reasoner only names the items and the level, with the `keep_stocked`
decision tool or the interpreter's own parser. `toolbox/stock_orders.py`
decides the rest from live data:

- The depot is counted. An item already at its level ends the request with an
  answer and nothing is built. A mall builds every line regardless.
- Each item to build becomes one mission stage: a production line whose output
  chest is registered as depot supply. The rate comes from the level (a tenth
  of it per minute, between 10 and 30), and the stage is verified only once
  the stock reaches the level. A level under 20 gets a smaller line, half the
  level per minute and never under 1, so "keep 2 haulers" is a line for one
  hauler a minute and not a factory for ten.
- A robot mall builds its lines first. Each line ends in a passive provider
  chest when the depot holds one for every line, and in an ordinary chest
  otherwise. The last stage places a roboport beside the output chests, so
  the mission cannot complete without one. Chests within 20 tiles of each
  other share a roboport. The depot's logistic and construction robots are
  shared between the roboports, up to 50 and 10 each. With no robots in the
  depot the roboport is built empty and the plan says so.

`StockOrderReasoner` wraps whichever reasoner the service runs, so a model's
stock order is resolved the same way as the interpreter's.

## Steady-state verification

A new line with a shared intermediate is not at steady state at first. While
a surplus intermediate fills its belts it draws shared ingredients away from
the final product. When the verification deadline arrives with the final
product short and an intermediate still made faster than the final product
uses it, the mod keeps measuring for up to three deadlines before it blocks.

## Runtime fixes found by the benchmark

Two defects kept the real service from finishing any build. Both are fixed:

- `RconExecutionAdapter.step_package` raised "bridge response is missing
  package" while an execution was still inspecting, reserving or verifying.
- `CompanionRuntime` stepped only the first unfinished work package, so a
  package waiting on an action in the other package never moved.

## Not built yet

- Step kinds beyond `place`, `add_machines`, `connect_power`, `fortify` and
  `transfer`: belt between two arbitrary buildings, wall a whole perimeter.
- Requester and buffer chests, and robot networks wider than one roboport per
  group of output chests.
- Recipes that make a fluid, or that leave a second product behind.
- Automatic ammunition resupply, per-machine diagnosis.
- Model-backed scores. No model key was available, so the recorded benchmark
  score is for the offline interpreter only.

### Rail outposts on real maps

A rail outpost is one mission for both ores; a message split into one request
per ore is folded back into one. When an ore patch has room for fewer drills
than the default 900 per minute needs, the service is quoted at what fits (at
least 4 drills) and the plan summary says so, instead of refusing the outpost.

### A second line beside the first

When most layout attempts fail because the site is already built on (the first
line of the same mission), the compact compiler walks the remaining anchors
with its best three candidates each before giving up.
