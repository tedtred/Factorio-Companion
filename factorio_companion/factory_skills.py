from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .models import BridgeEvent, Position, WorldSnapshot
from .tasks import CompanionTask, StepType, TaskStatus, TaskStep


@dataclass(frozen=True)
class SkillSpec:
    name: str
    title: str
    aliases: tuple[str, ...]
    acceptance_criteria: tuple[str, ...]


SKILLS: dict[str, SkillSpec] = {
    "fix_power": SkillSpec(
        "fix_power",
        "Fix power",
        ("power", "electric", "steam", "brownout"),
        ("At least one steam engine exists near the worker area.", "Power build steps are complete."),
    ),
    "expand_smelting": SkillSpec(
        "expand_smelting",
        "Expand smelting",
        ("smelting", "iron", "copper", "steel", "furnace"),
        ("A starter smelting lane has been built.",),
    ),
    "start_red_science": SkillSpec(
        "start_red_science",
        "Start red science",
        ("red science", "automation science"),
        ("Automation science assemblers and labs are built.",),
    ),
    "start_green_science": SkillSpec(
        "start_green_science",
        "Start green science",
        ("green science", "logistic science"),
        ("Logistic science assemblers and lab feed are built.",),
    ),
    "defend_base": SkillSpec(
        "defend_base",
        "Defend base",
        ("defend", "defense", "turret", "wall", "biters"),
        ("Defensive walls, turrets, and ammo feed are built.",),
    ),
    "progress_to_blue_science": SkillSpec(
        "progress_to_blue_science",
        "Progress to blue science",
        ("blue science", "chemical science", "oil", "progress"),
        ("Oil processing scaffold is built.", "Chemical science assemblers are built.",),
    ),
}


def choose_skill(text: str) -> str:
    normalized = text.lower()
    for skill, spec in SKILLS.items():
        if any(alias in normalized for alias in spec.aliases):
            return skill
    if "red" in normalized:
        return "start_red_science"
    if "green" in normalized:
        return "start_green_science"
    if "blue" in normalized or "start" in normalized or "bootstrap" in normalized:
        return "progress_to_blue_science"
    return "fix_power"


def create_factory_task(skill: str, event: BridgeEvent, snapshot: WorldSnapshot, title: str | None = None) -> CompanionTask:
    player = snapshot.player_for_event(event)
    if player is None:
        raise ValueError("cannot create a task without a player snapshot")

    spec = SKILLS.get(skill, SKILLS["fix_power"])
    anchor = _snap_to_grid(player.position.offset(12, 0), 2)
    steps = _steps_for_skill(spec.name, anchor)
    required_items = _required_items(steps)
    task_id = f"fc-task-{event.id}"

    task = CompanionTask(
        id=task_id,
        title=title or spec.title,
        skill=spec.name,
        goal=str(event.payload.get("text", spec.title)),
        force=player.force,
        surface=player.surface,
        target_player=player.index,
        status=TaskStatus.DRAFTED,
        steps=steps,
        current_step=0,
        created_event_id=event.id,
        acceptance_criteria=list(spec.acceptance_criteria),
        required_items=required_items,
        conversation=[
            {"role": "user", "content": str(event.payload.get("text", ""))},
            {"role": "assistant", "content": f"I drafted {spec.title} as a goal-level task."},
        ],
        anchor=anchor,
    )
    task.mark_awaiting_approval()
    return task


def _steps_for_skill(skill: str, anchor: Position) -> list[TaskStep]:
    if skill == "fix_power":
        return _task_preamble("power") + _power_steps(anchor) + [_verify("power", "Confirm the new steam power block exists.")]
    if skill == "expand_smelting":
        return _task_preamble("smelting") + _smelting_steps(anchor) + [_verify("smelting", "Confirm the smelting lane exists.")]
    if skill == "start_red_science":
        return _task_preamble("red science") + _red_science_steps(anchor) + [_verify("red_science", "Confirm red science build exists.")]
    if skill == "start_green_science":
        return (
            _task_preamble("green science")
            + _red_science_steps(anchor)
            + _green_science_steps(anchor.offset(0, 16))
            + [_verify("green_science", "Confirm green science build exists.")]
        )
    if skill == "defend_base":
        return _task_preamble("defense") + _defense_steps(anchor) + [_verify("defense", "Confirm defensive line exists.")]
    return (
        _task_preamble("blue science")
        + _power_steps(anchor)
        + _smelting_steps(anchor.offset(0, 18))
        + _red_science_steps(anchor.offset(24, 0))
        + _green_science_steps(anchor.offset(24, 16))
        + _oil_steps(anchor.offset(48, 0))
        + _blue_science_steps(anchor.offset(48, 24))
        + [_verify("blue_science", "Confirm blue science milestone scaffold exists.")]
    )


