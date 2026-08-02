# ADR 0001: Gameplay Authority and Bounded Contexts

Status: Accepted for 2.0

## Decision

Factorio save state is authoritative for missions, grants, plans, approvals,
reservations, executions, workers, research actions, and committed mutations.
Python owns AI supervision, deterministic compilation, local conversation memory,
telemetry, and read-only caches. A Python restart must be recoverable entirely from
the protocol-v2 active-work projection.

The modular monolith has six bounded contexts: Mission, Planning, Geometry,
Execution, World/Capabilities, and AI Interface. Domain modules are pure and may
not import application code or adapters. Application use cases depend only on
domain objects and ports. RCON, SQLite, OpenAI, and rule-based behavior are
adapters assembled at the service boundary.

## Consequences

- No Python-side state transition is considered committed until Factorio returns
  its canonical state.
- Factorio mutations require an approved immutable revision and an idempotency
  key.
- Capability packages compose shared planning services; gameplay capabilities do
  not inherit implementation from one another.
- Read models such as `/fc tasks` and diagnostics are projections, not alternate
  authorities.
