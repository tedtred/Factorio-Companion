# Compact Bootstrap Recovery Baseline

Recorded before the blueprint-first compact bootstrap milestone.

## Test Baseline

- Command: `python -m unittest discover -s tests -v`
- Result: 265 passed, 3 skipped
- Elapsed: 55.399 seconds
- Skips: live RCON tests requiring `FC_LIVE_TEST=1`

## Layout Baseline

The dimensions include registered-source lead-ins because the existing
coordinate-first compiler does not expose a separate production-core bound.

| Slice | Planner | Actions | Belts | Pipes | Width | Height | Area | Compile |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 60 SPM red | `nauvis-solid-v3` | 325 | 249 | 0 | 109 | 33 | 3,597 | 0.269 s |
| 60 SPM logistic | `nauvis-solid-v3` | 1,232 | 1,063 | 0 | 187 | 96 | 17,952 | 1.363 s |
| 6/min electric engine | `generic-production-v1` | 171 | 109 | 37 | 45 | 39 | 1,755 | 0.024 s |

The recovery milestone will report production-core and source-lead-in bounds
separately. The hard targets are one 32x32 core cell for red, one 64x64
district for logistic, one 64x64 district for the mixed solid/fluid slice, and
one 96x96 starter district for fresh-world power, smelting, and depot work.

## Blueprint-First Gate 3

Recorded after compact template packing, deterministic port routing, output
capacity fixes, fluid-port reservations, and serial/four-process equivalence.
Compile measurements below use one planner worker so the ten-second bound is
also proven without parallel search.

- Command: `python -m pytest -q`
- Result: 285 passed, 3 skipped, 8 subtests passed
- Elapsed: 93.61 seconds

| Slice | Planner | Actions | Belts | Pipes | Core | Total with lead-ins | Compile |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 60 SPM red | `blueprint-modular-v1` | 446 | 390 | 0 | 28x27 | 82x39 | 0.709 s |
| 60 SPM logistic | `blueprint-modular-v1` | 901 | 803 | 0 | 41x34 | 114x65 | 7.903 s |
| 6/min electric engine | `generic-production-v1` | 401 | 274 | 100 | 10x14 | 87x57.5 | 0.769 s |

The total bounds include long item/fluid connections to registered fixture
sources. The immutable layout contract records those routes separately from
the compact production core. Remaining optimization should target lead-in
route material, not enlarge the machine districts.

## Compact Red-Science Holding Point

Recorded on 2026-07-30 after the fresh-world bootstrap and compact 60 SPM
automation-science workflow passed end to end.

### Proven

- Seed `424242` began in a generated, enemy-free Base 2.0.77 Freeplay world
  with only the live Freeplay starting inventory.
- Physical workers surveyed, gathered, hand-crafted, built four-engine steam
  power, mined and smelted plates, registered a depot, researched logistics,
  and constructed the compact red-science factory.
- Both workers committed construction actions. The scheduler restarted during
  construction and Factorio saved and reloaded during the second package.
- The final factory sustained 56.5 automation science and 60 gears per minute.
- Plate production measured 131.63 iron and 74.79 copper per minute. The power
  network retained 59.8% reserve capacity.
- No fixture world mutation or duplicate construction was detected.

Evidence:

`artifacts/fresh-world-red-v2/20260730T145458Z-fe1d109a/result.json`

### Test State

The preserved red-science checkpoint commit is `810afb2`. At that point the
suite reported `338 passed, 3 skipped, 1 failed`, with logistic-science routing
as the only failure.

The restored offline gate now reports `343 passed, 3 skipped`, with 9 passing
subtests. Focused Ruff checks also pass. Compact red science remains inside one
32x32 cell, and the full logistic-science graph compiles deterministically
inside one 64x64 district in less than ten seconds per compilation.

### Closed State Issue

Bootstrap phases are now restricted to survey, starter, power, and plates.
Once complete, later foreman stock and production actions cannot downgrade the
bootstrap phase, status, or completion checkpoint. Fresh-world acceptance now
requires both the authoritative bootstrap state and foreman mission to report
completion.

### Restored Logistic Compiler

- Packing candidates are distributed across block orders, gaps, biases, and
  rotations instead of exhausting the budget on one zero-gap strategy.
