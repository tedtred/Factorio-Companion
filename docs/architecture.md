# Smart Copilot Architecture

## Authority Boundaries

The Lua mod is the authority for gameplay state. It owns missions, mission grants,
budget consumption, research actions, approval grants, plan status, tasks,
workers, reservations, alerts shown in game, and the durable set of executed
actions.

The Python service owns reasoning, player memory, observations, procedural planning, alert evaluation, and scheduling. SQLite lets the service restart without losing conversation or replay state.

The model receives bounded inspection and strategy tools. It can answer, clarify,
inspect, decompose a mission, compare deterministic quotes, and emit a typed
`PlanSketch`. It never receives raw RCON, Lua, coordinates, or a mutation tool.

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
model or offline strategist emits typed PlanSketch
        |
        v
capability-planner supports / quote / compile / verify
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

For Nauvis solid assembly, it expands enabled acyclic recipes with one main
product and up to five solid ingredients. It aggregates shared
intermediates, allocates deterministic input contracts, sizes machines for
crafting and inserter capacity, and compiles topological production blocks.
Dedicated ingredient belts use deterministic bounded A* routing without crossings
or mixed materials. Pole chains connect the layout to the nearest existing power
anchor. The dependency graph is partitioned into two spatially contiguous work
packages with stack-size-aware supply trips.

Candidate anchors are retried when routing or placement fails. Every planned
prototype and final position is validated by Factorio before staging. The same
catalog, site context, goal, endpoints, and seed produce byte-identical output.
Schema-2 revisions hash production blocks, material flows, allocations,
dependencies, and ordered verification targets. Schema-3 subplans additionally
bind the mission, stage, envelope hash, deterministic quote, selected strategy,
and capability fingerprint.

The capability-planner registry includes observation, electric mining,
smelting, Nauvis solid assembly, science labs, basic fluid chemistry, sulfuric
electronics, water-fed assembly, advanced oil components, rocket propellant,
rocket construction, and rocket launch. Prototype catalogs export entity fluid
boxes, directional pipe connections, and the live silo part requirement.
Completed production buffers can be promoted to worker supply only when the
mission stage explicitly grants that role.

Red, logistic, chemistry, advanced-oil, concrete, propellant, silo-construction,
and launch slices are independently headless-tested. The full progression
campaign, retrofits, and planetary strategies remain the next integration
frontiers.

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
