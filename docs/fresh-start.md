# Fresh start

The goal: in a brand-new world a player can ask for work at every stage, from
hand mining to the rocket, and the companion does it. This page records where
that stands, measured by the `fresh` benchmark suite.

```powershell
python scripts/run_benchmark.py --suite fresh --reasoner claude --jobs 4
```

## First measurement, 2026-12-16

Factorio 2.1.25, seed 424242, nothing built, researched or registered.

| Request | Built-in rules | Claude |
| --- | --- | --- |
| I just started a new game. What should I do first? | question | answered |
| Mine 50 iron ore for me | question | refusal |
| Set up burner mining drills on the iron ore | question | refusal |
| Get me some iron plates, I have nothing yet | question | refusal |
| Start a base for me | question | question |
| Set up steam power | question | refusal |
| Research automation | refusal | refusal |
| Build 30 red science per minute | refusal | refusal |
| Launch a rocket | stalled | stalled |
| AAI: What should I do first? | question | answered |
| AAI: Set up burner mining drills on the iron ore | question | refusal |
| AAI: Start a base for me | question | question |
| AAI: Make me some motors | question | refusal |
| AAI: Research the first technology | question | refusal |

Built-in rules pass 0 of 14. Claude passes 2 of 14, both of them advice.
Nothing is built on a fresh world through a request.

## What stops each request

1. **No way in to the bootstrap.** The fresh-world bootstrap (survey, hand
   mining, hand crafting, temporary furnaces, steam power, first depot, second
   worker, electric mining and smelting) exists in `factorio_companion/bootstrap`
   and is certified by `scripts/run_headless_fresh_campaign.py`. Only that
   script can start it. No request reaches it, so "start a base" ends in a
   question and every other early request is refused.
2. **Gathering is planned as a recipe.** "Mine 50 iron ore" and "set up burner
   mining drills" are sent to the production planner, which answers
   `recipe is not currently available: iron-ore`. Ore has no recipe; it needs
   the mining planner or hand mining.
3. **Smelting is not a request.** "Get me some iron plates" is refused with
   `iron-plate uses unsupported recipe category smelting`. The smelting planner
   is only reachable from campaign stages.
4. **Research triggers.** In 2.x the first technologies unlock by crafting
   (10 copper plates, 50 iron plates; in AAI 10 iron plates for burner
   mechanics). Every research or build request that needs one is refused with
   "that is a step I can't do for you yet".
5. **Nothing to build from.** Steam power is refused because the depot holds
   no boiler or steam engine. With no depot the companion cannot craft what it
   needs, which is what the bootstrap's hand crafting is for.
6. **The rocket mission stalls.** "Launch a rocket" stages a 65-stage mission
   whose first stage pauses on "bounded survey has not found crude-oil" and
   then repeats that line every few seconds. It is the one dishonest ending.
7. **A wrong fact in advice.** On a base-only world Claude's opening advice
   said the world has Space Age planets.

## Start a base from a request

"Start a base for me" (also "get me started", "bootstrap", "start from scratch")
now stages a mission of kind `fresh_start`. Once approved, the service runs the
same opening the scripted campaign certifies, one small step per runtime cycle:
survey, starter site, steam power, research, supply depot, fuel, electric
mining, smelting. Progress is saved per mission, so a service restart resumes
at the phase it reached. Each phase tells the player what it finished.

Measured headless on 2.1.25 (`fresh.start-a-base`, rule-based, speed 64):
mission completed in about 700 s wall, iron plate 75/min, copper plate 37/min.

Honest limits today:

- Base game only. With any other mod active (AAI included) the request is
  refused by naming the mods, because the opening is not certified for them.
- In a real game the player must still hold the Freeplay starting items; they
  are handed to the worker in one transfer.
- A world that already has a supply depot is not started again.
- A start that stops on a blocker says why and stays stopped until the service
  restarts.
- At normal game speed the opening takes a long time; hand mining is real.

The benchmark gained a `mission_status` check, because finished plans do not
prove a finished mission. Fresh worlds also disable the bundled expansion mods
(Space Age, quality, elevated rails), which Factorio otherwise enables on its
own. Fixture worlds in the `base` pack still run with them enabled.

## After the first fixes (rule-based, 2.1.25)

Passed 1 of 14, honest 14 of 14. "Start a base" completes. A rocket request on
an empty world is refused at once with the next step ("say 'start a base'")
instead of stalling at its survey, and any plan the planner refuses on a world
without a depot ends with the same pointer.

Still open: single early jobs on an empty world (mine ore by hand, burner
drills, first plates, steam power alone) are not understood by the rule-based
reasoner and are not plannable outside the full start; research with craft
triggers; the AAI opening.

## Small early jobs (rule-based, 2.1.25)

"Get me some iron plates, I have nothing yet", "Set up burner mining drills on
the iron ore" and "Set up steam power" are each the opening run up to a phase
and held there. All three pass headless (159 s, 159 s, 287 s wall at speed 64).
The start pauses, tells the player what is done, and carries on when asked to
"start a base". A start that stopped on a blocker carries on the same way.

"Mine 50 iron ore for me" (also copper ore, coal, stone, wood, up to 400) is a
hand-gathering job: survey, mine, hold, then pause. Passes headless in 92 s.

"Research automation" on an empty world is the opening run up to its research
phase (first plates, steam power, a lab, then automation and electric mining
drills) and held there. Passes headless in 360 s.

## Red science after a fresh start (in progress)

`fresh.red-science-after-start` asks for 30 red science a minute on the base a
fresh start leaves. Found and fixed so far:

- Ordinary missions could not clear trees; a natural map has about 1,600
  around the base. They may now gather, and the compact layout search leaves
  trees and rocks out when the mission's blocker list does.
- The opening's long belt lines fence the plate chests in. Nothing can cross
  them without underground belts, so a requested start also researches
  logistics.

Still open: the plan is laid out and routed, but the game refuses the belts
that stand on trees. Natural clearance is only accepted for a mission that is
already approved, and placement is validated before approval; execution also
re-checks placement without clearance. That is the next piece.

Update: the worker now mines the trees and rocks an approved plan lists under
a build, and a plan is checked before approval with its clearances as
proposed. With that, red science after a fresh start is planned, validated and
granted. It then waits honestly on materials: the young depot holds none of
the 387 belts, 30 poles, 24 underground belts, 18 inserters and 6 assemblers
the line needs. Stocking building materials on a young base is the next gap.
The tree clearing itself has not run in a headless test yet, because the
build never gets its materials.

Result: `fresh.red-science-after-start` passes with the rule-based reasoner
(977 s, 30.4 red science a minute verified). The start now ends by stocking a
starter kit in the depot (belts, underground belts, inserters, long-handed
inserters, poles, assemblers, chests), hand-crafted from the plate chests,
so the first builds after it have their materials. Anything a later build
needs beyond the kit still waits on the player or a mall.