def _task_preamble(goal: str) -> list[TaskStep]:
    return [
        TaskStep(
            id=f"{goal}-inspect",
            type=StepType.INSPECT,
            description=f"Inspect current factory state for {goal}.",
            action={"goal": goal},
        ),
        TaskStep(
            id=f"{goal}-reserve-materials",
            type=StepType.RESERVE_MATERIALS,
            description=f"Reserve supplied materials for {goal}.",
            action={"source": "supply_chests"},
        ),
    ]


def _power_steps(origin: Position) -> list[TaskStep]:
    builds = [
        ("offshore-pump", origin.offset(0, 0), 2),
        ("boiler", origin.offset(3, 0), 2),
        ("steam-engine", origin.offset(6, -1), 2),
        ("steam-engine", origin.offset(9, -1), 2),
        ("small-electric-pole", origin.offset(4, -2), 0),
        ("pipe", origin.offset(1, 0), 0),
        ("pipe", origin.offset(2, 0), 0),
    ]
    return _withdraw_for(builds) + _move_to(origin, "Move to the steam power build site.") + _build_steps("power", builds)


def _smelting_steps(origin: Position) -> list[TaskStep]:
    builds: list[tuple[str, Position, int]] = []
    for index in range(4):
        builds.append(("stone-furnace", origin.offset(index * 2, 0), 0))
        builds.append(("inserter", origin.offset(index * 2, -1), 4))
        builds.append(("inserter", origin.offset(index * 2, 1), 4))
    for index in range(10):
        builds.append(("transport-belt", origin.offset(index - 1, -2), 2))
        builds.append(("transport-belt", origin.offset(index - 1, 2), 2))
    return _withdraw_for(builds) + _move_to(origin, "Move to the smelting build site.") + _build_steps("smelting", builds)


def _red_science_steps(origin: Position) -> list[TaskStep]:
    builds = [
        ("assembling-machine-1", origin.offset(0, 0), 0),
        ("assembling-machine-1", origin.offset(4, 0), 0),
        ("lab", origin.offset(0, 6), 0),
        ("lab", origin.offset(3, 6), 0),
        ("transport-belt", origin.offset(0, 3), 2),
        ("transport-belt", origin.offset(1, 3), 2),
        ("transport-belt", origin.offset(2, 3), 2),
        ("inserter", origin.offset(0, 2), 4),
        ("inserter", origin.offset(4, 2), 4),
        ("small-electric-pole", origin.offset(2, 2), 0),
    ]
    return _withdraw_for(builds) + _move_to(origin, "Move to the red science build site.") + _build_steps("red-science", builds) + [
        _set_recipe("automation-science-pack", origin.offset(0, 0)),
        _set_recipe("automation-science-pack", origin.offset(4, 0)),
    ]


def _green_science_steps(origin: Position) -> list[TaskStep]:
    builds = [
        ("assembling-machine-1", origin.offset(0, 0), 0),
        ("assembling-machine-1", origin.offset(4, 0), 0),
        ("transport-belt", origin.offset(0, 3), 2),
        ("transport-belt", origin.offset(1, 3), 2),
        ("transport-belt", origin.offset(2, 3), 2),
        ("inserter", origin.offset(0, 2), 4),
        ("inserter", origin.offset(4, 2), 4),
        ("small-electric-pole", origin.offset(2, 2), 0),
    ]
    return _withdraw_for(builds) + _move_to(origin, "Move to the green science build site.") + _build_steps("green-science", builds) + [
        _set_recipe("logistic-science-pack", origin.offset(0, 0)),
        _set_recipe("logistic-science-pack", origin.offset(4, 0)),
    ]


