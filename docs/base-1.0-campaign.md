# Base 1.0 Autonomous Modular Factory Campaign

> **Status: parked on 2026-12-14.** The Base 1.0 catalog campaign is no longer
> a release goal. The project now targets a general in-game companion that
> handles arbitrary player requests and modded content, measured by a task
> benchmark rather than by this vanilla campaign. Nothing here is deleted: the
> certified slices and the stage-only contract smoke stay in CI as regression
> tests, and the campaign code keeps working. The gates in
> [Parked Gates](#parked-gates) do not block a release.

This document is the holding point for the first complete foreman campaign. It
separates implemented contracts from physically certified behavior so a staged
mission is never mistaken for a finished autonomous factory.

## Acceptance Contract

- Runtime: pinned Factorio `2.1.25`, Base only (ported from `2.0.77` on
  2026-12-14; the measurements below were taken on `2.0.77`).
- Start: a normal generated Base world with enemy bases disabled, no prepared
  terrain, granted research, created resources, powered depot, or fixture
  supply stock. Bootstrap begins from the ordinary starting inventory.
- Architecture: `hybrid-rail` for full certification.
- Research: every finite Factorio 1.0-equivalent technology; infinite tails are
  excluded.
- Production: 60 SPM for all six pre-space sciences, with at least 54 SPM
  measured; 20% power reserve; two-minute intermediate buffers.
- Catalog: every official non-hidden Base 1.0 recipe item manufactured to its
  managed stock policy.
- Rail: separate item/fluid services, two loaded round trips, and at least 80%
  of each approved rate.
- Finish: required research launches followed by one proof rocket launch.
- Recovery: supervisor restart and save reload without duplicate mutations.

## Implemented

- Companion 2.0 starts from fresh save schema 1 and SQLite schema 1; plan
  revisions use schema 6. Legacy state is rejected without mutation.
- Stable world profiles, bounded survey sectors, merged resource patches, and
  bootstrap checkpoints are authoritative in the save. Survey coverage remains
  provisional until a physical worker reaches the sector.
- A pinned fresh-world runner certifies seed `424242`, Base-only mod loading,
  disabled enemy bases, rejection of all fixture mutation, natural starting
  resources, and save/SQLite recovery without changing terrain or technology.
- The same generated-world gate physically surveys and mines, hand crafts the
  starter infrastructure, builds one boiler and two steam engines, activates a
  second worker, registers the first depot, and verifies powered plate output.
- A reproducible export binds 190 Base 1.0 craftable items and 183 finite
  technologies to live 2.0 prototypes. The source manifest is content-hashed.
- Stock ledgers split 151 civilian and 39 military items, with the military
  catalog behind its own mission grant.
- Envelope schema 2 hashes catalog, architecture, module versions, rail
  standard, research closure, stock targets, zones, and budgets.
- Deterministic architecture quotes and versioned 32x32 module templates cover
  hybrid rail, rail city blocks, and main bus.
- Typed rail networks, services, stop contracts, capacity quotes, signaling
  standards, and uranium acid-service requirements are persisted.
- Protocol, internal foreman tools, `/fc` commands, and the Missions panel
  expose catalog, architecture, modules, and rail state.
- The deterministic campaign supervisor stages domains 1-9, finite research,
  repeating catalog batches, the linked military gate, and final launch.
- A Base-only runner stages and approves both grants without OpenAI. Physical
  mode uses real package workers and contains no `instant_complete` or
  `instant_verify` path.
- Physical workers provisionally approach validated destinations while a live
  Factorio path request is pending, revalidate cached stand positions, and do
  not stop on conveyor tiles. Package batching preserves dependency gates
  without creating one supply trip per upstream action.
- Burner smelting uses separate ore, coal, and output belts. Long-handed fuel
  inserters are selected only when present in the live capability fingerprint;
  source extraction is sized to exported inserter capacity.
- Watch mode provides a locked read-only spectator group, fixed startup speed,
  camera/follow controls, and mission telemetry overlay.
- Fast Python/Lua tests, base-only mod loading, and stage-only campaign staging
  pass.

## Certified Slices

Independent headless scenarios currently certify red and logistic science,
generic mixed solid/fluid production, oil domains, concrete, rocket fuel, silo
construction, approval-bound launch, adverse recovery cases, and dedicated
iron/copper rail outposts. These prove the capability pieces, but do not yet
prove their uninterrupted campaign composition.

The older prepared-map diagnostic campaign is physically certified through
`stage-035-smelting`:

- Mining sustained approximately 600.16 iron ore/min, 239.68 copper ore/min,
  119.84 coal/min, and 59.68 stone/min.
- Smelting committed all 1,331 approved actions with zero duplicate entities.
  Worker 1 committed 717 actions and worker 2 committed 614.
- The measured two-minute window reached 600.82 iron plates/min and 243.79
  copper plates/min, above the required 540 and 216 minimums.
- A Python supervisor restart reconstructed progress from Factorio state.
- The next diagnostic-fixture frontier is `stage-036-transport-belt-supply`.

These measurements remain valuable execution regressions, but they are not
accepted as evidence that layout selection works on arbitrary generated maps.
The fresh-world campaign restarts certification at survey and bootstrap.

Preserved development saves:

- `fc-mining-complete.zip`: clean post-mining checkpoint.
- `fc-smelting-complete.zip`: verified smelting plus the first 22 actions of
  stage 036, which began before the supervisor's next polling interval.
- `fc-smelting-correct-source-failure.zip`: pre-fix mixed-lane starvation
  evidence retained for regression diagnosis.

## Parked Gates

These were the open release gates when the campaign was parked. They are kept
as a record of where the campaign stopped, not as a to-do list. Gate 5
(byproducts and probabilistic recipes) is the one item that carries over to the
general roadmap, where a general recipe solver replaces per-family work.

1. Extend the certified fresh bootstrap into research and the first science
   stages without introducing prepared terrain, granted research, or fixture
   supplies.
2. Continue the prepared-map diagnostic run from stage 036 as a regression, but
   do not promote its coordinates or resource assumptions into fresh planning.
3. Make all domain layouts consume `ModuleTemplate` ports and reserved cells.
   Architecture metadata is authoritative, but several compilers still use
   direct approved-zone geometry.
4. Upgrade the campaign rail compiler from the certified dedicated straight
   shuttle to the full reusable right-hand two-track backbone, curves,
   junctions, sidings, bypasses, and 1-4/1-2 train standards.
5. Close catalog capability families for byproducts, probabilistic recipes,
   uranium/Kovarex, barreling, equipment, vehicles, military products, and
   rocket mechanics. Every prototype is classified; not every family is
   executable in the batch mall yet.
6. Reconcile every stage quote with physical construction replenishment so a
   legal unlocked strategy cannot wait indefinitely for a material the starter
   or mall contract omitted.
7. Recount managed stock from authoritative inventories instead of relying only
   on verified additive batch ledger updates.
8. Certify sustained six-science throughput, oil balancing, uranium supply,
   20% power reserve, exact budgets, both-worker contribution, and all rail
   contracts under save/service recovery.
9. Promote the full campaign to a nightly and release gate only after it passes
   locally without shortcuts. Stage-only loading stays in core CI as a
   regression.

## Commands

```powershell
# Fast Base-only schema/catalog/mission smoke
python scripts/run_headless_legacy_campaign.py --stage-only --architecture hybrid-rail --speed 64

# Honest generated-world bootstrap gate
python scripts/run_headless_fresh_campaign.py --seed 424242 --speed 64

# Physical development gate
python scripts/run_headless_legacy_campaign.py --architecture hybrid-rail --speed 64

# Resume the certified integrated checkpoint
python scripts/run_headless_legacy_campaign.py --resume --resume-save fc-smelting-complete --architecture hybrid-rail --speed 64

# Read-only local spectator run
python scripts/run_headless_fresh_campaign.py --watch --open-client --speed 4
```

Artifacts are written to `artifacts/headless-legacy-campaign/`. The first files
to inspect after a failure are `result.json`, `factorio.log`, the civilian and
military mission snapshots, and `legacy-campaign.sqlite3`.
