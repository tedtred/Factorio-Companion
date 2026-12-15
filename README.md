# Factorio Companion 2.0

Factorio Companion is an approval-gated AI foreman for Factorio 2.1, for a save
you host from your own computer or a dedicated
server. Factorio 2.1.25 is the pinned acceptance runtime; Factorio 2.0 is no
longer supported. Space Age is supported as an optional catalog. "Companion
2.0" below is the mod's own version, not the game's.

It combines:

- A Factorio Lua mod that owns save-state, approvals, private previews, alerts, reservations, and visible workers.
- A Python service that observes the factory, keeps per-player memory, talks to the model, plans deterministic layouts, and schedules work.
- A protocol v2 RCON bridge with durable events, acknowledgements, pagination, revision hashes, and idempotent mutations.

The model can interpret goals and explain tradeoffs, but it cannot emit Lua or mutate the world directly. Recipes, rates, coordinates, collision checks, materials, risk, approval, and execution are handled by deterministic code.

## What It Can Do

- Hold separate conversations and personalities for each player.
- Inspect production, fluids, power, logistics, workers, research, pollution, enemies, planets, and platforms.
- Compose typed production topologies with an internal MCP-style tool registry,
  then compile deterministic, revisioned plans from the live catalog.
- Compile plans through a neutral Blueprint IR with deterministic transforms,
  sparse collision queries, template caching, native blueprint strings, and an
  optional Draftsman diagnostics adapter.
- Plan modded items and recipes from live prototypes: byproduct and chance
  yields, fluid temperatures, fuel-burning machines, furnaces and renamed
  basic entities. See [mod-aware planning](docs/mod-aware-planning.md).
- Render proposed entities privately without creating construction-bot ghosts.
- Bind approval to the exact plan revision that the player reviewed.
- Reserve build areas and real supplied materials.
- Build connected solid-item layouts with two visible, pathfinding workers.
- Route registered fluids through dedicated pipes and underground pipes into
  live machine fluid ports.
- Retry worker actions without duplicate withdrawals or builds.
- Measure final and intermediate production against live throughput targets.
- Draft mission envelopes that bound surfaces, zones, actions, risk, materials,
  power, and area before autonomous work begins.
- Export live technologies and capability fingerprints, append legal
  mission-required research, and reconsider unstarted stages after unlocks.
- Use an event-driven model supervisor that may propose typed strategy sketches
  but cannot choose coordinates or mutate the game.
- Raise throttled alerts for power, threats, idle research, and machine starvation.
- Fall back to the original deterministic skills when no model key is set or the model API is unavailable.

## Install

You need Factorio 2.1 and Python 3.11 or newer. Docker is not needed to play
on your own computer.

1. **Run the installer.** Close Factorio, then double-click `install.bat`
   (Windows) or run `./install.sh` (Linux, macOS). It builds a private Python
   environment in `.venv`, copies the mod into Factorio's mods folder, turns
   on Factorio's local RCON socket with a random password, and writes the
   service's config file to match.
2. **Start the service.** Double-click `start.bat` (or run `./start.sh`) and
   leave the window open while you play. It waits until Factorio is ready, so
   the order you start things in does not matter.
3. **Host your save.** In Factorio choose Multiplayer, then Host saved game
   (or Host new game). Hosting is what opens the connection the companion
   uses; you can keep the game private and play alone. A save loaded through
   Single player cannot be reached.
4. **Set your model key in game.** Type `/fc setup`, pick Claude or OpenAI,
   paste your API key, and press Save. The service checks the key, stores it
   on your computer, and starts using it straight away. Without a key the
   companion still works with its built-in rules.

Then register a supply chest (`/fc supply add` with the chest selected), open
the panel with `/fc`, and ask for something, such as
`build 60 logistic science per minute`. Inspect the private preview and
approve the exact revision from the Plans tab.

If something does not connect, the Setup button in the panel says whether the
service is reachable, and this prints the same from the service's side:

```text
.venv\Scripts\python -m factorio_companion check
```

### What the installer changes