def _oil_steps(origin: Position) -> list[TaskStep]:
    builds = [
        ("pumpjack", origin.offset(0, 0), 0),
        ("oil-refinery", origin.offset(7, 0), 2),
        ("chemical-plant", origin.offset(16, -3), 2),
        ("chemical-plant", origin.offset(16, 3), 2),
        ("pipe", origin.offset(3, 0), 0),
        ("pipe", origin.offset(4, 0), 0),
        ("pipe", origin.offset(5, 0), 0),
        ("small-electric-pole", origin.offset(5, -3), 0),
    ]
    return _withdraw_for(builds) + _move_to(origin, "Move to the oil build site.") + _build_steps("oil", builds) + [
        _set_recipe("advanced-oil-processing", origin.offset(7, 0)),
        _set_recipe("sulfur", origin.offset(16, -3)),
        _set_recipe("plastic-bar", origin.offset(16, 3)),
    ]


def _blue_science_steps(origin: Position) -> list[TaskStep]:
    builds = [
        ("assembling-machine-2", origin.offset(0, 0), 0),
        ("assembling-machine-2", origin.offset(4, 0), 0),
        ("transport-belt", origin.offset(0, 3), 2),
        ("transport-belt", origin.offset(1, 3), 2),
        ("transport-belt", origin.offset(2, 3), 2),
        ("inserter", origin.offset(0, 2), 4),
        ("inserter", origin.offset(4, 2), 4),
        ("small-electric-pole", origin.offset(2, 2), 0),
    ]
    return _withdraw_for(builds) + _move_to(origin, "Move to the blue science build site.") + _build_steps("blue-science", builds) + [
        _set_recipe("chemical-science-pack", origin.offset(0, 0)),
        _set_recipe("chemical-science-pack", origin.offset(4, 0)),
    ]


def _defense_steps(origin: Position) -> list[TaskStep]:
    builds: list[tuple[str, Position, int]] = []
    for index in range(8):
        builds.append(("wall", origin.offset(index, 0), 0))
    for index in range(3):
        builds.append(("gun-turret", origin.offset(index * 3 + 1, 3), 0))
        builds.append(("inserter", origin.offset(index * 3 + 1, 4), 0))
    for index in range(8):
        builds.append(("transport-belt", origin.offset(index, 5), 2))
    return _withdraw_for(builds) + _move_to(origin, "Move to the defensive build site.") + _build_steps("defense", builds)


def _withdraw_for(builds: list[tuple[str, Position, int]]) -> list[TaskStep]:
    items = Counter(name for name, _, _ in builds)
    return [
        TaskStep(
            id="withdraw-" + "-".join(sorted(items.keys()))[:40],
            type=StepType.WITHDRAW,
            description="Withdraw required items from companion supply chests.",
            action={"items": dict(items)},
        )
    ]


def _move_to(position: Position, description: str) -> list[TaskStep]:
    return [TaskStep(id=f"move-{int(position.x)}-{int(position.y)}", type=StepType.MOVE, description=description, action={"position": position.to_dict()})]


def _build_steps(prefix: str, builds: list[tuple[str, Position, int]]) -> list[TaskStep]:
    steps: list[TaskStep] = []
    for index, (name, position, direction) in enumerate(builds):
        steps.append(
            TaskStep(
                id=f"{prefix}-build-{index}",
                type=StepType.BUILD,
                description=f"Build {name}.",
                action={"entity": name, "item": name, "position": position.to_dict(), "direction": direction},
            )
        )
    return steps


def _set_recipe(recipe: str, position: Position) -> TaskStep:
    return TaskStep(
        id=f"recipe-{recipe}-{int(position.x)}-{int(position.y)}",
        type=StepType.SET_RECIPE,
        description=f"Set recipe {recipe}.",
        action={"recipe": recipe, "position": position.to_dict()},
    )


def _verify(goal: str, description: str) -> TaskStep:
    return TaskStep(id=f"verify-{goal}", type=StepType.VERIFY, description=description, action={"goal": goal})


def _required_items(steps: list[TaskStep]) -> dict[str, int]:
    items: Counter[str] = Counter()
    for step in steps:
        if step.type == StepType.BUILD:
            item = str(step.action.get("item", step.action.get("entity", "")))
            if item:
                items[item] += 1
    return dict(items)


def _snap_to_grid(position: Position, grid: int) -> Position:
    return Position(round(position.x / grid) * grid, round(position.y / grid) * grid)
