# Server Setup

This project targets a dedicated/headless Factorio Space Age server. The Docker compose file pins `factoriotools/factorio:2.0.77` and mounts this repo's `mods/` directory into the server.

## Required Local Files

Create these local files before starting the stack:

```powershell
Copy-Item .env.example .env
Copy-Item server/config/rconpw.example server/config/rconpw
```

Set the same password in both `.env` and `server/config/rconpw`.

## First Save

The Factorio server needs a save before it can host. With the container image available, create one with:

```powershell
docker compose run --rm factorio /opt/factorio/bin/x64/factorio --create /factorio/saves/fc-space-age.zip --map-gen-settings /factorio/config/map-gen-settings.json --map-settings /factorio/config/map-settings.json
```

Then start the stack:

```powershell
docker compose up --build
```

Join the server on UDP port `34197`. RCON is exposed on TCP port `27015`.

## Bridge Security

The bridge command refuses normal player calls and only answers RCON calls, where `command.player_index` is absent. For an additional shared secret, set `FC_BRIDGE_SECRET` in `.env` and the `fc-bridge-secret` runtime-global mod setting to the same value.

## Useful In-Game Commands

```text
/fc supply add
/fc input add iron-plate 120
/fc input add copper-plate 60
/fc input list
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

## 60 SPM Acceptance Scenario

Docker must be available locally. The runner pins Factorio `2.0.77`, creates the
flat-Nauvis fixture, stages the deterministic plan without OpenAI, and approves it
through a test-only helper mod:

```powershell
python scripts/run_headless_60spm.py --science red --timeout 600
python scripts/run_headless_60spm.py --science logistic --timeout 600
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

The extended nightly/manual suite exercises the adverse paths:

```powershell
python scripts/run_headless_extended.py --timeout 240
python scripts/run_headless_rocket_construction.py --timeout 600
python scripts/run_headless_rocket_launch.py --timeout 180
python scripts/run_headless_rocket_endgame.py --timeout 600
```

It verifies overlap queuing without shared reservations or workers, rollback from a
full worker inventory, obstruction detection before withdrawal, cancellation during
construction, released assignments, preservation of entities already built,
multi-depot silo supply, two-worker construction, save reload while the silo is
charging, exact construction-material accounting, and launch idempotency.
The endgame runner additionally requires both subplans to share one mission
grant and drives the authoritative mission state to `complete`.

The helper mod is not present in `mods/mod-list.json` or the production package.
The production remote approval hook returns an error unless the helper is active.
