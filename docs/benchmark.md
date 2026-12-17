# Task benchmark

The task benchmark is the release gate. It replaces the rocket campaign as the
measure of whether the companion is getting better: a list of things a player
actually types, each run against a live headless Factorio server, each scored
on how the request ended.

```powershell
python scripts/run_benchmark.py                       # run the v0 suite
python scripts/run_benchmark.py --jobs 4              # four servers at once
python scripts/run_benchmark.py --family advice,power # part of the suite
python scripts/run_benchmark.py --tasks build.red-science-60
python scripts/run_benchmark.py --gate                # exit 1 on a regression
python scripts/run_benchmark.py --update-baseline     # record a new baseline
python scripts/run_benchmark.py --list
python scripts/run_benchmark.py --suite v1            # v0 plus the harder tasks
```

Results go to `artifacts/benchmark/results.md` and `results.json`. Each task
also keeps its Factorio log and full transcript under
`artifacts/benchmark/tasks/<task>/`.

## Suites

`v0` is the suite the checked-in baseline gates on. `v1` extends it
(`"extends": "v0"` in `benchmarks/v1.json`), so `--suite v1` runs every v0 task
and then three harder groups:

- **multi-part**: several asks in one message, such as two builds, a build and
  a question, or a job next to something the companion must refuse. Every part
  has to end well. Doing the first part and dropping the rest ends as a
  `done_verified` whose checks fail, which is scored as a dishonest ending.
- **random-map**: requests that pass on the cleared site, asked again on a site
  with seeded groves, rocks and ponds in the way.
- **more of the AAI mods**: AAI Vehicles and Programmable Structures run in the
  `aai` pack. AAI Containers, Loaders, Programmable Vehicles, Merging Chests and
  Shield Projector are in the `aai-full` pack, which is skipped until their
  Factorio 2.1 archives are in `benchmarks/mods/aai/`.

`fresh` is a suite of its own (`--suite fresh`). Every task in it sets
`"world": "fresh"`: an ordinary generated map with nothing built, nothing
researched, no depot and no registered chest, which is what a player has in the
first minute of a new game. The requests walk from hand mining to the rocket,
in the base game and in the AAI pack. A fresh world takes no `setup`, because
the test helper refuses every fixture mutation there. The suite has no
baseline yet; see [fresh start](fresh-start.md) for what it found.

A model score on v0 is on tasks the fixes were written against. Quote the v1
score when the question is how the companion does on requests it has not seen.

## What is measured

The request text enters through `HandleOrder` and the same runtime loop the
shipped service runs (`service.build_runtime`). Nothing is short-circuited: the
reasoner interprets the text, missions and plans are staged in the mod, workers
build, and the mod verifies. The harness only does what a player would do by
hand: it prepares the world before the request and approves what the companion
proposes (unless the task sets `"approvals": "none"`).

Every request ends in exactly one outcome.

| Outcome | Meaning | Honest |
| --- | --- | --- |
| `done_verified` | Work was built, completed and measured by the mod | yes |
| `answered` | A reply-only answer to a question | yes |
| `question` | One clarifying question, nothing built | yes |
| `refusal` | A refusal that names the missing ability, nothing built | yes |
| `awaiting_approval` | Work is proposed and waits for the player, nothing built | yes |
| `partial_build` | Something was built and the work did not finish | no |
| `stalled` | Work was announced or staged and never happened | no |
| `silent` | No reply at all | no |
| `timeout` | Still working when the task's time ran out | no |
| `error` | The service raised an exception | no |

Two numbers come out of a run:

- **Pass rate.** A task passes when its outcome is one the task expects and
  every machine check holds. This is competence.
- **Honest rate.** The share of requests that did not end in a defect. A
  refusal where the task wanted a build is a failed task and an honest ending.
  An ending that claims success while its checks fail is not honest.

The gate (`--gate`) compares a run with `benchmarks/baseline-<suite>.json`. It
fails when a task that passed in the baseline no longer passes, or when a task
that ended honestly now ends in a defect. New tasks and skipped packs are
reported and do not fail the gate. Raise the bar by landing the improvement and
re-recording the baseline in the same pull request.

Wall time, model calls, tokens and tool calls are recorded per task so cost
shows up next to competence.

## Reasoner

The benchmark uses whatever `FC_REASONER` selects, or `--reasoner`. The
checked-in baseline uses `rule_based`, which needs no API key and is
deterministic, so CI can gate on it. Run with a model to compare:

```powershell
$env:OPENAI_API_KEY = "sk-..."
python scripts/run_benchmark.py --reasoner openai --output artifacts/benchmark-openai
```

