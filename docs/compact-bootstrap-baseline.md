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

The complete suite at this checkpoint reports `338 passed, 3 skipped,
1 failed`, with 9 passing subtests. The only failure is:

`ProceduralPlannerTests.test_logistic_science_compiler_builds_exact_graph_and_allocations`

Compact red science compiles into one 31x27 production core and passes live
throughput verification. The logistic graph still fits a 64x64 packing bound,
but all 64 generated candidates currently use the same zero-gap strategy.
Exact port routing then rejects them after packing.

### Known State Issue

The red-science result records the completed foreman mission while the older
bootstrap record has regressed from `complete` to `working`. Later stock and
production actions are updating bootstrap phase metadata after powered plates.
Bootstrap completion must become monotonic before the next live acceptance.

### Next Gate

Preserve this state as a checkpoint, make bootstrap completion monotonic, then
diversify and score compact candidates using typed port reachability. The next
acceptance target is deterministic offline compilation of the complete 60 SPM
logistic-science graph inside one 64x64 production district and under the
ten-second planner deadline.
