# Factorio Companion 2.0 Baseline

Captured from commit `92e91c45900367cb6c46042e1d2e254e500175a4`, tagged
`v1.0.0-working-alpha`, before the 2.0 architecture program began.

## Source Baseline

| Area | Lines |
| --- | ---: |
| Python product | 56,677 |
| Production Lua | 19,920 |
| Python tests | 19,772 |
| Headless and maintenance scripts | 12,493 |
| `mission_engine.py` | 20,204 |
| Production `control.lua` | 19,901 |

The production Lua control chunk has 190 top-level local bindings. The 2.0
target is a composition root below 300 lines and 50 top-level locals.

## Offline Test Baseline

Command:

`python -m unittest discover -s tests --durations 25`

Result: 355 passed, 3 skipped in 136.313 seconds.

The slowest tests were:

| Test | Seconds |
| --- | ---: |
| Seeded site contracts produce byte-identical plans | 40.561 |
| Productive uranium mining compiles a shared fluid field | 20.497 |
| Logistic science graph and allocation compilation | 11.142 |
| Deterministic two-service rail outpost compilation | 7.914 |
| Compact 60 SPM red-science compilation | 7.195 |

The 2.0 CI target separates a sub-30-second domain and contract suite from
planner regressions rather than weakening deterministic coverage.

## Certified Runtime Evidence

The latest logistic-science artifact contains 857 planned actions, zero
duplicates, exact material accounting, service and save recovery, two worker
contributors, and 59.87 logistic science packs per minute.

The latest generic mixed-production artifact contains 856 planned actions, zero
duplicates, exact material accounting, service and save recovery, two worker
contributors, and 5.50 electric-engine units per minute.

The authoritative ignored artifacts are:

- `artifacts/headless-logistic-60spm/result.json`
- `artifacts/headless-generic-production/result.json`

Existing fresh-world, oil, rocket, rail, catalog, protocol, approval, recovery,
and idempotency scenarios remain release gates even where their most recent
artifacts are not checked into source control.

## Efficiency Baseline

The 1.x service polls all tasks and missions every two seconds and performs a
full five-category paginated prototype-catalog read whenever a caller requests
the catalog. Production Lua scans every persisted worker each tick and checks
fixture repair handlers every 30 ticks. Gate-specific counters will quantify
the 2.0 replacements before optimization claims are accepted.
