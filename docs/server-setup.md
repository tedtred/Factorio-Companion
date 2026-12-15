# Server Setup

To play on your own computer without Docker, use the installer described in
the [README](../README.md#install) instead. This page covers the dedicated
server.

This project targets a dedicated/headless Factorio 2.1 server. The Docker
compose file pins `factoriotools/factorio:2.1.25` and mounts this repo's `mods/`
directory into the server. Space Age is optional; the legacy campaign fixture
runs Base only.

## Required Local Files

Create these local files before starting the stack:

```powershell
Copy-Item .env.example .env
Copy-Item server/config/rconpw.example server/config/rconpw
```

Set the same password in both `.env` and `server/config/rconpw`.

## First Save

Use a new save and remove or relocate any existing
`companion-state/factorio-companion.db` before the first 2.0 start. Companion
detects 1.x state and remains inert; it does not migrate or reset that data.

The Factorio server needs a save before it can host. With the container image available, create one with:

```powershell
docker compose run --rm factorio /opt/factorio/bin/x64/factorio --create /factorio/saves/fc-space-age.zip --map-gen-settings /factorio/config/map-gen-settings.json --map-settings /factorio/config/map-settings.json
```

Then start the stack:

```powershell
docker compose up --build
```

Join the server on UDP port `34197`. RCON is published on `127.0.0.1:27015`
only, because an RCON client has full console control of the server. The
companion container reaches it over the compose network as `factorio:27015`.
Do not publish RCON on a public interface; tunnel to it (for example with SSH)
if you need remote access, and replace the `change-me` password before the
first start.

## Model Key

Set `FC_REASONER` and the matching key in `.env`, or have an administrator
type `/fc setup` in game. A key set from the game is checked with the
provider, applied without a restart, and saved in
`companion-state/companion.env` (`FC_CONFIG_FILE`), whose values win over
`.env`. The mod holds the key only until the service collects it, and it is
never written to a durable event or the service log.

## Bridge Security

The bridge command refuses normal player calls and only answers RCON calls, where `command.player_index` is absent. For an additional shared secret, set `FC_BRIDGE_SECRET` in `.env` and the `fc-bridge-secret` runtime-global mod setting to the same value.

## Useful In-Game Commands

```text
/fc supply add
/fc input add iron-plate 120
/fc input add copper-plate 60
/fc input list
/fc fluid add lubricant 600
/fc fluid list
/fc mission architecture hybrid-rail
/fc mission catalog
/fc
/fc expand red science to 60 spm
/fc status
/fc plans
/fc preview <plan-id>
/fc tasks
/fc approve <task-id|plan-id>
/fc cancel <task-id>
/fc worker status
/fc persona <description>
/fc alerts
/fc pause
/fc resume
```

Register at least one supply chest before approving worker tasks. Select a chest in game and run `/fc supply add`. Workers use registered supply chests first and can also withdraw from an available same-force logistic network.

For a 60 SPM red-science plan, select the iron plate chest and run
`/fc input add iron-plate 120`, then select the copper plate chest and run
`/fc input add copper-plate 60`. The chest identity, position, surface, force,
owner, direction, and declared rate become part of the immutable plan revision.
The same controls are available on the Plans panel.

For the 60 SPM logistic-science workflow, register three different iron-plate
chests at 120/minute each and one copper-plate chest at 90/minute. The compiler
allocates exactly 330 iron plate/minute and 90 copper plate/minute. A chest may
declare more, but this milestone caps usable extraction at 120/minute per chest.
The Plans panel shows required materials, per-endpoint allocations, block counts,
and all verification targets.

For a fluid source, select a storage tank or connected pipe and run
`/fc fluid add <fluid> <rate-per-minute>`. The endpoint identity, connection
position and direction, temperature bounds, force, surface, and declared rate
are bound into the plan revision. New generic plans only use recipes and machines
present in the force's current capability fingerprint.

Long-horizon objectives such as `launch a rocket` are drafted as missions rather
than single plans. Review the objective, expansion zone, allowed actions, risk,
and material/power/area budget in the Missions tab. Approval covers that bounded
envelope; each exact construction subplan is still immutable and is
automatically granted only when Factorio proves it fits the envelope. See
[missions.md](missions.md) for the current campaign workflow and capability
limits.

Package status appears in the Tasks and Workers views. Supply shortages are
resumable under the same approval. A moved or missing input, new obstruction,
changed footprint, changed manifest, or lost power anchor blocks execution and
requires a revised plan.

## Persistent Service State

The companion container mounts `./companion-state` at `/state`. SQLite state is stored at `/state/factorio-companion.db` by default. Back up this directory alongside Factorio saves to preserve conversations, plan artifacts, alert history, and processed-event records.

## Live Validation

With the server running and RCON configured:

```powershell
$env:FC_LIVE_TEST="1"
python -m unittest tests.test_live_bridge
```

The live suite checks protocol, snapshot, observation, paginated catalogs, durable event acknowledgement,
idempotent plan staging, and the pre-approval execution gate. Use a disposable save because it stages a
no-op integration plan.

## Fresh-World Acceptance

Use this as the first generated-world gate. It creates a normal Base 2.1.25 world from
seed `424242`, disables enemy-base autoplace, and leaves all other map settings
at their Factorio defaults:

```powershell
python scripts/run_headless_fresh_campaign.py --seed 424242 --speed 64
```

The inert fresh-test marker prevents the helper from running its legacy
`fixture.on_init`, `fixture.on_tick`, or any fixture mutation. The runner checks
that no fixture concrete, registered depots, endpoints, workers, tasks, or
pre-researched technologies exist. It records a provisional spawn survey,
saves, reloads, and verifies the profile, bootstrap, sectors, patch IDs, and
SQLite cache.
Core CI uses seed `424242`; nightly and manual jobs also run seeds `1`, `42`,
`2020077`, and `8675309` to catch hidden spawn-layout assumptions.

To inspect the generated map in a read-only client:

```powershell
python scripts/run_headless_fresh_campaign.py --watch --open-client --speed 4
```

Join `127.0.0.1:34197` if the client is not opened automatically. The process
stays alive until `Ctrl+C`. This gate currently certifies honest world
provenance and restartable observation; physical worker surveying and starter
power/mining/smelting remain the next campaign stage.

## 60 SPM Acceptance Scenario

Docker must be available locally. The runner pins Factorio `2.1.25`, creates the
flat-Nauvis fixture, stages the deterministic plan without OpenAI, and approves it
through a test-only helper mod:

```powershell
python scripts/run_headless_60spm.py --science red --timeout 600
python scripts/run_headless_60spm.py --science logistic --timeout 600
python scripts/run_headless_generic_production.py --timeout 1200
python scripts/run_headless_rail_outpost.py --technology unlocked --skip-restarts --timeout 900
```

The run restarts the Python scheduler during construction and reloads the save
during the second package. It then waits 3,600 warm-up ticks and measures for at
least 7,200 ticks. Red acceptance requires 54 automation science and 48 gears per
minute. Logistic acceptance requires 54 logistic science, 72 gears, 144 copper
cable, and 48 each of circuits, belts, and inserters per minute. Both workflows
require two distinct workers, no duplicate entities, exact construction-material
accounting, a matching approval hash, and idempotent completed-package replay.

Use `--skip-restarts` only for a quick local smoke run. Results and the Factorio
log are written to science-specific directories under `artifacts/`.

The generic-production scenario constructs electric-engine units from
registered iron, copper, steel, and lubricant sources. It validates two-worker
construction, managed output, measured intermediate and final throughput,
service/save recovery, and a complete capability classification for the pinned
Base and Space Age prototype catalog.

The rail-outpost scenario sends the exact north-deposit request through the
offline foreman, constructs separate two-wagon iron and copper shuttles with
two physical workers, and verifies two loaded deliveries per service at 80% of
the 900 items/minute deterministic quote. The mine is deliberately provisioned
with modest drill headroom, and trains depart after one second without a cargo
transfer. Use `--technology locked` to exercise legal prerequisite research.
Omit `--skip-restarts` to restart the Python scheduler during construction and
reload the Factorio save before delivery verification.

The extended nightly/manual suite exercises the adverse paths:

```powershell
python scripts/run_headless_extended.py --timeout 240
python scripts/run_headless_rocket_construction.py --timeout 600
python scripts/run_headless_rocket_launch.py --timeout 180
python scripts/run_headless_rocket_endgame.py --timeout 600
python scripts/run_headless_rail_outpost.py --technology locked --timeout 1200
```

It verifies overlap queuing without shared reservations or workers, rollback from a
full worker inventory, obstruction detection before withdrawal, cancellation during
construction, released assignments, preservation of entities already built,
multi-depot silo supply, two-worker construction, save reload while the silo is
charging, exact construction-material accounting, and launch idempotency.
The endgame runner additionally requires both subplans to share one mission
grant and drives the authoritative mission state to `complete`.
The locked rail run additionally proves capability-fingerprint refresh,
research-to-construction transition, worker recovery, schedule persistence, and
delivery continuity.

## Base 1.0 Campaign (parked)

The Base 1.0 catalog campaign is no longer a release goal; see
[base-1.0-campaign.md](base-1.0-campaign.md). The commands below still work
and the stage-only smoke stays in core CI as a regression.

The stage-only contract smoke loads Base 2.1.25, binds the checked-in Factorio
1.0 catalog to live prototypes, creates civilian and military mission grants,
and stages the selected architecture without OpenAI:

```powershell
python scripts/run_headless_legacy_campaign.py --stage-only --architecture hybrid-rail --speed 64
```

The physical campaign is intentionally a stronger, longer red gate while its
remaining domains are integrated:

```powershell
python scripts/run_headless_legacy_campaign.py --architecture hybrid-rail --speed 64
```

To watch at a human-readable speed:

```powershell
python scripts/run_headless_legacy_campaign.py --watch --architecture hybrid-rail --speed 4
```

`--watch` exposes only UDP `34197` on localhost. Joined viewers receive free
camera and worker/train follow controls, but cannot build, mine, craft, access
inventories, run commands, change speed, or administer the fixture. Fixed
startup speeds are `1`, `4`, `10`, and `64`. Set `FACTORIO_CLIENT` or pass
`--open-client` when an installed client should join `127.0.0.1:34197`.

Campaign artifacts, the SQLite trace, grants, result, saves, and Factorio log
are written under `artifacts/headless-legacy-campaign/`. The current
certification boundary is tracked in
[base-1.0-campaign.md](base-1.0-campaign.md).

The helper mod is not present in `mods/mod-list.json` or the production package.
The production remote approval hook returns an error unless the helper is active.
In fresh-world mode the helper may provide approval, inspection, and spectator
plumbing, but production code rejects every fixture mutation.
