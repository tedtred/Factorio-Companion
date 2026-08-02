from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.domain.enums import (
    RiskLevel,
)
from factorio_companion.domain.mission import (
    MissionEnvelope,
    MissionState,
)
from factorio_companion.domain.planning import (
    PlanRevision,
)
from factorio_companion.domain.technology import (
    CapabilitySnapshot,
    ResearchPlan,
    TechnologySpec,
)


class MissionPlanningError(ValueError):
    pass


class ResearchPlanError(MissionPlanningError):
    pass


class SketchValidationError(MissionPlanningError):
    pass


class EnvelopeViolation(MissionPlanningError):
    pass


RISK_ORDER = {
    RiskLevel.LOW: 0,
    RiskLevel.MEDIUM: 1,
    RiskLevel.HIGH: 2,
    RiskLevel.CRITICAL: 3,
}

FORBIDDEN_SKETCH_KEYS = {
    "command",
    "console",
    "coordinate",
    "coordinates",
    "direction",
    "lua",
    "position",
    "rcon",
    "script",
    "x",
    "y",
}


class CapabilityPlanner(Protocol):
    id: str

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        ...

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        ...

    def compile(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        ...

    def verify(
        self,
        plan: PlanRevision,
        observation: dict[str, Any],
    ) -> dict[str, Any]:
        ...


@dataclass(frozen=True)
class EnvelopeCheck:
    allowed: bool
    violations: tuple[str, ...] = ()

    def require(self) -> None:
        if not self.allowed:
            raise EnvelopeViolation("; ".join(self.violations))


class TechnologyGraph:
    def __init__(self, technologies: Iterable[TechnologySpec]):
        self.technologies = {item.name: item for item in technologies}

    def prerequisite_closure(
        self,
        targets: Iterable[str],
        *,
        include_researched: bool = False,
    ) -> tuple[str, ...]:
        ordered: list[str] = []
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(name: str) -> None:
            if name in visited:
                return
            technology = self.technologies.get(name)
            if technology is None:
                raise ResearchPlanError(f"unknown technology: {name}")
            if technology.researched and not include_researched:
                visited.add(name)
                return
            if not technology.enabled:
                raise ResearchPlanError(f"technology is disabled: {name}")
            if name in visiting:
                raise ResearchPlanError(f"technology prerequisite cycle includes {name}")
            visiting.add(name)
            for prerequisite in sorted(technology.prerequisites):
                visit(prerequisite)
            visiting.remove(name)
            visited.add(name)
            if include_researched or not technology.researched:
                ordered.append(name)

        for target in sorted(set(str(value) for value in targets)):
            visit(target)
        return tuple(ordered)

    def make_research_plan(
        self,
        mission_id: str,
        targets: Iterable[str],
        capability_fingerprint: str,
        *,
        allow_military: bool = False,
    ) -> ResearchPlan:
        closure = self.prerequisite_closure(targets)
        science: dict[str, float] = {}
        for name in closure:
            technology = self.technologies[name]
            if technology.research_trigger:
                raise ResearchPlanError(
                    f"{name} requires a world research trigger and cannot be queued"
                )
            if technology.military and not allow_military:
                raise ResearchPlanError(
                    f"military technology is outside the mission grant: {name}"
                )
            for pack, amount in technology.science_ingredients.items():
                science[pack] = science.get(pack, 0.0) + amount * technology.unit_count
        identity = "-".join(closure) or "complete"
        return ResearchPlan(
            id=f"{mission_id}-research-{identity}",
            mission_id=mission_id,
            technologies=closure,
            science_requirements={
                name: science[name] for name in sorted(science)
            },
            capability_fingerprint=capability_fingerprint,
        )

    def validate_append(
        self,
        research_plan: ResearchPlan,
        existing_queue: Iterable[str],
        *,
        allow_military: bool = False,
    ) -> None:
        queue = tuple(str(value) for value in existing_queue)
        planned = tuple(research_plan.technologies)
        if len(set(planned)) != len(planned):
            raise ResearchPlanError("research plan contains duplicate technologies")
        available = {
            name
            for name, technology in self.technologies.items()
            if technology.researched
        }
        for name in queue:
            technology = self.technologies.get(name)
            if technology is None:
                raise ResearchPlanError(
                    f"existing research queue contains unknown technology: {name}"
                )
            available.add(name)
        for name in planned:
            technology = self.technologies.get(name)
            if technology is None or not technology.enabled:
                raise ResearchPlanError(f"technology cannot be queued: {name}")
            if technology.research_trigger:
                raise ResearchPlanError(
                    f"{name} requires a world research trigger and cannot be queued"
                )
            if technology.military and not allow_military:
                raise ResearchPlanError(
                    f"military technology is outside the mission grant: {name}"
                )
            missing = sorted(set(technology.prerequisites) - available)
            if missing:
                raise ResearchPlanError(
                    f"{name} is missing queued prerequisites: {', '.join(missing)}"
                )
            available.add(name)


class PlannerRegistry:
    def __init__(self, planners: Iterable[CapabilityPlanner] = ()):
        self._planners: dict[str, CapabilityPlanner] = {}
        for planner in planners:
            self.register(planner)

    def register(self, planner: CapabilityPlanner) -> None:
        planner_id = str(planner.id)
        if not planner_id:
            raise ValueError("capability planner ID is required")
        if planner_id in self._planners:
            raise ValueError(f"duplicate capability planner ID: {planner_id}")
        self._planners[planner_id] = planner

    def quote_candidates(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
        envelope: MissionEnvelope,
        mission: MissionState | None = None,
    ) -> tuple[StrategyCandidate, ...]:
        validate_plan_sketch(sketch, capabilities, envelope)
        candidates: list[StrategyCandidate] = []
        for planner_id in sorted(self._planners):
            planner = self._planners[planner_id]
            supported, reasons = planner.supports(sketch, capabilities)
            if not supported:
                candidates.append(
                    StrategyCandidate(
                        id=f"{sketch.id}:{planner_id}",
                        planner_id=planner_id,
                        sketch_id=sketch.id,
                        supported=False,
                        reasons=tuple(reasons),
                    )
                )
                continue
            candidate = planner.quote(sketch, capabilities)
            if candidate.planner_id != planner_id or candidate.sketch_id != sketch.id:
                raise MissionPlanningError(
                    f"planner {planner_id} returned a quote for another sketch"
                )
            check = check_envelope(candidate, sketch, envelope, mission)
            if check.allowed:
                candidates.append(candidate)
            else:
                candidates.append(
                    StrategyCandidate(
                        **{
                            **candidate.__dict__,
                            "supported": False,
                            "reasons": tuple(
                                [*candidate.reasons, *check.violations]
                            ),
                        }
                    )
                )
        return tuple(
            sorted(
                candidates,
                key=lambda value: (
                    not value.supported,
                    -value.score,
                    RISK_ORDER[value.risk.level],
                    _material_quote_cost(value.material_quote),
                    value.power_kw,
                    value.area_tiles,
                    value.planner_id,
                    value.id,
                ),
            )
        )

    def compile(
        self,
        planner_id: str,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
        envelope: MissionEnvelope,
        mission: MissionState | None = None,
    ) -> PlanRevision:
        planner = self._planners.get(planner_id)
        if planner is None:
            raise MissionPlanningError(f"unknown capability planner: {planner_id}")
        validate_plan_sketch(sketch, capabilities, envelope)
        supported, reasons = planner.supports(sketch, capabilities)
        if not supported:
            raise MissionPlanningError(
                f"planner {planner_id} does not support this sketch: "
                + "; ".join(reasons)
            )
        quote = planner.quote(sketch, capabilities)
        check_envelope(quote, sketch, envelope, mission).require()
        plan = planner.compile(sketch, capabilities)
        validate_compiled_plan(plan, sketch, capabilities, envelope)
        return plan


def derive_capability_snapshot(
    force: str,
    tick: int,
    catalog: dict[str, Any],
    technologies: Iterable[TechnologySpec],
    surfaces: Iterable[str],
    modifiers: dict[str, float] | None = None,
) -> CapabilitySnapshot:
    recipes = sorted(
        str(item.get("name", ""))
        for item in catalog.get("recipes", [])
        if item.get("enabled", True) and item.get("name")
    )
    machines = sorted(
        str(item.get("name", ""))
        for item in catalog.get("machines", [])
        if item.get("available", True) and item.get("name")
    )
    entities = sorted(
        str(item.get("name", ""))
        for item in catalog.get("entities", [])
        if item.get("available", True) and item.get("name")
    )
    researched = sorted(item.name for item in technologies if item.researched)
    return CapabilitySnapshot.create(
        force,
        tick,
        recipes=recipes,
        machines=machines,
        entities=entities,
        surfaces=tuple(surfaces),
        technologies=researched,
        modifiers=modifiers or {},
    )


def validate_plan_sketch(
    sketch: PlanSketch,
    capabilities: CapabilitySnapshot,
    envelope: MissionEnvelope,
) -> None:
    if not sketch.id or not sketch.mission_id or not sketch.stage_id:
        raise SketchValidationError("sketch, mission, and stage IDs are required")
    if sketch.mission_id != envelope.mission_id:
        raise SketchValidationError("sketch belongs to another mission")
    if (
        sketch.capability_fingerprint
        and sketch.capability_fingerprint != capabilities.fingerprint
    ):
        raise SketchValidationError("sketch was produced for stale capabilities")
    surfaces = set(sketch.surfaces)
    if not surfaces:
        raise SketchValidationError("sketch must name at least one surface")
    unknown_surfaces = sorted(surfaces - set(capabilities.surfaces))
    if unknown_surfaces:
        raise SketchValidationError(
            "unknown or unavailable surfaces: " + ", ".join(unknown_surfaces)
        )
    outside_envelope = sorted(surfaces - set(envelope.approved_surfaces))
    if outside_envelope:
        raise SketchValidationError(
            "surfaces outside the mission envelope: " + ", ".join(outside_envelope)
        )
    if len(surfaces) > 1 and not envelope.allow_cross_surface:
        raise SketchValidationError("cross-surface strategy is not approved")
    envelope_zone_ids: set[str] = set()
    for zone in envelope.expansion_zones:
        zone_id = str(zone.get("id", ""))
        if not zone_id or zone_id in envelope_zone_ids:
            raise SketchValidationError(
                "mission expansion-zone IDs must be nonempty and unique"
            )
        envelope_zone_ids.add(zone_id)
        if str(zone.get("surface", "")) not in envelope.approved_surfaces:
            raise SketchValidationError(
                f"mission zone {zone_id} uses an unapproved surface"
            )
        area = dict(zone.get("area") or zone)
        try:
            left = float(area["left_top_x"])
            top = float(area["left_top_y"])
            right = float(area["right_bottom_x"])
            bottom = float(area["right_bottom_y"])
        except (KeyError, TypeError, ValueError) as exc:
            raise SketchValidationError(
                f"mission zone {zone_id} has invalid bounds"
            ) from exc
        if right <= left or bottom <= top:
            raise SketchValidationError(
                f"mission zone {zone_id} has invalid bounds"
            )
    sketch_zone_ids = {
        str(zone.get("id", "")) for zone in sketch.zones
    }
    if not sketch_zone_ids:
        raise SketchValidationError("sketch must select an approved expansion zone")
    unknown_zones = sorted(sketch_zone_ids - envelope_zone_ids)
    if unknown_zones:
        raise SketchValidationError(
            "unknown mission expansion zones: " + ", ".join(unknown_zones)
        )
    _reject_direct_controls(sketch.to_dict())

    block_ids: set[str] = set()
    available_recipes = set(capabilities.recipes)
    available_machines = set(capabilities.machines)
    for block in sketch.blocks:
        block_id = str(block.get("id", ""))
        if not block_id or block_id in block_ids:
            raise SketchValidationError("block IDs must be nonempty and unique")
        block_ids.add(block_id)
        recipe = str(block.get("recipe", ""))
        if recipe and recipe not in available_recipes:
            raise SketchValidationError(f"recipe is not currently available: {recipe}")
        machine = str(block.get("machine", ""))
        if machine and machine not in available_machines:
            raise SketchValidationError(f"machine is not currently available: {machine}")

    flow_ids: set[str] = set()
    for flow in sketch.flows:
        flow_id = str(flow.get("id", ""))
        if not flow_id or flow_id in flow_ids:
            raise SketchValidationError("flow IDs must be nonempty and unique")
        flow_ids.add(flow_id)
        source = str(flow.get("source_block", ""))
        target = str(flow.get("target_block", ""))
        if source and source not in block_ids:
            raise SketchValidationError(f"flow {flow_id} has unknown source block")
        if not target or target not in block_ids:
            raise SketchValidationError(f"flow {flow_id} has unknown target block")
        if source == target:
            raise SketchValidationError(f"flow {flow_id} cannot feed its own block")

    known_nodes = block_ids | flow_ids
    unknown_dependencies = sorted(set(sketch.dependencies) - known_nodes)
    if unknown_dependencies:
        raise SketchValidationError(
            "unknown sketch dependencies: " + ", ".join(unknown_dependencies)
        )


def check_envelope(
    candidate: StrategyCandidate,
    sketch: PlanSketch,
    envelope: MissionEnvelope,
    mission: MissionState | None = None,
) -> EnvelopeCheck:
    violations: list[str] = []
    if RISK_ORDER[candidate.risk.level] > RISK_ORDER[envelope.max_risk]:
        violations.append(
            f"risk {candidate.risk.level.value} exceeds {envelope.max_risk.value}"
        )
    consumed_materials = mission.consumed_materials if mission else {}
    for item, quoted in sorted(candidate.material_quote.items()):
        budget = envelope.material_budget.get(item, 0)
        total = consumed_materials.get(item, 0) + quoted
        if budget <= 0 or total > budget * (1 + envelope.tolerance):
            violations.append(
                f"{item} quote {total} exceeds mission budget {budget}"
            )
    consumed_power = mission.consumed_power_kw if mission else 0.0
    if candidate.power_kw < 0 or (
        candidate.power_kw > 0
        and (
            envelope.power_budget_kw <= 0
            or consumed_power + candidate.power_kw
            > envelope.power_budget_kw * (1 + envelope.tolerance)
        )
    ):
        violations.append(
            f"power quote {consumed_power + candidate.power_kw:g} kW exceeds "
            f"mission budget {envelope.power_budget_kw:g} kW"
        )
    consumed_area = mission.consumed_area_tiles if mission else 0.0
    if candidate.area_tiles < 0 or (
        candidate.area_tiles > 0
        and (
            envelope.area_budget_tiles <= 0
            or consumed_area + candidate.area_tiles
            > envelope.area_budget_tiles * (1 + envelope.tolerance)
        )
    ):
        violations.append(
            f"area quote {consumed_area + candidate.area_tiles:g} exceeds "
            f"mission budget {envelope.area_budget_tiles:g} tiles"
        )
    if set(sketch.surfaces) - set(envelope.approved_surfaces):
        violations.append("strategy uses a surface outside the mission envelope")
    return EnvelopeCheck(not violations, tuple(violations))


def should_replan(
    current: StrategyCandidate,
    replacement: StrategyCandidate,
) -> bool:
    if not replacement.supported:
        return False
    if RISK_ORDER[replacement.risk.level] > RISK_ORDER[current.risk.level]:
        return False
    current_material = _material_quote_cost(current.material_quote)
    replacement_material = _material_quote_cost(replacement.material_quote)
    material_improved = (
        current_material > 0
        and replacement_material <= current_material * 0.8
    )
    power_improved = (
        current.power_kw > 0
        and replacement.power_kw <= current.power_kw * 0.8
    )
    area_improved = (
        current.area_tiles > 0
        and replacement.area_tiles <= current.area_tiles * 0.75
    )
    headroom_improved = (
        replacement.throughput_headroom
        >= current.throughput_headroom * 1.25
        and replacement.throughput_headroom > current.throughput_headroom
    )
    return material_improved or power_improved or area_improved or headroom_improved


def select_strategy_candidate(
    candidates: Iterable[StrategyCandidate],
    previous: StrategyCandidate | None,
    *,
    reconsider: bool,
) -> StrategyCandidate | None:
    supported = [candidate for candidate in candidates if candidate.supported]
    if not supported:
        return None
    best = supported[0]
    if previous is None:
        return best
    refreshed = next(
        (
            candidate
            for candidate in supported
            if candidate.planner_id == previous.planner_id
        ),
        None,
    )
    if refreshed is None:
        return best
    if not reconsider or best.planner_id == refreshed.planner_id:
        return refreshed
    return best if should_replan(previous, best) else refreshed


def validate_compiled_plan(
    plan: PlanRevision,
    sketch: PlanSketch,
    capabilities: CapabilitySnapshot,
    envelope: MissionEnvelope,
) -> None:
    if plan.goal.force != envelope.force:
        raise MissionPlanningError("compiled plan uses another force")
    if plan.goal.surface not in envelope.approved_surfaces:
        raise MissionPlanningError("compiled plan uses an unapproved surface")
    if plan.goal.surface not in sketch.surfaces:
        raise MissionPlanningError("compiled plan escaped the strategy surfaces")
    if RISK_ORDER[plan.risk.level] > RISK_ORDER[envelope.max_risk]:
        raise MissionPlanningError("compiled plan exceeds mission risk")
    available_entities = set(capabilities.entities) | set(capabilities.machines)
    available_recipes = set(capabilities.recipes)
    for action in plan.actions:
        entity = str(action.payload.get("entity", ""))
        recipe = str(action.payload.get("recipe", ""))
        if entity and entity not in available_entities:
            raise MissionPlanningError(
                f"compiled plan invented unavailable entity: {entity}"
            )
        if recipe and recipe not in available_recipes:
            raise MissionPlanningError(
                f"compiled plan uses unavailable recipe: {recipe}"
            )
        if action.type in {"deconstruct", "mine"} and not envelope.allow_deconstruction:
            raise MissionPlanningError("compiled plan contains unapproved deconstruction")
        if (
            action.risk in {RiskLevel.HIGH, RiskLevel.CRITICAL}
            and RISK_ORDER[action.risk] > RISK_ORDER[envelope.max_risk]
        ):
            raise MissionPlanningError("compiled action exceeds mission risk")


def _reject_direct_controls(value: Any, path: str = "sketch") -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            normalized = str(key).lower()
            if normalized in FORBIDDEN_SKETCH_KEYS:
                raise SketchValidationError(
                    f"typed sketches cannot contain direct control field {path}.{key}"
                )
            _reject_direct_controls(nested, f"{path}.{key}")
    elif isinstance(value, list | tuple):
        for index, nested in enumerate(value):
            _reject_direct_controls(nested, f"{path}[{index}]")


def _material_quote_cost(quote: dict[str, int]) -> int:
    return sum(max(0, int(value)) for value in quote.values())
