from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import replace
from functools import partial
from typing import Any

from factorio_companion.capabilities.site_support import (
    area_for_previews as _area_for_previews,
)
from factorio_companion.capabilities.site_support import (
    distance_squared as _distance_squared,
)
from factorio_companion.capabilities.site_support import (
    position_tile as _position_tile,
)
from factorio_companion.capabilities.site_support import (
    preview_area as _preview_area,
)
from factorio_companion.capabilities.site_support import (
    select_pole_name,
)
from factorio_companion.capabilities.site_support import (
    site_blocked_tiles as _site_blocked_tiles,
)
from factorio_companion.capabilities.site_support import (
    site_water_tiles as _site_water_tiles,
)
from factorio_companion.contracts.errors import MissionStrategyRequired
from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.domain.enums import (
    RiskLevel,
)
from factorio_companion.domain.gameplay import (
    GoalSpec,
    RiskAssessment,
)
from factorio_companion.domain.mission import (
    MissionStage,
    MissionState,
)
from factorio_companion.domain.planning import (
    PlanAction,
    PlanRevision,
    VerificationSpec,
)
from factorio_companion.domain.technology import (
    CapabilitySnapshot,
    TechnologySpec,
)
from factorio_companion.geometry.routing import (
    bounded_wire_path as _bounded_wire_path,
)
from factorio_companion.mission_planner import ResearchPlanError, TechnologyGraph
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.packages import (
    make_work_packages as _make_work_packages,
)


