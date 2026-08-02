# Factorio Companion 2.0 Efficiency Gate

This checkpoint replaces periodic history scans with bounded runtime work.

## Service Cycle

- An idle cycle sends only the protocol-v2 `poll` request.
- Event acknowledgements are batched once per returned page.
- Approved executions are advanced from the in-memory active set.
- Recovery reads the paginated `work_queue` at most once every 30 seconds.

## Factorio Runtime

- `work_queue` reads the persisted active-execution index unless terminal
  history is explicitly requested.
- Execution status changes synchronize that index at staging, approval,
  package advancement, cancellation, and load reconstruction.
- Worker ticks visit only the persisted active-mover index.
- Diagnostics use maintained execution, action, reservation, and worker
  gauges instead of recounting execution history.

The `work_queue.records_examined` counter makes the projection bound visible.
With 10,000 completed executions and two active executions, the normal read
examines two records. Explicit terminal-history reads remain paginated.

## Catalog And Planner

Complete catalogs are keyed by force, capability fingerprint, game version,
and mod versions in SQLite. Saving a changed force fingerprint invalidates the
stale force cache. Repeated planning against an identical identity performs no
additional paginated catalog RCON reads.

Planning telemetry records cache hits, misses, compilation counts, and elapsed
compile time by capability. The bridge records request count and UTF-8 request
and response body bytes for deterministic comparison with the 1.x baseline.

## Verification

The offline gate completed with `396 passed`, `3 skipped`, and `30` subtests in
144.60 seconds. The total suite remains within 10% of the 136.31-second working
alpha baseline while adding the new architecture and efficiency coverage.