- `mods/factorio-companion_2.0.0.zip` in Factorio's user folder. Older zips of
  the mod are replaced; an unpacked folder is left alone and reported.
- `local-rcon-socket` and `local-rcon-password` in Factorio's
  `config/config.ini`. The socket is bound to `127.0.0.1`, because RCON gives
  full console control. A port or password you already set is kept, and the
  original file is copied to `config.ini.before-companion` first.
- The service config, `%APPDATA%\FactorioCompanion\companion.env` on Windows
  or `~/.config/factorio-companion/companion.env` elsewhere. Conversations
  and plans are stored next to it. Set `FC_CONFIG_FILE` to use another file.

Running the installer again is safe and is how you update the mod after
pulling a new version. Pass `--factorio-dir <folder>` if Factorio keeps its
user data somewhere unusual.

### The API key

The key typed into `/fc setup` is held by the mod only until the service
collects it a moment later, and is then saved in the service config file,
not in the save. Only administrators can set it, and the service must be
connected. In multiplayer every connected player's game receives what is
typed, so with players you do not trust, put the key in the config file
yourself instead:

```text
FC_REASONER=claude
ANTHROPIC_API_KEY=sk-ant-...
```

or `FC_REASONER=openai` with `OPENAI_API_KEY=sk-...`. Values in the config
file win over environment variables.

### Dedicated server with Docker

The compose file runs a pinned headless Factorio 2.1.25 server with the
companion beside it.

1. Copy `.env.example` to `.env` and `server/config/rconpw.example` to
   `server/config/rconpw`, and set the same password in both.
2. Create a save and start the stack as described in
   [docs/server-setup.md](docs/server-setup.md), then `docker compose up --build`.
3. Join the server and use `/fc setup` as above, or put the key in `.env`. A
   key set from the game is saved in `companion-state/companion.env`.

Companion 2.0 does not read Companion 1.x saves or databases. It leaves them
untouched and stays inert with a clear message if it finds either.

### First steps in game

Select each production input chest and register what it supplies:

```text
/fc supply add
/fc input add iron-plate 120
/fc input add copper-plate 90
/fc
```

