# Smart Copilot Architecture

## Authority Boundaries

The Lua mod is the authority for gameplay state. It owns missions, mission grants,
budget consumption, research actions, approval grants, plan status, tasks,
workers, reservations, alerts shown in game, and the durable set of executed
actions.

The Python service owns reasoning, player memory, observations, procedural planning, alert evaluation, and scheduling. SQLite lets the service restart without losing conversation or replay state.

The model receives one shared internal MCP-style tool registry used by chat and
mission supervision. Every tool has a JSON schema, permission class, capability
fingerprint, bounded result, and SQLite trace. The model can answer, clarify,
inspect, decompose a mission, compare deterministic quotes, and emit a typed
`PlanSketch`; it never receives raw RCON, Lua, coordinates, or a mutation tool.
The registry has an adapter boundary for a future external MCP server, but no
network-facing MCP endpoint is exposed.

## Mission Flow

```text
player objective
        |
        v
typed MissionSpec + deterministic MissionEnvelope quote
        |
        v
owner reviews one bounded mission grant
        |
        v
current TechnologySpec + CapabilitySnapshot fingerprint
        |
        v
model or offline strategist emits schema-2 typed topology
        |
        v
topology validation and up to three structured repair passes
        |
        v
capability registry supports / quote / compile / verify
        |
        v
immutable subplan auto-granted only inside the mission envelope
        |
        v
physical execution + verification + next mission event
```

Model calls occur at mission creation and strategic boundaries such as stage
completion, research unlock, blockers, and verification failure. Compiled work,
approved research, monitoring, status, and cancellation continue during an API
outage.

## Request Flow

```text
player chat or panel
        |
        v
durable Factorio event
        |
        v
conversation + read-only observations
        |
        v
model chooses answer / inspect / goal / revision
        |
        v
deterministic recipe graph and layout synthesis
        |
        v
Factorio placement validation
        |
        v
private render preview + immutable revision hash
        |
        v
owner approval
        |
        v
input/power validation + area/material reservation
        |
        v
two physical work packages + measured verification
```

## Procedural Planner

The planner builds its catalog from the running force, including enabled recipes,
ingredients, products, crafting categories, machine speed, placement items,
stack sizes, power-supply ranges, wire distances, energy use, and collision boxes.

For generic Nauvis production, it expands enabled fixed recipes with item and
fluid ingredients and one primary item output. It aggregates shared
intermediates, allocates deterministic item and fluid contracts, sizes machines
for crafting and inserter capacity, and compiles topological production blocks.
Dedicated ingredient belts use deterministic bounded A* routing, including
aligned underground pairs. Fluid ports are selected from directional live
prototype metadata and connected with pipes or underground pipes. Pole chains
connect the layout to the nearest existing power anchor. The dependency graph is
partitioned into two spatially contiguous work packages with stack-size-aware
supply trips.

Candidate anchors are retried when routing or placement fails. Every planned
prototype and final position is validated by Factorio before staging. The same
catalog, site context, goal, endpoints, and seed produce byte-identical output.
Schema-2 revisions hash production blocks, material flows, allocations,
dependencies, and ordered verification targets. Schema-3 subplans additionally
bind the mission, stage, envelope hash, deterministic quote, selected strategy,
and capability fingerprint.

The capability registry includes observation, generic item/fluid production,
electric mining,
smelting, Nauvis solid assembly, science labs, basic fluid chemistry, sulfuric
electronics, water-fed assembly, advanced oil components, rocket propellant,
rocket construction, rocket launch, and dedicated iron/copper rail outposts.
Prototype catalogs export entity fluid boxes, directional pipe connections,
rail placement metadata, and the live silo part requirement.
Completed production buffers can be promoted to worker supply only when the
mission stage explicitly grants that role. Rail outposts bind every service to
one train, two named stops, one cargo item, a live schedule, managed output
endpoints, and delivery-rate verification.

Red, logistic, generic electric-engine, chemistry, advanced-oil, concrete,
propellant, silo-construction, launch, and dedicated north-deposit rail slices
are independently
headless-tested. Coverage classifies every pinned official recipe and placeable
entity; CI rejects an unclassified prototype. Shared-network rail reuse, curved
or elevated routing, the full progression campaign, retrofits, and planetary
strategies remain integration frontiers.

## Risk And Revisions

Large, high-power, deconstructive, or cross-surface plans receive elevated risk. Approval always binds to the canonical plan hash.

An unexecuted plan can be revised in place. The prior task becomes superseded and its approval is cleared. Once world mutations have begun, the active plan must be cancelled and replaced with a new goal so already-built state is explicitly re-observed.

## Failure Recovery

- RCON joins multipart responses and paginated application data.
- Events remain queued until explicit acknowledgement.
- Processed event IDs are also stored in SQLite.
- Worker actions update task progress atomically in the mod.
- Package state, paths, reservations, and completed idempotency keys survive service and save reloads.
- Inventory withdrawal preflights capacity and rolls back both depots and logistic networks on failure.
- Workers re-request a path once after 300 stuck ticks and block with diagnostics after a second failure.
- Cancellation stops movement and releases package assignments and reservations while leaving completed construction intact.
- When the hosted reasoner fails, deterministic skills continue to answer new orders and approved tasks continue executing.
- A completed research unlock changes the capability fingerprint. Executing
  stages are left alone; persisted candidates let unstarted strategy selection
  retain its planner unless another legal quote clears the material/power,
  footprint, or throughput improvement threshold.
