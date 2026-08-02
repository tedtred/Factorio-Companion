# ADR 0003: Fresh-Save 2.0 Boundary

Status: Accepted for 2.0

## Decision

Factorio Companion 2.0 uses mod/service version `2.0.0`, protocol version `2`, a
new state schema `1`, and PlanRevision schema `6`. It does not migrate or reset
1.x Factorio state or SQLite databases. Detection of either leaves the companion
inert and reports the fresh-save requirement without mutating the old state.

The working 1.x source and its migration history are preserved by the annotated
`v1.0.0-working-alpha` tag. They are not retained as compatibility branches in the
2.0 runtime.

## Consequences

- A 2.0 installation requires a newly generated save and SQLite database.
- Familiar commands and panel workflows remain, but target the new application
  use cases and projections.
- Removing migrations and dual execution paths is an intentional reliability and
  maintenance tradeoff, not an accidental compatibility regression.
