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
