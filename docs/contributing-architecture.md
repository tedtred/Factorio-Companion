# Architecture Contributor Guide

Factorio Companion 2.0 is a modular monolith with enforced hexagonal
boundaries. Structural checks are release contracts, not a temporary cleanup
tool.

## Choose The Owner

- Put mission and plan invariants in `domain`; domain code imports neither
  application nor adapters.
- Put orchestration policy in `application` and express external needs as a
  `ports` protocol.
- Put RCON, SQLite, OpenAI, and rule-based implementations in `adapters`.
- Put deterministic recipe and layout phases in `planning` or `geometry`.
- Put gameplay-domain composition in a capability package. Capabilities expose
  `supports`, `quote`, `compile`, and `verify` and never inherit from another
  gameplay capability.
- Put AI-facing goals, observations, sketches, and validation results in
  contract DTOs. DTOs carry data and do not own mission or planning rules.

## Import Rules

Production code must import the owning module. Do not import the compatibility
facades `copilot_models`, `procedural_planner`, `compact_production`,
`contracts.models.*`, or `state_store`. Those names exist for external 2.x
callers, scripts, and regression fixtures.

Do not import underscore-prefixed symbols across modules. Extract a named
public phase service when behavior needs more than one owner. Keep the internal
import graph acyclic.

Domain dataclass fields use immutable values. Raw `dict[str, Any]`, mutable
lists, sets, and mappings belong at wire boundaries. Convert protocol payloads
through codecs and preserve canonical field order and hashes.

## Size And Shape

- Production Python modules are limited to 2,000 lines.
- Python functions are limited to 250 lines.
- Compatibility facades are limited to 150 lines and may contain only imports,
  aliases, `__all__`, docstrings, and documented boundary adapters.
- `control.lua` remains composition and event registration; Lua state writes
  belong to context repositories.

There is no exemption file or allowlist. Split a large implementation by pure
phase and ownership instead of suppressing the check.

## Persistence

Use the repository matching the data context: conversation, observation,
planning artifact, catalog, world cache, trace, alert, or event journal. They
share the transaction manager created by `persistence.store`. Do not add SQL to
`state_store.py` or bypass repository transactions.

Any schema change is a product decision. This architecture milestone preserves
SQLite schema 1 and the fresh-save boundary; changing either requires its own
explicit migration or major-version plan.

## Verification

Run before committing:

```powershell
python -m ruff check
python -m mypy
python -m pytest tests/test_architecture_contracts.py -q
python -m pytest tests -q
python scripts/package_mod.py
python -m pytest tests/test_package_validation.py -q
```

For planner-sensitive changes, run the reproducible performance matrix:

```powershell
python scripts/benchmark_architecture_planners.py `
  --baseline docs/architecture-exemption-benchmarks-baseline.json
```

It performs one warm-up and five measured fresh-process runs for red, logistic,
mixed, mining, smelting, bootstrap power, and rail. A comparable median more
than 10% above baseline fails the command.