- Normalized typed ports drive placement distance and local reachability.
- Two-tile service clearance is ranked before footprint area for connected
  machine graphs.
- Internal candidate failures are cached across alternate world anchors, while
  endpoint, site, and power failures remain eligible for relocation.
- Shared material buses validate each bounded inter-port route independently
  instead of misclassifying cumulative downstream references as one detour.
- Inserter assertions follow Factorio's physically verified pickup-side
  direction convention.

## Compact Mixed-Fluid Holding Point

Recorded on 2026-08-01 after both compact production gates passed against
Factorio 2.0.77.

### Live Logistic Certification

Command:

`python scripts/run_headless_60spm.py --science logistic --timeout 600`

The 857-action plan survived a Python service restart and Factorio save reload.
Both physical workers contributed 740 and 117 committed actions, material
accounting was exact, no duplicate entity was built, and the approved revision
hash remained authoritative. Measured rates over 7,200 ticks were:

| Item | Rate/min |
| --- | ---: |
| Logistic science pack | 59.87 |
| Iron gear wheel | 90.06 |
| Copper cable | 180.13 |
| Electronic circuit | 59.87 |
| Transport belt | 60.38 |
| Inserter | 59.87 |

Local evidence is retained under `artifacts/headless-logistic-60spm/`.

### Live Mixed-Fluid Certification

Command:

`python scripts/run_headless_generic_production.py --timeout 1200`

New mixed plans keep the AI-facing capability ID `generic-production-v1` and
use planner version `blueprint-mixed-v1`. The compiler builds item lanes,
machine fluidbox connections, internal manifolds, external pipes, power,
dependencies, packages, previews, and verification from one completed
`BlueprintIR`. No coordinate-first mixed fallback is used.

The certified electric-engine plan contained 856 actions and used registered
iron, copper, steel, and lubricant contracts. Its compact production core was
19x51 tiles, inside the 64x64 district limit. Both physical workers contributed
659 and 197 committed actions. The run survived the required service restart
and save reload, retained exact material accounting, built zero duplicates,
and completed with revision hash
`7a9fff12dc0876ac5fade5b25bdaa4b371043cc6025793d9ca80aefc000d4fb6`.

Measured rates over 7,200 ticks were:

| Item | Rate/min |
| --- | ---: |
| Electric engine unit | 5.50 |
| Engine unit | 8.99 |
| Electronic circuit | 46.47 |
| Iron gear wheel | 8.99 |
| Pipe | 89.94 |
| Copper cable | 140.90 |

The pinned official catalog reported 86 generically supported, 29 specialized,
360 currently unavailable, 10 intentionally unsupported, and zero unclassified
coverage records. Factorio logs were clean. Local evidence, including the
prototype catalog, immutable layout contract, plan, logs, and result, is under
`artifacts/headless-generic-production/`.

### Certification Fixes

- Multi-machine three-input blocks now collect every per-cell output chest into
  one routed source network. Bounded underground crossings clear local template
  hardware without hiding production from earlier machines.
- External fluid routes retain the common tile phase of their registered source
  and machine port. Incompatible endpoint phases are rejected before staging.
- Dedicated-lane validation now includes underground-belt mouths and reserves
  incompatible belt exits during local route generation. This prevents a
  neighboring ingredient lane from side-feeding a different material network.
- The generic headless runner now preserves the prototype catalog, plan, layout
  contract, task/package state, final save, and structured failure record when a
  live gate fails.

### Offline Gate

- Command: `python -m pytest -q`
- Result: 356 passed, 3 skipped, 9 subtests passed
- Elapsed: 139.77 seconds

Serial and four-process mixed compilation remain byte-identical. Compact red
and logistic regressions, legacy revision hashes, fluid isolation, temperature
rejection, endpoint fan-in, route hashing, restart recovery, and Lua structural
verification all pass.

### Next Milestone

Extend the generated-world foreman from its proven red-science checkpoint
through live logistic science. It should use surveyed resources, current
unlocked technology, physical research progression, bootstrap/depot supply,
the certified compact compiler, and the same restart/reload verification. Oil,
rail, catalog manufacturing, and rocket progression remain later campaign
integration stages.
