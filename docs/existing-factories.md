# Working In Existing Factories

The companion can join a save that is already running and work on what is
built there. Everything below is derived from live entities and prototypes, so
it applies equally to modded content.

## Reading The Factory

`factory_model` summarizes the area around a point, and `factory_entities`
lists the entities for one job. Both are bounded and paginated.

## Finding Sources

`/fc sources` lists chests and tanks the companion could draw from. A chest
qualifies when at least 90% of its contents are one item; a tank needs at
least 1000 units of fluid. The rate is estimated from the inserters, crafters,
or drills feeding the chest. When nothing feeds it, the rate is the stock
spread over ten minutes, capped at 120 per minute, and the source is marked as
not sustained.

`/fc sources adopt` registers them. Mission planning also does this on its own
for materials with no hand-registered input, at most two sources per material,
unless `FC_AUTO_DISCOVER_SOURCES=false`. A hand-registered input always wins.

## Remove, Upgrade, Repair

Ask in chat, for example `upgrade the belts to fast belts`, `repair the
walls`, or `remove the furnaces within 10 tiles`. Default radii are 8 tiles for
removal, 32 for upgrades, and 64 for repairs, and one plan covers at most 400
entities, nearest first.

The planner binds every action to an entity the mod reported. The mod marks
them in the world (red for removal, yellow for upgrade, green for repair) and
holds the plan until `/fc approve <plan-id>`.

- Removal is high risk, needs its own approval, and cannot be part of a
  mission. Vehicles, characters, and the companion's own entities are never
  removed. Recovered items go back to the depot.
- Upgrades are fast replacements chosen from the prototype's upgrade chain.
  The depot must hold the upgrade items; the replaced items are returned.
- Repairs use the best repair tool in the prototype set and need enough of
  them in the depot.

- Refuelling (`refuel my haulers`, `put coal in the cars`) tops up every
  burner vehicle within 256 tiles to 20 fuel items: cars, tanks, spider
  vehicles, locomotives and modded vehicles of those types. A vehicle that
  already holds fuel gets more of the same item; an empty one gets the fuel
  of a category it burns that the depot holds most of. A short depot is
  shared evenly. A vehicle that drove off after approval is left alone.

A supply depot on the surface is required for all of these.

## Known Limits

- Items on belts are observed but belts are not tapped as sources.
- Work is done by companion workers. Construction robots and ghosts are not
  used.
- Modules are not moved into an upgraded machine beyond what fast replace
  keeps.
- The work area is reserved around the plan anchor, not around every entity.

## Acceptance

`python scripts/run_headless_existing_factory.py --factorio-binary <path>`
creates a save without the companion, builds a small factory, adds the mod,
and checks the model, discovery, and all three operations end to end.

### Looking further for a named removal

A removal with no radius looks 8 tiles around the player. When it names what to
remove ("the stone furnaces") and none stands that close, it looks once more at
32 tiles. The plan says the radius it used and still waits for approval.
"Remove everything" never widens.

### Fuel categories in 2.1

Factorio 2.1 lists every category an item burns in (`fuel_categories`) where
2.0 had one `fuel_category`. The vehicle scan reads both and a fuel fits a
vehicle when any of its categories is accepted.
