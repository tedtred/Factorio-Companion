# Factorio Companion 2.0 Release Contract

Factorio Companion 2.0 is a fresh-save major release. It publishes mod and
Python version `2.0.0`, protocol version `2`, Factorio state schema `1`, SQLite
schema `1`, and `PlanRevision` schema `6`.

## Compatibility Boundary

- Start 2.0 with a new SQLite database. The mod may be added to a newly
  generated save or to an existing save that never had Companion 1.x.
- A 1.x save or database is detected and left untouched. Companion remains
  inert and reports the fresh-save requirement.
- There is no migration or reset command.
- The prior implementation remains available at the
  `v1.0.0-working-alpha` Git tag.

## Authority And Safety

Factorio owns missions, grants, immutable plans, execution state, workers,
reservations, action receipts, and every gameplay mutation. Python owns AI
supervision, deterministic planning, conversation memory, traces, and
read-only caches. Protocol v2 action codecs are the only mutation boundary.

The model may submit typed topology and strategy preferences. It cannot submit
coordinates, Lua, RCON commands, or direct mutations. Every executable plan is
compiled, validated, previewed, bound to an immutable hash, approved, executed
idempotently, and verified against live game state.

## Removed Interfaces

Protocol v1, destructive event polling, sequential tasks, `propose`, `apply`,
`upsert_task`, and `worker_step` are not shipped. `/fc tasks` remains a
read-only projection over current execution state.

## Release Gates

The offline release gate consists of:

```powershell
python -m unittest tests.test_domain_actions tests.test_domain_execution tests.test_domain_mission tests.test_domain_planning tests.test_application_use_cases tests.test_architecture_contracts
python -m ruff check factorio_companion/contracts factorio_companion/domain factorio_companion/application factorio_companion/ports factorio_companion/adapters factorio_companion/capabilities factorio_companion/geometry factorio_companion/mission_blueprint.py factorio_companion/mission_strategy.py
python -m mypy
python -m pytest -q
python scripts/package_mod.py
python -m unittest tests.test_package_validation -v
```

The release archive is `dist/factorio-companion_2.0.0.zip`. Package validation
rejects mismatched metadata, files outside the production mod root, and either
fixture-only helper mod.

The final offline certification on 2026-08-02 passed `424` tests, skipped `3`
optional tests, and passed `30` unittest subtests in `141.56` seconds. The
domain/application/architecture command above passed `38` tests in `2.67`
seconds. Ruff `0.12.7` reported no findings, strict mypy `1.17.1` reported no
issues across `31` boundary files, and the regenerated production archive
passed package-isolation validation.

Live certification uses pinned Base Factorio `2.0.77`. Each headless workflow
retains its save, logs, plan, execution state, and result under `artifacts/` so
the first failure can be diagnosed without speculative reruns.

## Certification Evidence

The compact science slices were certified on 2026-08-02 from commit
`4732e95`:

| Gate | Result | Actions | Measured rates | Recovery |
| --- | --- | ---: | --- | --- |
| Red science | Passed | 599 | 60.00 science/min; 60.00 gears/min | Service restart and save reload |
| Logistic science | Passed | 887 | 60.64 science/min; 89.94 gears/min; 179.87 cable/min; 59.61 circuits/min; 60.64 belts/min; 60.13 inserters/min | Service restart and save reload |
| Mixed electric engines | Passed | 1,057 | 5.88 electric engines/min; all five intermediate targets verified | Service restart and save reload |

All compact production runs used two physical workers, exact construction-material accounting,
matching revision and approval hashes, idempotent completed-package replay,
and produced zero duplicate entities. The machine-readable results are in
`artifacts/headless-red-60spm/result.json` and
`artifacts/headless-logistic-60spm/result.json`. The mixed run used a registered
lubricant source, isolated fluid routing, and retained its result at
`artifacts/headless-generic-production/result.json`.

The fresh-world bootstrap was certified from a newly generated seed `424242`
world with only the live Freeplay inventory. It used no fixture world mutation,
performed physical survey, mining, crafting, and construction, activated two
workers, survived a service restart and save reload, and completed with two
steam engines, `76.24%` power reserve, and zero unpowered consumers. It measured
`75.0` iron plates/min, `38.0` copper plates/min, `59.79` iron ore/min, `30.39`
copper ore/min, `29.90` coal/min, and `29.90` stone/min. The resumable evidence
is under
`artifacts/headless-fresh-campaign/20260802T105113Z-7f71a4e0/`.

The unlocked-technology north-deposit rail workflow was certified on
2026-08-02. It committed all `2,853` actions through two physical workers
(`1,577` and `1,276` actions), retained exact material accounting and matching
hashes, and produced zero duplicate entities. Dedicated services completed two
deliveries each at `896.39` copper ore/min and `789.76` iron ore/min against a
`720` ore/min minimum. The execution survived both a Python service restart and
a Factorio save reload. Its machine-readable result is
`artifacts/headless-rail-outpost-unlocked/result.json`.

