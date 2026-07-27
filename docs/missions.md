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
5. Powered lab banks supplied from registered science outputs.
6. Basic oil chemistry, sulfuric electronics, water-fed recipes, and advanced
   oil processing.
7. Rocket propellant, live-prototype silo construction, assembled-rocket
   verification, and approval-bound launch.
8. Explicit belt and inserter replenishment stages whose output buffers become
   registered physical worker supply.
9. Legal research queue progression and unlock-triggered capability refresh.

Each domain above has deterministic unit or headless coverage. The remaining
campaign milestone is integration: run every stage from surveyed raw resources
through live research and one launch under a single mission grant. The foreman
still pauses at unsupported retrofit, train, military, cross-surface, or
planet-specific boundaries.

Rocket construction leases registered processing-unit, low-density-structure,
rocket-fuel, and manufactured-silo outputs. A worker physically collects the
silo item from its producing supply buffer, while dedicated belts feed the live
`rocket-part` recipe. Verification binds the new silo unit number and completes
when Factorio exposes its assembled rocket. The current part count and
starvation diagnostics survive save reloads.

During an OpenAI outage, already compiled work and approved research continue.
Monitoring, status, and cancellation also remain available. The mission pauses
only when it reaches a boundary that needs a new strategic decision.
