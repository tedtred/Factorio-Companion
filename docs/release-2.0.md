# Factorio Companion 2.0 Release Contract

Factorio Companion 2.0 is a fresh-save major release. It publishes mod and
Python version `2.0.0`, protocol version `2`, Factorio state schema `1`, SQLite
schema `1`, and `PlanRevision` schema `6`.

## Compatibility Boundary

- Start 2.0 with a newly generated save and a new SQLite database.
- A 1.x save or database is detected and left untouched. Companion remains
  inert and reports the fresh-save requirement.
- There is no migration or reset command.
- The prior implementation remains available at the
  `v1.0.0-working-alpha` Git tag.

## Authority And Safety

Factorio owns missions, grants, immutable plans, execution state, workers,
reservations, action receipts, and every gameplay mutation. Python owns AI
supervision, deterministic planning, conversation memory, traces, and
read-only caches. Protocol v2 action codecs are the only mutation boundary.

The model may submit typed topology and strategy preferences. It cannot submit
coordinates, Lua, RCON commands, or direct mutations. Every executable plan is
compiled, validated, previewed, bound to an immutable hash, approved, executed
idempotently, and verified against live game state.

## Removed Interfaces

Protocol v1, destructive event polling, sequential tasks, `propose`, `apply`,
`upsert_task`, and `worker_step` are not shipped. `/fc tasks` remains a
read-only projection over current execution state.

## Release Gates

The offline release gate consists of:

```powershell
python -m unittest tests.test_domain_actions tests.test_domain_execution tests.test_domain_mission tests.test_domain_planning tests.test_application_use_cases tests.test_architecture_contracts
python -m ruff check factorio_companion/contracts factorio_companion/domain factorio_companion/application factorio_companion/ports factorio_companion/adapters factorio_companion/capabilities factorio_companion/geometry factorio_companion/mission_blueprint.py factorio_companion/mission_strategy.py
python -m mypy
python -m pytest -q
python scripts/package_mod.py
python -m unittest tests.test_package_validation -v
```

The release archive is `dist/factorio-companion_2.0.0.zip`. Package validation
rejects mismatched metadata, files outside the production mod root, and either
fixture-only helper mod.

Live certification uses pinned Base Factorio `2.0.77`. Each headless workflow
retains its save, logs, plan, execution state, and result under `artifacts/` so
the first failure can be diagnosed without speculative reruns.