The locked-technology variant also passed. Its deterministic research closure
was `engine`, `railway`, and `automated-rail-transportation`; completing that
typed plan changed the live capability fingerprint before any rail plan was
compiled. The resulting two-service build again completed with exact accounting
and zero duplicates. Evidence is in
`artifacts/headless-rail-outpost-locked/result.json`.

Basic fluid chemistry was certified with all `565` typed actions covered once
by two work packages. Both physical workers contributed, service restart and
save reload recovery passed, accounting was exact, and no duplicates were
created. The measured outputs were `179.88` plastic bars/min and `59.96`
sulfur/min. Evidence is in
`artifacts/headless-fluid-chemistry/result.json`.

Advanced oil components were certified with `1,054` typed actions and two
physical workers contributing `526` and `528` commits. The execution survived
both service restart and save reload, retained exact material accounting and
matching hashes, and created zero duplicates. It measured `13.49` electric
engine units/min and `86.94` solid fuel/min. Port-aware belt tunnels and compact
underground pipe runs reduced the fluid package from `533` surface pipes and
`314` supply batches in the diagnosed failure to `362` surface pipes, `44`
pipe-to-ground entities, and `5` supply batches. Evidence is in
`artifacts/headless-advanced-oil/result.json`.

Sulfuric electronics was certified with `1,393` typed actions and two physical
workers contributing `731` and `662` commits. The execution survived both
service restart and save reload, retained exact material accounting and
matching hashes, and created zero duplicates. It measured `14.99` batteries/min
and `13.49` processing units/min. This gate also proved that fluid ports are
resolved from the compiled machine rotation: the sulfur cell uses an east-facing
chemical plant and its water and petroleum manifolds remained isolated and
productive. Evidence is in
`artifacts/headless-sulfuric-electronics/result.json`.

Rocket propellant was certified with `1,182` typed actions and two physical
workers contributing `613` and `569` commits. The execution survived both
service restart and save reload, retained exact material accounting and
matching hashes, and created zero duplicates. Its balanced advanced-oil graph
consumed all three refinery fractions and measured `12.02` rocket fuel/min
against the approved `9.0` minimum. Evidence is in
`artifacts/headless-rocket-fuel/result.json`.

Rocket construction was certified with `401` typed actions and two physical
workers contributing `219` and `182` commits. The execution survived a service
restart and a save reload while the silo was charging, retained exact material
accounting and matching hashes, created zero duplicates, and replayed completed
packages without mutation. The approved silo completed all `50` Base 2.0 rocket
parts and held an assembled rocket. Evidence is in
`artifacts/headless-rocket-construction/result.json`.

The approval-bound launch mutation was certified independently against a live,
force-owned silo. One physical worker committed exactly one typed launch action,
the force launch statistic increased by one, service restart and save reload
both passed, and replaying the completed package did not launch another rocket.
Evidence is in `artifacts/headless-rocket-launch/result.json`.

The composed rocket endgame was then certified under one unchanged mission
grant. Silo construction completed and verified first; Factorio advanced the
authoritative mission to a newly compiled launch revision; the approved launch
completed; and the mission reached `complete` with the same envelope hash.
Both stage results retained their independent immutable revision hashes and
idempotent replay checks. Evidence is in
`artifacts/headless-rocket-endgame/result.json`.

The Base 1.0 compatibility campaign passed its 2.0 staging gate on pinned Base
`2.0.77`. The live catalog matched profile hash
`d6a824b1f237247d46f35186fa9076842a0776814040750c1bd8b2c967412f08`,
auto-selected the certified `hybrid-rail` architecture, initialized the linked
civilian and military missions, and retained the explicit prohibition on
`instant_complete` and `instant_verify`. This certifies catalog, architecture,
grant, and mission composition contracts; it does not claim that all 190 stock
targets have been physically manufactured. Evidence is in
`artifacts/headless-legacy-campaign/result.json`.

Water-fed assembly was certified by constructing concrete from registered iron
ore and stone brick plus a live offshore water connection. Factorio accepted
all `359` typed actions, both physical workers contributed `211` and `148`
commits, restart and save reload recovery passed, accounting was exact, and no
duplicates were created. The measured output was `90.0` concrete/min. This gate
also bounds reusable surface-zone selection and fluid-port egress in shared
domain services. Evidence is in `artifacts/headless-concrete/result.json`.

The adverse execution suite passed with all fixture mutation confined to the
test-helper mod. Overlapping plans queued without sharing reservations or
workers; a post-approval obstruction blocked before material withdrawal; a
full worker inventory left depot stock byte-for-byte unchanged; and cancelling
after eight committed builds released assignments and reservations while
retaining constructed entities. Evidence is in
`artifacts/headless-extended/result.json`.

Physical fish gathering was certified from a bounded live shoreline survey. A
worker built the approved buffer, walked to a close gathering position, moved
the fish into that buffer, and registered the resulting `raw-fish` endpoint.
The action-specific reach radius is included in the persisted approach key, so
restart recovery cannot reuse an incompatible construction-distance approach.
The completed plan retained its immutable revision hash and passed clean-log
and idempotent recovery checks. Evidence is in
`artifacts/headless-fish-gathering/result.json`.
