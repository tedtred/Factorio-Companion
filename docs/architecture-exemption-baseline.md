# Architecture Exemption Baseline

Captured from commit `21a712ef750f310425b23a95d31a51617c35a5e0` before
the exemption-removal milestone.

## Certified Behavior

- Offline suite: `424 passed`, `3 skipped`, and `30` unittest subtests in
  `150.38` seconds (`150.94` seconds wall time).
- Protocol version: `2`.
- Factorio state schema: `1`.
- SQLite schema: `1`, containing 20 tables and 9 explicit indexes.
- SQLite schema fingerprint:
  `a5a7e7fb6ea173c982630e1e9249935b968f4e081f8ff23410c34c07c6a464dd`.
- PlanRevision schema: `6`; existing canonical hash and serial/four-process
  tests are the behavioral oracle for extraction.

## Declared Debt

The source contains six modules above 2,000 logical lines and 25 files named
in the function-exemption ledger. Actual oversized functions are recorded with
their source lines in `architecture-exemption-baseline.json`.

The broadest compatibility surfaces are `copilot_models` with 68 importers and
`state_store` with 12 importers. Compact production, bootstrap, rail, generic
production, geometry emitters, and mission blueprint are also recorded so
their public imports can be preserved while production dependencies move to
bounded-context APIs.

## Reproduction

Run:

```powershell
python scripts/report_architecture.py --output architecture-report.json
python -m pytest -q
```

The generated report captures every declared exemption, actual oversized
module/function, compatibility import edge, public symbol, and SQLite schema
object. The checked-in JSON is the immutable pre-extraction result.
