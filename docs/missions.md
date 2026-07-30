# Mission Foreman

Missions turn a long-horizon objective into a sequence of approved, measurable
stages. Factorio owns the mission, grant, budget ledger, research actions,
subplans, workers, and completion state. SQLite stores model summaries, typed
sketches, deterministic candidate comparisons, observations, and traces.

## Approval Boundary

The owner reviews one `MissionEnvelope` containing:

- Approved force, surfaces, and bounded expansion zones.
- Construction, configuration, and optional mission-required research actions.
- Maximum risk and deterministic material, power, and area budgets with 15%
  tolerance.
- No deconstruction, military work, or cross-surface work by default.

Every construction stage still produces an immutable revision. The mod grants it
without another prompt only when its exact hash, quote, actions, and positions fit
the active envelope. Anything outside that boundary returns to player approval.

## Technology Rules

The service reads every force technology and derives a capability fingerprint
from the live unlocked recipes, machines, entities, surfaces, researched
technologies, and modifiers.

- Executable plans use only the current fingerprint.
- The strategist may name future research objectives, never future build actions.
- Deterministic code computes and validates prerequisite closure.
- Mission research is appended after player-created queue entries.
- Trigger research, unavailable technology, unrelated military research, and
  illegal prerequisite order are rejected.
- Unlocks do not redesign executing work. Unstarted strategy candidates retain
  their current planner unless a legal replacement materially improves cost,
  power, footprint, or throughput headroom.

## Current Campaign Capability

The greenfield Nauvis mission currently has deterministic planners for:

1. Bounded resource/water and starter-power observation.
2. Electric mining into registered output buffers.
3. Burner-furnace iron/copper smelting into registered plate buffers.
4. Enabled solid-item assembly with up to five ingredients.
5. Generic fixed item/fluid production from registered chests, tanks, or pipe
   connections, composed from typed topology and compiled against live ports.
6. Powered lab banks supplied from registered science outputs.
7. Basic oil chemistry, sulfuric electronics, water-fed recipes, and advanced
   oil processing.
8. Rocket propellant, live-prototype silo construction, assembled-rocket
   verification, and approval-bound launch.
9. Explicit belt and inserter replenishment stages whose output buffers become
   registered physical worker supply.
10. Legal research queue progression and unlock-triggered capability refresh.
11. Dedicated iron/copper rail outposts with powered mines, loading and
    unloading buffers, bidirectional two-wagon trains, managed output
    endpoints, and measured delivery contracts.

Each domain above has deterministic unit or headless coverage. The remaining
campaign milestone is integration: run every stage from surveyed raw resources
through live research and one launch under a single mission grant. The foreman
still pauses at unsupported retrofit, shared-network rail modification,
military, cross-surface, or planet-specific boundaries.

The north-deposit rail mission inspects bounded ore samples, current railway
technology, power, terrain, supplies, and existing rail infrastructure. It
queues only missing legal rail prerequisites, then compiles separate iron and
copper services. The first strategy intentionally uses dedicated straight lines
when safe attachment to an existing network cannot be proven; it does not
modify existing signals. Each service must retain its approved train, schedule,
stops, fuel, and managed outputs and complete two loaded deliveries at 80% of
the quoted 900 items/minute rate. The compiler provisions 32 drills per
unmodified base-game ore service, giving the mine a small deterministic
capacity reserve without inflating the approved delivery quote.

Rocket construction leases registered processing-unit, low-density-structure,
rocket-fuel, and manufactured-silo outputs. A worker physically collects the
silo item from its producing supply buffer, while dedicated belts feed the live
`rocket-part` recipe. Verification binds the new silo unit number and completes
when Factorio exposes its assembled rocket. The current part count and
starvation diagnostics survive save reloads.

During an OpenAI outage, already compiled work and approved research continue.
Monitoring, status, and cancellation also remain available. The mission pauses
only when it reaches a boundary that needs a new strategic decision.

## Base 1.0 Catalog Campaign

The schema-2 campaign envelope binds the selected architecture, hashed legacy
catalog, module-template versions, rail standard, finite research closure,
stock policy, zones, and deterministic budgets. Changing architecture before
approval restages both civilian and linked military envelopes with new hashes;
executing construction is never redesigned.

The checked-in normal-mode catalog contains 190 craftable Factorio 1.0 items
mapped to real Base 2.0 prototypes. The primary grant owns 151 civilian targets.
A separately approved linked mission owns 39 military targets and may consume
shared science without deploying weapons or engaging enemies. Long-tail items
are scheduled through repeatable batch-mall stages rather than one permanently
dedicated assembler per item.

Auto architecture ranking uses deterministic transport distance, footprint,
material cost, expansion headroom, and the stable tie-break order
`hybrid-rail`, `rail-city-block`, `main-bus`. Hybrid rail is the full campaign
target; the other two architectures currently carry contract and slice
coverage. Exact progress and unresolved physical gates are maintained in
[base-1.0-campaign.md](base-1.0-campaign.md).
