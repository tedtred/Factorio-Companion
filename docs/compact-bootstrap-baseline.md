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
