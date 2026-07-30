# Bridge Protocol

`/fcbridge` is a private JSON-over-RCON command. In-game players cannot invoke it. Configure `fc-bridge-secret` when RCON is exposed beyond the local container network.

The Python client keeps one authenticated RCON connection per bridge and
reconnects with bounded retries after a server restart. Long-running schedulers
must close the bridge when replacing it; opening a socket for every worker
action can exhaust local ephemeral ports.

## Protocol v2 Envelope

Requests use:

```json
{
  "version": 2,
  "request_id": "py-17",
  "action": "poll",
  "idempotency_key": "optional-stable-key"
}
```

Responses echo `request_id` and `version`:

```json
{
  "ok": true,
  "version": 2,
  "request_id": "py-17"
}
```

Mutating requests cache successful responses by `idempotency_key`. Worker actions also keep a durable executed-action record, so a service restart cannot repeat a completed withdrawal or build.

## Events

`poll` is non-destructive for v2. It returns up to `limit` events after the optional `after` ID. The service processes an event, records it locally, then calls:

```json
{"version":2,"action":"ack","event_ids":[17]}
```

Unacknowledged events remain in Factorio save data and are replayed after a service failure. A v1 `poll` retains the original destructive behavior for compatibility.

## Read Actions

- `ping`: protocol, mod, schema, and tick information.
- `snapshot`: bounded world state around connected players.
- `observe`: typed `overview`, `production`, `power`, `logistics`, `workers`, or `threats` observation.
- `catalog`: paginated recipes, crafting machines, placeable entities, and item stack sizes.
- `technologies`: paginated force technologies, prerequisites, unlock effects,
  science costs, levels, and research triggers.
- `capabilities`: the force's deterministic fingerprint over currently enabled
  recipes, machines, entities, surfaces, researched technologies, and modifiers.
- `inputs`: paginated registered production-input contracts.
- `fluid_inputs`: paginated registered tank and pipe-connection contracts.
- `site_context`: bounded item/fluid endpoints, blockers, resources, water,
  electric poles, rails, signals, and train stops near a build site.
- `world_profile`: stable map seed, generation controls, active mods, enemy
  setting, surface, force, and profile fingerprint.
- `world_survey`: persist one bounded sector and merge observed resource
  patches. Coverage is provisional unless the named physical worker is at the
  sector center.
- `survey_sectors` and `resource_patches`: paginated authoritative survey
  records.
- `bootstrap_state`: the authoritative fresh-world bootstrap checkpoint.
- `rail_services`: paginated authoritative train bindings, schedules, delivery
  counts, and measured service state.
- `catalog_profile` and `catalog_status`: paginated legacy mappings, stock
  targets, behavior checks, research progress, and launch ledger.
- `architecture_quotes` and `module_templates`: bounded deterministic factory
  architecture candidates and versioned 32x32 module contracts.
- `rail_networks`: paginated mission rail standards, services, stops, and
  approved delivery contracts.
- `missions`: paginated authoritative mission, stage, grant, budget, research,
  and active-plan summaries.
- `plans` and `tasks`: paginated save-state records.
- `validate_plan`: shape and game-side placement validation without changing the world.

Paginated responses include `next_cursor`. Omit it or set it to null when complete.

## Plan Lifecycle

```text
drafted -> pending_approval -> approved -> working -> complete
                                  |
                                  -> superseded / denied / blocked
```

`stage_plan` stores a `PlanRevision` and its compiled task. A plan revision includes:

- Immutable `revision_hash`.
- Owner, force, surface, goal, and planner version.
- Entity and tile previews.
- Typed worker actions and idempotency keys.
- Input contracts, work packages, dependencies, and a verification specification.
- Material estimate, acceptance criteria, expected metrics, and risk assessment.

The mod renders previews only to the owner. Approval stores `approved_revision_hash` and activates the matching task. Any replacement revision clears the previous grant. Only the owner or a server administrator may approve, deny, preview, or cancel the associated work.

Legacy `propose` and `apply` actions retain the original construction-ghost workflow.

## Mission Lifecycle

```text
drafted -> awaiting_approval -> active -> paused_strategy -> active -> complete
                                  |              |
                                  v              v
                              cancelled       blocked
```

- `stage_mission` stores a typed mission and immutable envelope.
- `approve_mission` creates an owner-bound `MissionGrant` for the envelope hash.
- `mission_step` advances authoritative stage state without making strategic
  guesses.
- `queue_research` appends a validated prerequisite closure after existing
  player-created queue entries.
- `stage_plan` may auto-grant a schema-3 subplan only when its mission/stage,
  envelope hash, risk, surface, expansion-zone positions, material quote, power
  quote, and area quote all fit the active grant.
- `cancel_mission` cancels active mission work and revokes the grant.
- `select_architecture` requests a new schema-2 mission envelope before
  approval. An approved architecture is immutable.

Research lifecycle events update the capability fingerprint and produce durable
mission events. Future technology can guide sequencing, but an executable plan is
rejected if it names a recipe, machine, or entity absent from the current
capability snapshot.

## Worker Execution

New plans compile into:

```text
inspect -> reserve -> execute_packages -> verify
```

`work_package_step` advances one authoritative package. Before mutation it validates:

1. The task is active.
2. The requested package belongs to the current task and is not assigned elsewhere.
3. The plan and task revision match the approval grant.
4. Input endpoint identity, item contract, build area, power anchor, and material manifest are unchanged.
5. Area, worker, and material reservations are valid.
6. The worker has physically reached the action and Factorio still permits it.

The response includes canonical task, package, and worker state. Each action is recorded
under a revision-bound idempotency key before package progress advances. Retrying a
completed action or package does not consume more items or place another entity.
Workers spawn only at a registered same-surface depot, use Factorio path requests,
and return for inventory-safe supply trips.

Rail package actions add station naming, atomic train fueling, schedule
configuration, and managed-output registration. Rolling-stock verification
follows the authoritative train ID after it moves instead of requiring a
locomotive to remain at its construction coordinate.

Schema-v2 sequential tasks continue through `worker_step` unchanged.

## Verification

Construction verification checks entity identity, position, direction, recipe,
power, and planned belt placement. Throughput verification waits 3,600 ticks,
then compares force production-stat deltas over at least 7,200 ticks. A 60 SPM
red-science plan succeeds at 54 SPM or more. It blocks after 21,600 verification
ticks with power, starvation, output blockage, and measured-rate diagnostics.

Rocket construction additionally binds the newly built silo unit number,
validates its live `rocket-part` recipe and three ordered material flows, and
persists part progress. Completion uses Factorio's attached rocket entity rather
than assuming the transient `rocket_parts` counter is monotonic. Launch
verification separately binds that silo identity and requires the force launch
statistic to increase after the approved worker action.

Rail-delivery verification binds each train, its two uniquely named connected
stops, cargo item, fuel, and schedule. It requires two loaded arrivals per
service and at least 80% of the approved delivery quote before completing.

## Save Migration

`ensure_storage` upgrades older saves to schema version 8 in place. Existing IDs,
actions, revision hashes, and approval grants are retained. Mission, grant,
research, item/fluid input, topology, package, verification, path-request, and
action-result collections are defaulted without rewriting older plan revisions.
Catalog profiles and ledgers, architecture quotes, module instances, rail
networks, services, and deliveries are likewise defaulted without changing
existing mission or plan hashes. World profiles, survey sectors, resource
patches, and bootstrap records are added as empty collections; migration never
invents observations for an older save.
Legacy workers are adopted as owner `0` until replaced by per-player workers.