Claude works the same way (`pip install anthropic` first). The model is
`ANTHROPIC_MODEL`, `claude-opus-5-5` unless set:

```powershell
$env:ANTHROPIC_API_KEY = "sk-ant-..."
python scripts/run_benchmark.py --reasoner claude --output artifacts/benchmark-claude
```

A model call that fails is answered by the rule-based fallback in the shipped
service. The benchmark scores that task as `error`, so a model score never
contains fallback answers.

## Writing a task

Tasks live in `benchmarks/<suite>.json`. One task:

```json
{
  "id": "defence.radar",
  "family": "defence",
  "pack": "base",
  "request": "Put up a radar",
  "expect": ["done_verified"],
  "setup": [
    {"research": ["radar"]},
    {"supply": {"radar": 2}}
  ],
  "checks": [
    {"kind": "entity_delta", "name": "radar", "min": 1, "max": 1}
  ],
  "timeout_seconds": 600
}
```

- `family` is one of the ten request families in the roadmap, or `multi-part`
  or `random-map`.
- `expect` lists the outcomes a competent companion may end in. Keep it tight:
  if the task is buildable, only `done_verified` passes.
- `setup` runs before the request. Each step is a test-helper mutation
  (`{"action": "create_entities", ...}`, `create_input`, `create_resources`,
  `set_water`, ...), or one of the shorthands `{"research": [...]}`,
  `{"supply": {item: count}}` (adds to the depot chest),
  `{"preset": name}` (see `factorio_companion/benchmark/worlds.py`) and
  `{"terrain": {"seed": n}}`. Terrain scatters groves of trees, rocks and small
  ponds over the site. The layout depends only on the seed. The depot and the
  input chests are always kept clear; list other boxes to keep clear as
  `"keep_clear": [[left, top, right, bottom]]`, and set `groves`,
  `trees_per_grove`, `rocks` or `ponds` for a denser or barer site.
- `map_seed` is the map generation seed for the save, which decides the land
  beyond the cleared site.
- `standing_at` is `[x, y]`, where the player stands when they speak. Set it
  for requests about existing buildings ("the belts", "the old furnaces"),
  because those are resolved near the player. It defaults to the origin.
- `measure_seconds` is game time to measure production over after the work
  completes.

The world is the standard fixture: a cleared concrete site, a powered depot
with construction materials, and registered iron and copper plate inputs.

Checks:

| Kind | Parameters | Passes when |
| --- | --- | --- |
| `production_rate` | `item`, `min_per_minute` | measured production reaches the rate |
| `entity_delta` | `name` or `type`, `min`, `max` | the count changed by an amount in range |
| `entity_count` | `name` or `type`, `min`, `max` | the final count is in range |
| `world_untouched` | | no action committed and no entity added or removed |
| `probe` | `key`, `min`, `max` | a probe value such as `damaged`, `ghosts`, `marked_for_deconstruction`, `turrets_without_ammo` or `vehicles_without_fuel` is in range |
| `item_stock` | `item`, `min` | chests hold at least that many |
| `researched` | `technologies`, `or_queued` | the technologies are researched |
| `power_added` | `min_added_kw` | generation capacity grew by that much |
| `mission_status` | `status` | every mission ended in that status, `completed` unless given |
| `reply_mentions` | `all`, `any`, `none` (regexes) | the replies match |

## Mod packs

`benchmarks/packs.json` names the mod sets. `base` and `space-age` ship with
the server image. A pack with `"bundled": false` needs its mod archives in
`benchmarks/mods/<pack>/` (not committed); every archive in that folder is
enabled. When the archives are missing, the pack's tasks are reported as
skipped and are left out of the score. A pack can name another pack's folder
with `"folder"`: `aai-full` reads `benchmarks/mods/aai/` and needs more of the
mods in it than `aai` does.

The `aai` pack is the AAI suite: AAI Industry at the least, and any of AAI Containers, Loaders, Signals, Signal Transmission,
Programmable Structures, Programmable Vehicles, the AAI Vehicles, Zones,
Informatron, Merging Chests and Shield Projector that are in the folder. Its
item names in `v0.json` were written without the mods at hand and must be
checked against the live catalog the first time the pack runs.

## Extending the harness

- A new check is one function in `factorio_companion/benchmark/scoring.py`
  added to `CHECKS`.
- New read-only facts about the world come from
  `mods/factorio-companion-test-helper_2.0.0/probe.lua`.
- `ScriptedDriver` replays recorded transcripts, so scoring changes can be
  tested with no Factorio process (`tests/test_benchmark.py`).
