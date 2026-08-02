# ADR 0002: Typed Actions and Protocol V2

Status: Accepted for 2.0

## Decision

Protocol v2 is the only process-boundary contract. Domain and application code use
immutable typed actions. Only the protocol codec converts those actions to or from
wire dictionaries. The checked-in `protocol-v2.json` manifest defines supported
operations, action payloads, pagination, and idempotency, and automated tests keep
the manifest and Python codec aligned. Lua parity is added during bridge
modularization.

The supported execution lifecycle is `inspect -> reserve -> execute_packages ->
verify`. Sequential tasks and the protocol-v1 mutation surface do not exist in the
2.0 architecture.

## Consequences

- Unknown action kinds and missing required fields fail at the boundary.
- Action dependencies and idempotency keys are explicit and immutable.
- Hashing uses canonical wire values produced by the codec, not arbitrary object
  representations.
- Protocol compatibility is tested as a contract rather than inferred from Python
  and Lua implementation details.