Select a different chest before each command. Chests and tanks that already
hold one material are also discovered on their own; see
[Existing Factories](#existing-factories).

## Task Benchmark

Competence is measured by a task benchmark: player requests run through the
real service against a headless server and scored on how they end. It is the
release gate. See [docs/benchmark.md](docs/benchmark.md) and the recorded
[baseline](docs/benchmark-baseline-v0.md).

```powershell
python scripts/run_benchmark.py --jobs 4
```

## General Toolbox

Requests that no hand-written planner covers still end honestly: typed work,
an answer from the live catalog, one question, or a refusal that names what is
missing. Models and the offline interpreter say what to build and near what;
deterministic code picks every tile. See [docs/toolbox.md](docs/toolbox.md).

## Commands

```text
/fc                              Open or close the companion panel
/fc <message>                    Send a factory request
/fc setup                        Connection status and model API key
/fc status                       Show bridge, execution, and plan status
/fc plans                        List your plans
/fc preview <plan-id>            Render a private plan preview
/fc approve <task-id|plan-id>    Approve work you own
/fc deny <plan-id>               Reject a plan
/fc cancel <task-id>             Cancel work and release reservations
/fc tasks                        Read-only projection of active executions
/fc worker status                List your visible workers
/fc supply add|remove|list       Manage companion material depots
/fc input add <item> <rate>      Register the selected input chest
/fc input remove                 Remove the selected input endpoint
/fc input list                   List production input contracts
/fc fluid add <fluid> <rate>     Register the selected tank or pipe connection
/fc fluid remove                 Remove the selected fluid endpoint
/fc fluid list                   List fluid input contracts
/fc mission architecture <mode> Select auto, hybrid-rail, rail-city-block, or main-bus
/fc mission catalog             Show legacy catalog production progress
/fc persona <description>        Set your companion's conversational style
/fc alerts                       List active alerts
/fc sources                      List chests and tanks the companion could draw from
/fc sources adopt                Register those as inputs
/fc pause|resume                 Pause or resume new orders
```

## Existing Factories

The companion can be added to a save that is already running. It reads what is
built from live entities and prototypes, so vanilla and modded content are
handled the same way. See `docs/existing-factories.md`.

- Ask it to `upgrade the belts to fast belts`, `repair the walls`, or
  `remove the old furnaces within 10 tiles`. It marks the exact entities,
  stages a plan, and waits for `/fc approve <plan-id>`. Removal is always high
  risk and never rides inside a mission.
- Chests and tanks that already hold one material are discovered as sources
  for materials you have not registered by hand. Set
  `FC_AUTO_DISCOVER_SOURCES=false` to turn this off.
- Workers still need one supply depot (`/fc supply add`) to fetch upgrade
  items and repair tools from, and to return recovered materials to.

## State And Safety

Factorio save data is authoritative for missions, grants, plans, executions,
workers, reservations, and executed action keys. The service stores
conversation memory, observations, planner artifacts, alerts, event receipts,
and model traces in SQLite at `FC_STATE_PATH`.

OpenAI response storage is disabled by default. Only relevant conversation context and bounded factory observations are sent with a request.

Protocol v2 is the only bridge contract. Companion 2.0 uses fresh save-state
schema 1, fresh SQLite schema 1, and immutable `PlanRevision` schema 6. There is
no migration or reset command; the `v1.0.0-working-alpha` tag preserves the old
implementation.

The service is a modular monolith organized as contracts, domain, application,
ports, adapters, capabilities, planning, and geometry. Factorio mutations pass
through typed action codecs and authoritative execution state. Durable events
drive active work, with bounded 30-second reconciliation instead of repeated
full-history scans.

The generic production compiler supports currently enabled, fixed recipes with
item and fluid ingredients and one primary item output. It builds production
graphs from registered chests, tanks, or pipe connections; selects live
machines; emits dedicated belts and pipes; and compiles power, reservations,
work packages, and measured verification. Unsupported mechanics such as
byproducts, probabilistic products, spoilage, catalysts, recycling, quality, and
planet rules are classified explicitly instead of falling through to invented
actions. Mission planners also cover bounded observation, electric mining,
smelting, labs, oil processing, rocket propellant, silo construction, and
approval-bound launch. A dedicated rail-outpost capability composes surveyed
iron and copper mines, powered loading buffers, separate rail services, rolling
stock, schedules, managed unloading buffers, and measured deliveries.

The individual rocket-campaign domains are implemented and acceptance-tested as
deterministic slices. The complete raw-resource campaign has not yet passed as
one uninterrupted mission. Shared-network rail attachment, curved or elevated
routes, retrofits, and planet-specific layouts remain explicit strategy
boundaries rather than silently falling back to invented actions.

The Base 1.0 compatibility campaign is parked and is no longer a release
goal; its slices remain as regression tests. It adds a checked-in, hashed legacy catalog,
finite research bill, separately approved military ledger, deterministic
architecture quotes, typed 32x32 module templates, and rail service contracts.
It tracks 190 craftable legacy items (151 civilian and 39 military) against
their real Base 2.x equivalents. See
[docs/base-1.0-campaign.md](docs/base-1.0-campaign.md) for the exact implemented
boundary and the gates that were open when it was parked.

## Development

Run the complete offline suite:

```powershell
python -m pytest -q
python -m ruff check factorio_companion/contracts factorio_companion/domain factorio_companion/application factorio_companion/ports factorio_companion/adapters factorio_companion/capabilities factorio_companion/geometry
python -m mypy
```

Run the live checks against a disposable headless save:

```powershell
$env:FC_LIVE_TEST="1"
python -m unittest tests.test_live_bridge
```

Run the pinned, deterministic 60 SPM acceptance workflow:

```powershell
python scripts/run_headless_60spm.py --science red --timeout 600
python scripts/run_headless_60spm.py --science logistic --timeout 600
python scripts/run_headless_generic_production.py --timeout 1200
python scripts/run_headless_advanced_oil.py --timeout 900
python scripts/run_headless_sulfuric.py --timeout 1200
python scripts/run_headless_rocket_fuel.py --timeout 900
python scripts/run_headless_rail_outpost.py --technology unlocked --skip-restarts --timeout 900
python scripts/run_headless_legacy_campaign.py --stage-only --architecture hybrid-rail --speed 64
python scripts/run_headless_fresh_campaign.py --seed 424242 --speed 64
```

This packages a test-only helper separately, constructs the factory, restarts the
Python scheduler, reloads the Factorio save during the second package, and measures
production. Results and logs are written under
`artifacts/headless-red-60spm/` and `artifacts/headless-logistic-60spm/`.
The generic run builds electric-engine units from registered iron, copper,
steel, and lubricant sources and writes the official prototype coverage report
under `artifacts/headless-generic-production/`. Compact logistic science and
mixed electric-engine production are live-certified with two physical workers,
service restart, save reload, exact material accounting, and measured-rate
verification. The evidence and current boundary are recorded in
[docs/compact-bootstrap-baseline.md](docs/compact-bootstrap-baseline.md).
The rail run submits the north-deposit prompt, constructs separate physical
two-wagon ore shuttles, and requires two loaded deliveries per resource at 80%
of the quoted 900 items/minute rate. Mining capacity includes deterministic
headroom while the approved service quote remains one full transport belt.
Its artifacts are written under
`artifacts/headless-rail-outpost-unlocked/`.
The fresh campaign command creates a normal Base-only world with enemy-base
autoplace disabled. It does not clear terrain, replace tiles, grant research,
create resources, or install a powered depot. It verifies map provenance,
fixture-mutation rejection, provisional spawn surveying, and save/SQLite
recovery under `artifacts/headless-fresh-campaign/`.

Run the in-development full Base 1.0 campaign or observe it live:

```powershell
python scripts/run_headless_legacy_campaign.py --architecture hybrid-rail --speed 64
python scripts/run_headless_legacy_campaign.py --watch --architecture hybrid-rail --speed 4
python scripts/run_headless_fresh_campaign.py --watch --open-client --speed 4 --clear-wrecks
```

Watch mode publishes the private local game server on
`127.0.0.1:34197` and places joined players in a fixture-only, read-only
spectator group. The overlay reports mission, research, catalog, science, rail,
worker, budget, and verification state.

`--clear-wrecks` lets approved bootstrap plans physically remove only neutral
small Freeplay crash-site debris that overlaps their footprint. The equivalent
in-game command is `/fc bootstrap start --clear-wrecks [mission-id]`. Large
wreck containers, force-owned entities, and unrelated structures remain
protected.

Run the nightly/manual safety cases locally:

```powershell
python scripts/run_headless_extended.py --timeout 240
python scripts/run_headless_rocket_construction.py --timeout 600
python scripts/run_headless_rocket_launch.py --timeout 180
python scripts/run_headless_rocket_endgame.py --timeout 600
python scripts/run_headless_rail_outpost.py --technology locked --timeout 1200
```

These cover deterministic overlap queuing, a post-approval obstruction, full-worker
withdrawal rollback, cancellation during construction, retained built entities,
multi-depot supply, two-worker silo construction, save reload during charging,
an idempotent approval-bound rocket launch, both endgame stages under one
mission grant, legal rail research, and recovered rail construction and
delivery.

Package the mod:

```powershell
python scripts/package_mod.py
```

See [docs/architecture.md](docs/architecture.md),
[docs/architecture-exemption-final.md](docs/architecture-exemption-final.md),
[docs/base-1.0-campaign.md](docs/base-1.0-campaign.md),
[docs/blueprint-tooling.md](docs/blueprint-tooling.md),
[docs/bridge-protocol.md](docs/bridge-protocol.md),
[docs/compact-bootstrap-baseline.md](docs/compact-bootstrap-baseline.md),
[docs/contributing-architecture.md](docs/contributing-architecture.md),
[docs/missions.md](docs/missions.md),
[docs/release-2.0.md](docs/release-2.0.md), and
[docs/server-setup.md](docs/server-setup.md) for implementation and operating
details.
