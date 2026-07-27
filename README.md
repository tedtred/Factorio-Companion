# Factorio Companion

Factorio Companion is an approval-gated AI teammate for Factorio 2.0 and Space Age dedicated servers.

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
- Fall back to the original deterministic skills when the OpenAI API is unavailable.

## Quick Start

1. Copy `.env.example` to `.env`.
2. Set `FACTORIO_RCON_PASSWORD` and use the same value in `server/config/rconpw`.
3. For the smart copilot, set:

```text
FC_REASONER=openai
OPENAI_API_KEY=sk-...
```

4. Start the pinned Factorio server and companion:

```powershell
docker compose up --build
```

5. Join the server and register the construction depot. Then select each production
   input chest and register its contract:

```text
/fc supply add
/fc input add iron-plate 120
/fc input add iron-plate 120
/fc input add iron-plate 120
/fc input add copper-plate 90
/fc
```

Select a different chest before each input command. `/fc` opens the in-game panel.
Enter a goal such as `build 60 logistic science per minute`, inspect its private
preview, then approve the exact revision from the Plans tab.

## Commands

```text
/fc                              Open or close the companion panel
/fc <message>                    Send a factory request
/fc status                       Show bridge, task, and plan status
/fc plans                        List your plans
/fc preview <plan-id>            Render a private plan preview
/fc approve <task-id|plan-id>    Approve work you own
/fc deny <plan-id>               Reject a plan
/fc cancel <task-id>             Cancel work and release reservations
/fc tasks                        List tasks
/fc worker status                List your visible workers
/fc supply add|remove|list       Manage companion material depots
/fc input add <item> <rate>      Register the selected input chest
/fc input remove                 Remove the selected input endpoint
/fc input list                   List production input contracts
/fc fluid add <fluid> <rate>     Register the selected tank or pipe connection
/fc fluid remove                 Remove the selected fluid endpoint
/fc fluid list                   List fluid input contracts
/fc persona <description>        Set your companion's conversational style
/fc alerts                       List active alerts
/fc pause|resume                 Pause or resume new orders
```

## State And Safety

Factorio save data is authoritative for plans, approval grants, tasks, workers, reservations, and executed action keys. The service stores conversations, player preferences, observations, plans, alerts, processed event IDs, and model traces in SQLite at `FC_STATE_PATH`.

OpenAI response storage is disabled by default. Only relevant conversation context and bounded factory observations are sent with a request.

Protocol v1 remains available for existing commands and legacy ghost plans. New
package-based copilot plans and mission state use protocol v2 and save schema 6.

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

## Development

Run the complete offline suite:

```powershell
python -m unittest discover -s tests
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
python scripts/run_headless_rail_outpost.py --technology unlocked --skip-restarts --timeout 900
```

This packages a test-only helper separately, constructs the factory, restarts the
Python scheduler, reloads the Factorio save during the second package, and measures
production. Results and logs are written under
`artifacts/headless-red-60spm/` and `artifacts/headless-logistic-60spm/`.
The generic run builds electric-engine units from registered iron, copper,
steel, and lubricant sources and writes the official prototype coverage report
under `artifacts/headless-generic-production/`.
The rail run submits the north-deposit prompt, constructs separate physical
two-wagon ore shuttles, and requires two loaded deliveries per resource at 80%
of the quoted 900 items/minute rate. Mining capacity includes deterministic
headroom while the approved service quote remains one full transport belt.
Its artifacts are written under
`artifacts/headless-rail-outpost-unlocked/`.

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
[docs/bridge-protocol.md](docs/bridge-protocol.md),
[docs/missions.md](docs/missions.md), and
[docs/server-setup.md](docs/server-setup.md) for implementation and operating
details.
