# Factorio Companion 2.0 Architecture

## Modular Monolith

```text
chat / panel / durable events
              |
              v
inbound adapters -> application use cases -> ports <- outbound adapters
                         |                           RCON / SQLite / model
                         v
                  immutable domain
                         ^
                         |
mission adapter -> capability registry -> planning / geometry
                         |
                         v
               protocol-v2 plan codecs -> Factorio authority
```

Domain code imports neither application nor adapters. Application use cases
depend only on immutable domain values and ports. RCON, SQLite, OpenAI, the
rule-based supervisor, and campaign coordination are adapters. Gameplay
domains implement composition-based `supports`, `quote`, `compile`, and
`verify` contracts over shared planning and geometry services.

The application layer owns mission event handling, bounded reconciliation, and
the generic order/mission/plan/execution use cases. The mission coordinator is
an inbound compatibility adapter: it selects concrete capability compilers and
translates their results into the same application and domain boundaries. It
does not own mission state, plan hashing, or persistence rules.

## Code Ownership

| Context | Canonical owner | Responsibility |
| --- | --- | --- |
| Mission | `domain.mission` | Aggregate transitions, grants, stages, budgets, cancellation, and blockers |
| Planning | `domain.planning` | Immutable revisions, typed actions, allocations, flows, packages, verification, and canonical hashes |
| Execution | `domain.execution` | Authoritative execution projection and phase invariants |
| World/capabilities | `domain.world`, `domain.technology` | Immutable catalog identities, observations, technologies, and capability fingerprints |
| AI interface | `contracts.models.topology` | Goals, sketches, candidates, and validation DTOs without business rules |
| Planning kernel | `planning`, `geometry` | Recipe math, routing, packing, power, packages, BlueprintIR validation, and deterministic assembly |
| Gameplay capabilities | `capabilities`, `bootstrap`, `rail` | Composition-based domain compilers implementing `supports`, `quote`, `compile`, and `verify` |
| Application | `application` | Use cases and event-driven policy through ports |
| Persistence | `persistence` | Eight repositories, one transaction manager, and schema-1 store composition |
| Integrations | `adapters` | RCON, SQLite port adapters, reasoners, telemetry, and legacy workflow translation |

`MissionState` is an alias of the canonical `Mission` aggregate, and every
internal plan is `domain.planning.PlanRevision`. The sixteen action variants in
`domain.actions` are the only internal mutation vocabulary. Mutable wire
dictionaries exist only at codecs and adapters; domain JSON is represented by
immutable, canonically ordered values.

## Compatibility Imports

The 2.x public imports `copilot_models`, `procedural_planner`,
`compact_production`, `contracts.models.*`, and `state_store` remain available
as thin re-export facades. Production modules may not import them. New internal
code imports the owning domain, planning, capability, or persistence module.
The architecture suite rejects facade dependencies, underscore-prefixed
cross-module imports, dependency cycles, mutable domain fields, and behavior in
facades.

`CompanionStateStore` is composed in `persistence.store`; the root
`state_store` module only preserves the public import. Its eight repositories
share one SQLite connection and transaction manager, and schema initialization
remains one atomic schema-1 transaction.

## Authority Boundaries

The Lua mod is the authority for gameplay state. It owns missions, mission grants,
budget consumption, research actions, approval grants, plan status, executions,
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

## Blueprint Compilation Boundary

Every new mission subplan is converted to a neutral `BlueprintIR` before it is
sent to Factorio. The IR contains entities, tiles, wires, typed ports, recipe
configuration, collision boxes, and source action IDs. A sparse spatial index
performs deterministic overlap queries without allocating a dense world grid.
Versioned templates can be rotated and translated, and the cache key binds the
template version, live capability fingerprint, world profile, and deterministic
inputs.

The native codec can emit and inspect Factorio blueprint strings for diagnostics.
Draftsman is available through the optional `blueprint` dependency and is loaded
only when requested. It is a secondary validation/export backend; live Factorio
placement checks remain authoritative. The model never receives blueprint
coordinates and cannot use either backend to bypass plan validation or approval.
The rationale and external project review are recorded in
[blueprint-tooling.md](blueprint-tooling.md).

## Fresh-World State

Companion 2.0 save schema 1 owns authoritative world profiles, survey sectors,
resource patches, and bootstrap records. A world profile binds the map seed, map
generation controls, active mod versions, surface, and force into a stable
fingerprint. Survey sectors without a companion worker at their center are
stored as provisional; only a same-force, same-surface physical observer can
mark coverage complete.

SQLite schema 1 caches those typed summaries for comparisons and traces. It
cannot approve work or recover authoritative bootstrap progress. The fresh-world
headless path uses normal Base map generation with enemy bases disabled and an
inert marker that prevents the legacy test helper from initializing or mutating
the map.

The capability registry includes observation, generic item/fluid production,
electric mining,
smelting, Nauvis solid assembly, science labs, basic fluid chemistry, sulfuric
electronics, water-fed assembly, advanced oil components, rocket propellant,
rocket construction, rocket launch, bounded physical fish gathering, and
dedicated iron/copper rail outposts.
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

## Modular Campaign Architecture

Campaign envelopes select one immutable `FactoryArchitecture` before approval:

- `hybrid-rail`: compact 64x64 production districts, 16-tile service
  corridors, local belts and pipes, and remote-resource railheads.
- `rail-city-block`: 128x128 blocks with a 96x96 buildable interior and a
  right-hand two-track perimeter.
- `main-bus`: a 24-tile, twelve-lane/two-pipe spine with 32x32 branches and a
  remote-resource railhead.

All architectures share versioned 32x32 `ModuleTemplate` cells with cardinal
item, fluid, power, and rail ports. `ArchitectureQuote` ranks feasible
candidates deterministically and `ModuleInstance` records the selected cell,
slot, footprint, and reserved expansion margin in Factorio save state.

The catalog and mission contract layers are implemented. Some current domain
compilers still place directly inside approved zones instead of snapping every
action to module ports; replacing those residual layouts is a named release
gate, not an implicit fallback. The detailed boundary is in
[base-1.0-campaign.md](base-1.0-campaign.md).

## Risk And Revisions

Large, high-power, deconstructive, or cross-surface plans receive elevated risk. Approval always binds to the canonical plan hash.

An unexecuted plan can be revised in place. The prior execution becomes
superseded and its approval is cleared. Once world mutations have begun, the
active plan must be cancelled and replaced so built state is re-observed.

## Failure Recovery

- RCON joins multipart responses and paginated application data.
- Events remain queued until explicit acknowledgement.
- Processed event IDs are also stored in SQLite.
- Worker actions update execution progress atomically in the mod.
- Package state, paths, reservations, and completed idempotency keys survive service and save reloads.
- Inventory withdrawal preflights capacity and rolls back both depots and logistic networks on failure.
- Workers re-request a path once after 300 stuck ticks and block with diagnostics after a second failure.
- Cancellation stops movement and releases package assignments and reservations while leaving completed construction intact.
- When the hosted reasoner fails, the rule-based supervisor remains available
  and approved executions continue.
- A completed research unlock changes the capability fingerprint. Executing
  stages are left alone; persisted candidates let unstarted strategy selection
  retain its planner unless another legal quote clears the material/power,
  footprint, or throughput improvement threshold.

## Fresh Major Boundary

There is no 1.x save or SQLite migration. Initialization accepts only an empty
save/database or current 2.0 metadata (`protocol=2`, save schema `1`, plan
schema `6`). Legacy state is detected without mutation and the Companion stays
inert while normal Factorio play continues. The 1.x source is preserved at the
`v1.0.0-working-alpha` tag.