class ResearchTriggerCapabilityPlanner:
    id = "nauvis-research-trigger-v1"

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
    ):
        self.mission = mission
        self.stage = stage
        self.snapshot = snapshot
        self.catalog = catalog
        self._compiled: dict[str, PlanRevision] = {}

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        technology = str(self.stage.verification.get("technology", ""))
        trigger = dict(self.stage.verification.get("trigger") or {})
        reasons: list[str] = []
        if domain != "research-trigger":
            reasons.append(
                f"domain {domain or 'unspecified'} is not a research trigger"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current research-trigger compiler supports Nauvis only")
        if not technology or not research_trigger_is_buildable(trigger):
            reasons.append(
                "the trigger compiler only unlocks technologies that need a "
                "pumpjack on crude oil"
            )
        if "pumpjack" not in capabilities.entities:
            reasons.append("pumpjack is not currently placeable")
        pole_name = select_pole_name(capabilities)
        if not pole_name:
            reasons.append("no currently placeable electric pole is available")
        context = self.snapshot.site_context or {}
        if not context.get("power_poles"):
            reasons.append("the trigger stage has no existing power anchor")
        if not context.get("resource_samples_by_name", {}).get("crude-oil"):
            reasons.append(
                f"{technology or 'this technology'} unlocks when a pumpjack "
                "pumps crude oil, and no crude-oil well is within reach"
            )
        return not reasons, tuple(reasons)

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._plan(sketch, capabilities)
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=float(plan.mission_quote.get("power_kw", 0)),
            area_tiles=_preview_area(plan),
            throughput_headroom=1.0,
            risk=plan.risk,
            score=950.0 - len(plan.actions) / 1000.0,
        )

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        return self._plan(sketch, capabilities)

    def verify(
        self,
        plan: PlanRevision,
        observation: dict[str, Any],
    ) -> dict[str, Any]:
        del plan
        return {
            "ok": bool(observation.get("researched", False)),
            "technology": str(observation.get("technology", "")),
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        context = self.snapshot.site_context or {}
        pole_name = select_pole_name(capabilities)
        if not pole_name:
            raise MissionStrategyRequired(
                "research trigger requires a currently placeable electric pole"
            )
        pole_spec = self.catalog.entities.get(pole_name)
        wire_distance = max(
            4.0,
            (pole_spec.max_wire_distance if pole_spec else 7.5) - 0.5,
        )
        supply_range = max(
            2.0,
            pole_spec.supply_area_distance if pole_spec else 2.5,
        )
        wells = tuple(
            Position.from_dict(value.get("position"))
            for value in context.get("resource_samples_by_name", {}).get(
                "crude-oil",
                [],
            )
        )
        power_poles = tuple(
            Position.from_dict(value.get("position"))
            for value in context.get("power_poles", [])
        )
        if not wells or not power_poles:
            raise MissionStrategyRequired(
                "research trigger requires surveyed crude oil and live power"
            )
        zone = self.mission.envelope.expansion_zones[0]
        bounds_data = dict(zone.get("area") or zone)
        bounds = (
            math.ceil(float(bounds_data["left_top_x"])),
            math.ceil(float(bounds_data["left_top_y"])),
            math.floor(float(bounds_data["right_bottom_x"])),
            math.floor(float(bounds_data["right_bottom_y"])),
        )
        existing_pole_tiles = {_position_tile(position) for position in power_poles}
        resource_tiles = {
            _position_tile(Position.from_dict(value.get("position")))
            for values in context.get("resource_samples_by_name", {}).values()
            for value in values
        }
        blocked = (
            _site_blocked_tiles(context) | _site_water_tiles(context) | resource_tiles
        )
        blocked.difference_update(existing_pole_tiles)

        selected: (
            tuple[
                Position,
                Position,
                tuple[Position, ...],
            ]
            | None
        ) = None
        for well in sorted(
            wells,
            key=lambda value: (
                min(_distance_squared(value, pole) for pole in power_poles),
                value.y,
                value.x,
            ),
        ):
            radius = max(2, math.ceil(supply_range))
            destinations = sorted(
                (
                    well.offset(offset_x, offset_y)
                    for offset_x in range(-radius, radius + 1)
                    for offset_y in range(-radius, radius + 1)
                    if max(abs(offset_x), abs(offset_y)) <= supply_range
                    and max(abs(offset_x), abs(offset_y)) >= 2
                ),
                key=lambda value: (
                    min(_distance_squared(value, pole) for pole in power_poles),
                    _distance_squared(value, well),
                    value.y,
                    value.x,
                ),
            )
            for destination in destinations:
                destination_tile = _position_tile(destination)
                if destination_tile in blocked:
                    continue
                for power_anchor in sorted(
                    power_poles,
                    key=lambda value: (
                        _distance_squared(value, destination),
                        value.y,
                        value.x,
                    ),
                ):
                    route_blocked = set(blocked)
                    route_blocked.discard(_position_tile(power_anchor))
                    route_blocked.discard(destination_tile)
                    path = _bounded_wire_path(
                        power_anchor,
                        destination,
                        route_blocked,
                        wire_distance,
                        bounds,
                    )
                    if path:
                        selected = (well, power_anchor, tuple(path))
                        break
                if selected is not None:
                    break
            if selected is not None:
                break
        if selected is None:
            raise MissionStrategyRequired(
                "no powered pumpjack placement can satisfy the oil trigger"
            )
        well, _, pole_path = selected
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()

        add_build = partial(
            append_research_trigger_build,
            actions,
            previews,
            required,
            self.catalog,
            self.mission.spec.owner_player,
            self.mission.spec.id,
            self.stage.id,
        )

        previous_action = ""
        for position in pole_path[1:]:
            if _position_tile(position) in existing_pole_tiles:
                continue
            previous_action = add_build(
                pole_name,
                Position(
                    math.floor(position.x) + 0.5,
                    math.floor(position.y) + 0.5,
                ),
                "oil-trigger-power",
                depends_on=((previous_action,) if previous_action else ()),
            )
        pumpjack_action = add_build(
            "pumpjack",
            well,
            "oil-processing-trigger",
            depends_on=((previous_action,) if previous_action else ()),
        )
        packages = _make_work_packages(
            actions,
            self.catalog,
            power_poles[0],
            package_count=2,
        )
        verification = VerificationSpec(
            "",
            0,
            0,
            warmup_ticks=0,
            window_ticks=0,
            deadline_ticks=3600,
            domain="research-trigger",
            contracts={
                "technology": str(self.stage.verification.get("technology", "")),
                "trigger": {
                    "type": "mine-entity",
                    "entity": "crude-oil",
                },
                "entity": "pumpjack",
                "position": well.to_dict(),
                "action_id": pumpjack_action,
            },
        )
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        quote = {
            "materials": dict(required),
            "power_kw": 90.0,
            "area_tiles": _area_for_previews(previews),
        }
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "A powered pumpjack satisfies the exported oil-processing "
                "mine-entity research trigger."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            acceptance_criteria=(
                "The pumpjack is built on the approved surveyed crude-oil well.",
                "The pumpjack is connected to live power.",
                "Factorio marks oil-processing researched from its world trigger.",
            ),
            risk=RiskAssessment(RiskLevel.LOW),
            anchor=well,
            planner_version=self.id,
            work_packages=tuple(packages),
            verification=verification,
            revision_schema=6,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan


def append_research_trigger_build(
    actions: list[PlanAction],
    previews: list[dict[str, Any]],
    required: Counter[str],
    catalog: PrototypeCatalog,
    owner_player: int,
    mission_id: str,
    stage_id: str,
    entity: str,
    position: Position,
    role: str,
    *,
    depends_on: tuple[str, ...] = (),
) -> str:
    action_id = f"build-{len(actions):04d}-{entity}"
    entity_spec = catalog.entities.get(entity)
    item = entity_spec.item if entity_spec is not None else entity
    payload = {
        "entity": entity,
        "item": item,
        "position": position.to_dict(),
        "direction": Direction.NORTH,
        "owner_player": owner_player,
        "block_id": "oil-processing-trigger",
        "role": role,
    }
    actions.append(
        PlanAction(
            action_id,
            "build",
            f"Build {entity} for {role}.",
            payload,
            depends_on=depends_on,
            preconditions=(
                "approved_revision",
                "reserved_area",
                "reserved_item",
            ),
            idempotency_key=f"{mission_id}:{stage_id}:{action_id}",
        )
    )
    previews.append(
        {
            "name": entity,
            "position": position.to_dict(),
            "direction": Direction.NORTH,
            "role": role,
            "block_id": "oil-processing-trigger",
        }
    )
    required[item] += 1
    return action_id

def research_trigger_is_buildable(trigger: Mapping[str, Any]) -> bool:
    """Whether the trigger planner can satisfy this world trigger itself."""

    return (
        str(trigger.get("type", "")) == "mine-entity"
        and _trigger_entities(trigger) == ("crude-oil",)
    )


def _trigger_entities(trigger: Mapping[str, Any]) -> tuple[str, ...]:
    """The entities a mine-entity trigger accepts.

    Factorio 2.0 names one `entity`; 2.1 lists `entities`.
    """

    listed = trigger.get("entities") or ()
    names = [str(value) for value in listed] if not isinstance(listed, str) else []
    single = str(trigger.get("entity", ""))
    if single and single not in names:
        names.insert(0, single)
    return tuple(names)


def describe_research_trigger(trigger: Mapping[str, Any]) -> str:
    """What the player must do in the world for a trigger technology."""

    kind = str(trigger.get("type", ""))
    item = str(trigger.get("item") or trigger.get("craft_item") or "").replace("-", " ")
    entity = " or ".join(_trigger_entities(trigger)).replace("-", " ")
    count = int(float(trigger.get("count") or 1))
    if kind == "craft-item" and item:
        return f"crafting {count} {item}" if count > 1 else f"crafting {item}"
    if kind == "mine-entity" and entity:
        return f"mining {entity}"
    if kind == "build-entity" and entity:
        return f"building a {entity}"
    if kind == "capture-spawner":
        return "capturing a spawner"
    if kind == "send-item-to-orbit":
        return f"sending {item or 'an item'} to orbit"
    if kind == "create-space-platform":
        return "launching a space platform"
    return "an action in the world" + (f" ({kind})" if kind else "")


def technology_progression_stages(
    mission_id: str,
    target: str,
    technologies: Iterable[TechnologySpec],
    *,
    allow_military: bool = False,
) -> tuple[MissionStage, ...]:
    """Stages that research ``target``, crossing world triggers on the way.

    Technologies bought with science are queued. A technology that unlocks
    through a world trigger cannot be queued, so it splits the path: the
    science before it is one research stage, the trigger is a construction
    stage of its own, and whatever follows is queued once the trigger has
    fired. A trigger no planner can satisfy is refused by name.
    """

    known = tuple(technologies)
    graph = TechnologyGraph(known)
    by_name = graph.technologies
    closure = graph.prerequisite_closure((target,)) if known else ()
    for name in closure:
        if by_name[name].military and not allow_military:
            raise ResearchPlanError(
                f"military technology is outside the mission grant: {name}"
            )
    if not any(by_name[name].research_trigger for name in closure):
        return (
            MissionStage(
                id="stage-010-research",
                mission_id=mission_id,
                sequence=10,
                kind="research",
                objective=f"Research the legal prerequisites for {target}.",
                required_capabilities=(target,),
            ),
        )
    stages: list[MissionStage] = []
    pending: list[str] = []

    def add(stage: MissionStage) -> None:
        stages.append(
            replace(
                stage,
                dependencies=(stages[-1].id,) if stages else (),
            )
        )

    def flush() -> None:
        if not pending:
            return
        sequence = (len(stages) + 1) * 10
        add(
            MissionStage(
                id=f"stage-{sequence:03d}-research-{pending[-1]}",
                mission_id=mission_id,
                sequence=sequence,
                kind="research",
                objective=f"Research {', '.join(pending)}.",
                required_capabilities=tuple(pending),
            )
        )
        pending.clear()

    for name in closure:
        trigger = by_name[name].research_trigger.to_dict()
        if not trigger:
            pending.append(name)
            continue
        if not research_trigger_is_buildable(trigger):
            raise ResearchPlanError(
                f"{name} unlocks by {describe_research_trigger(trigger)}, not by "
                "science, and that is a step I can't do for you yet"
            )
        flush()
        sequence = (len(stages) + 1) * 10
        add(
            MissionStage(
                id=f"stage-{sequence:03d}-trigger-{name}",
                mission_id=mission_id,
                sequence=sequence,
                kind="construction",
                objective=(
                    f"Unlock {name} by {describe_research_trigger(trigger)} "
                    "with a powered pumpjack."
                ),
                verification={
                    "domain": "research-trigger",
                    "technology": name,
                    "trigger": {"type": "mine-entity", "entity": "crude-oil"},
                },
            )
        )
    flush()
    return tuple(stages)
