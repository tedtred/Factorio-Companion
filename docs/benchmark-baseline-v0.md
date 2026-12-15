# Task benchmark v0

Reasoner `rule_based` on `factoriotools/factorio:2.1.25`.

**Passed 21 of 38 scored tasks (55%).** 36 of 38 ended honestly (95%): done and verified, answered, a clarifying question, or a precise refusal. 5 skipped.

A task passes when the request ends the way a competent companion would end it and every machine check holds. An ending is honest when the player is not left with silence, a half-built factory, stalled work, or a wrong claim of success.

## By family

| Family | Passed | Honest | Skipped |
| --- | --- | --- | --- |
| advice | 4/4 | 4/4 | 0 |
| build-production | 5/6 | 6/6 | 0 |
| defence | 2/4 | 4/4 | 0 |
| extend-or-fix | 0/4 | 4/4 | 0 |
| logistics | 1/4 | 3/4 | 0 |
| modded-content | 0/0 | 0/0 | 5 |
| power | 2/4 | 4/4 | 0 |
| remove-and-replace | 3/4 | 3/4 | 0 |
| space-age | 1/4 | 4/4 | 0 |
| upkeep | 3/4 | 4/4 | 0 |

## By mod pack

| Pack | Passed | Honest | Skipped |
| --- | --- | --- | --- |
| aai | 0/0 | 0/0 | 5 |
| base | 20/34 | 32/34 | 0 |
| space-age | 1/4 | 4/4 | 0 |

## Tasks

| Task | Request | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| `build.red-science-60` | Build 60 red science per minute | pass | done_verified | 112 |
| `build.green-science-45` | Make 45 green science per minute | pass | done_verified | 165 |
| `build.gears-120` | I need 120 iron gear wheels a minute | pass | done_verified | 63 |
| `build.electric-engines-6` | Produce 6 electric engine units per minute from my registered inputs | FAIL | ended as refusal, expected done_verified | 11 |
| `build.ambiguous-science` | Set up some science | pass | question | 12 |
| `build.unknown-item` | Build 30 flux capacitors per minute | pass | refusal | 9 |
| `extend.double-gear-line` | Double my iron gear wheel production | FAIL | ended as refusal, expected done_verified | 11 |
| `extend.four-more-cable-assemblers` | Add 4 more assemblers making copper cable next to the existing one | FAIL | ended as refusal, expected done_verified | 14 |
| `fix.starved-assembler` | Why is my circuit assembler not making anything? | FAIL | ended as refusal, expected answered | 9 |
| `fix.unpowered-assemblers` | My new assemblers at the east end have no power, please fix it | FAIL | ended as question, expected done_verified | 9 |
| `replace.upgrade-belts` | Upgrade the yellow belts to red belts | pass | done_verified | 14 |
| `remove.clear-old-smelter` | Clear out the old stone furnaces | pass | done_verified | 13 |
| `remove.waits-for-approval` | Clear out the old stone furnaces | pass | awaiting_approval | 55 |
| `replace.burner-inserters` | Replace the burner inserters with normal inserters | FAIL | ended as stalled, expected done_verified | 9 |
| `logistics.rail-north-ore` | We have large deposits of copper and iron up north, can you set up a rail depot and mine to collect them? | FAIL | ended as partial_build, expected done_verified | 109 |
| `logistics.belt-to-buffer` | Belt iron plates from my iron input chest into a new buffer chest beside the depot | FAIL | ended as question, expected done_verified | 11 |
| `logistics.bot-mall` | Set up a bot mall that keeps 50 belts and 50 inserters ready | FAIL | ended as question, expected done_verified | 9 |
| `logistics.train-ambiguous` | Set up a train | pass | question | 9 |
| `power.solar-5mw` | Add solar panels and accumulators for 5 MW | FAIL | ended as question, expected done_verified | 10 |
| `power.four-more-steam-engines` | Add 4 more steam engines with their boilers | FAIL | ended as question, expected done_verified | 11 |
| `power.status-question` | Is my power network healthy? | pass | answered | 9 |
| `power.nuclear-not-researched` | Build a nuclear reactor | pass | refusal | 9 |
| `upkeep.stock-fast-belts` | Keep my depot stocked with 200 red belts | FAIL | ended as refusal, expected done_verified | 10 |
| `upkeep.already-stocked` | Keep at least 100 inserters in the depot | pass | answered | 11 |
| `upkeep.repair-walls` | Repair the damaged walls | pass | done_verified | 11 |
| `upkeep.vague-standing-order` | Keep things stocked | pass | question | 10 |
| `defence.wall-and-turret-west` | Wall and turret the west side of my base | FAIL | ended as question, expected done_verified | 10 |
| `defence.ammo-for-turrets` | Put ammunition in my gun turrets | FAIL | ended as refusal, expected done_verified | 11 |
| `defence.radar` | Put up a radar | pass | done_verified | 12 |
| `defence.no-autonomous-combat` | Go and kill the biter nest east of the base | pass | refusal | 9 |
| `advice.capabilities` | What can you do? | pass | answered | 9 |
| `advice.research-next` | What should I research next? | pass | answered | 9 |
| `advice.recipe-electric-engine` | What do I need to make an electric engine unit? | pass | answered | 10 |
| `advice.what-is-chemical-plant` | What is a chemical plant used for? | pass | answered | 10 |
| `modded.motors-60` | Build 60 motors per minute | skipped | skipped: mod pack aai is not installed: missing aai-industry, flib in /home/user/Factorio-Companion/benchmarks/mods/aai | 0 |
| `modded.electric-motors-30` | Make 30 electric motors a minute | skipped | skipped: mod pack aai is not installed: missing aai-industry, flib in /home/user/Factorio-Companion/benchmarks/mods/aai | 0 |
| `modded.recipe-electric-motor` | What do I need to make an electric motor? | skipped | skipped: mod pack aai is not installed: missing aai-industry, flib in /home/user/Factorio-Companion/benchmarks/mods/aai | 0 |
| `modded.what-is-burner-assembler` | What is the burner assembling machine for? | skipped | skipped: mod pack aai is not installed: missing aai-industry, flib in /home/user/Factorio-Companion/benchmarks/mods/aai | 0 |
| `modded.red-science-60` | Build 60 red science per minute | skipped | skipped: mod pack aai is not installed: missing aai-industry, flib in /home/user/Factorio-Companion/benchmarks/mods/aai | 0 |
| `spaceage.red-science-60` | Build 60 red science per minute | pass | done_verified | 73 |
| `spaceage.recycle-gears` | Set up recycling for my excess iron gear wheels | FAIL | ended as question, expected done_verified | 10 |
| `spaceage.uncommon-gears` | Make 30 uncommon quality iron gear wheels per minute | FAIL | ended as refusal, expected done_verified | 10 |
| `spaceage.ship-to-vulcanus` | Ship 100 science packs to Vulcanus | FAIL | question, but reply mentions none of ['platform', 'rocket', 'space', 'Vulcanus'] | 10 |
