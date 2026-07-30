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

## Fresh-World Holding Point

Recorded after commit `492d3db` and before another clean-world attempt.

### Proven

- The complete Python suite passes at `313 passed, 3 skipped`.
- Draftsman template validation and production-mod packaging pass.
- A saved-checkpoint seed-424242 run completed powered plates with both
  physical workers, service restart, save reload, a registered depot, two
  steam engines, 75.85% power reserve, and these measured rates:
  - Iron plate: 74.965/min.
  - Copper plate: 37.483/min.
  - Coal: 29.862/min.
  - Stone: 30.415/min.
- Evidence:
  `artifacts/headless-fresh-campaign-optimized/20260730T094845Z-91ef8e8a/result.json`.

### Clean-World Reproduction

Two no-resume runs generated unique, enemy-free seed-424242 worlds from tick
zero and audited the exact Freeplay starting inventory.

The first reached power-stock gathering and exposed a stale mining-approach
cache after 70 coal. The scheduler now keys approaches by both action and live
resource position and releases the prior mining state when the resource target
changes.

The second run proved that change by completing all 212 coal, including a
physical resource-tile transition. It then reproduced the movement failure
after 27 iron ore. The captured worker state shows:

- Worker position: `(35.316, 25.777)` in the run log.
- A valid physical path was returned, but the character stopped advancing.
- All 12 stable approach candidates were attempted.
- The final failed path retained a next waypoint and exhausted one repath.

Evidence:

- Run artifacts:
  `artifacts/headless-fresh-campaign-clean-proof-v2/20260730T105017Z-75eb0dfc`.
- Full diagnostic:
  `artifacts/fresh-resume-diagnostic.err.log`.

### Remaining Gate

The next change must resolve movement/mining-state arbitration when a
multi-target hand-mining action changes resource entities. Then rerun seed
424242 from another unique world without `--resume`.

After that clean powered-plates proof passes, rerun red, logistic, and mixed
solid/fluid headless acceptance. Fresh mining and smelting also still need to
move from their deterministic domain planners into the compact BlueprintIR
compiler; power and compact production already use the blueprint-first path.
