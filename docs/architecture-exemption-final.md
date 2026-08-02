# Architecture Exemption Removal Final

This report closes the structural portion of the exemption-removal milestone.
It compares the pre-extraction checkpoint `21a712e` with the exemption-free
code checkpoint `d15811c`.

## Result

- `architecture-exemptions.json` is deleted; limits are unconditional.
- Every production Python module is at most 2,000 lines and every function is
  at most 250 lines.
- `domain.mission.Mission` and `domain.planning.PlanRevision` are the canonical
  internal aggregates.
- All plan mutations use the sixteen typed action variants.
- Production code imports no compatibility facade or private cross-module
  helper.
- The internal import graph is acyclic.
- Eight SQLite context repositories share one connection and transaction
  manager; `state_store.py` is a pure public re-export.
- Protocol 2, Factorio state schema 1, SQLite schema 1, PlanRevision schema 6,
  canonical hashes, action order, and package output remain unchanged.

## Structural Comparison

| Measurement | Before | After |
| --- | ---: | ---: |
| Production Python modules | 111 | 216 |
| Production source lines | 63,030 | 68,663 |
| Modules over 2,000 lines | 6 | 0 |
| Functions over 250 lines | 33 | 0 |
| Largest module | 5,280 lines | 1,718 lines |
| Largest function | 2,247 lines | 244 lines |
| Internal import edges | 467 | 1,161 |
| Cyclic components | 0 | 0 |

The larger module and edge counts are the expected result of replacing six god
modules and long embedded phases with explicit bounded-context packages. The
relevant constraint is direction and acyclicity, not minimizing edge count.
The final graph contains no cycles and architecture tests enforce domain,
application, adapter, facade, persistence, and capability boundaries.

The complete machine-readable snapshot is
`architecture-exemption-final.json`. Its SQLite schema fingerprint is still:

```text
a5a7e7fb6ea173c982630e1e9249935b968f4e081f8ff23410c34c07c6a464dd
```

## Performance

The benchmark harness uses the same named compile tests, Python runtime, host,
and fresh-process measurement method for the old and new commits. Each result
is the median after one warm-up and five measured runs.

| Scenario | Before | After | Change | Gate |
| --- | ---: | ---: | ---: | --- |
| Red science | 4.773 s | 4.915 s | +2.99% | Pass |
| Logistic science | 14.610 s | 14.264 s | -2.37% | Pass |
| Mixed production | 2.044 s | 2.102 s | +2.83% | Pass |
| Mining | 0.772 s | 0.756 s | -2.00% | Pass |
| Smelting | 4.717 s | 4.389 s | -6.95% | Pass |
| Rail | 10.165 s | 10.126 s | -0.38% | Pass |
| Bootstrap power | Not recorded | 0.834 s | New direct fixture | Recorded |

The first post-convergence run exposed immutable payload lookup overhead.
`FrozenJsonObject` now retains canonical tuple storage while using an immutable
constant-time lookup index, and `PlanAction` caches package-ordering values once.
Wire dictionaries, hashes, geometry, search budgets, and action ordering did not
change. Raw samples are in `architecture-exemption-benchmarks.json`; historical
samples are in `architecture-exemption-benchmarks-baseline.json`.

## Offline Certification

- Complete suite: `432 passed`, `3 skipped`, `30` subtests in `159.63` seconds.
- Architecture contracts: `25 passed`.
- Ruff: complete repository clean.
- Strict mypy: 49 architecture-layer files clean.
- Package validation: passed.
- Production archive: `118,650` bytes.
- Archive SHA-256:
  `0038e26bfca6a1a2e884dc1d7ea7acd2e328387a1e7f63c72bec7bb02daa4fcb`.

## Live Certification

The exactly-once live sequence produced these results on pinned Base 2.0.77:

| Workflow | Result | Evidence |
| --- | --- | --- |
| Red 60 SPM | Pass: 59.59 science/min, exact accounting, two workers, restart/reload, zero duplicates | `artifacts/headless-red-60spm/result.json` |
| Logistic 60 SPM | Pass: 60.00 science/min and all intermediate thresholds | `artifacts/headless-logistic-60spm/result.json` |
| Mixed electric engines | Pass: 5.65/min and all intermediate thresholds | `artifacts/headless-generic-production/result.json` |
| Fresh seed 424242 | Blocked while writing evidence at the power-plan boundary | `artifacts/headless-fresh-campaign/20260802T185126Z-c4836d4b/failure.json` |

Fresh bootstrap physically completed survey and starter gathering, then compiled
a valid 57-action power plan with revision hash
`c204f51e1d7a57db8e8f77919df889f12d973ed03b65a8033b43f36f5c3b9e64`.
The runner attempted to serialize immutable `required_items` directly into
`selected-blueprint.json`. Factorio reported no gameplay error. Four saves,
SQLite state, progress, plans, and logs were retained. Commit `d15811c` converts
that boundary value to a wire dictionary and adds an offline regression test.

Per the acceptance rule, fresh world was not rerun and the remaining advanced
oil, sulfuric electronics, water assembly, rocket endgame, locked/unlocked rail,
fish, catalog staging, and adverse execution workflows were not started in this
certification attempt. They remain live release gates, not implied passes.
