from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

from .actions import MaterialAmount


class MissionStatus(StrEnum):
    DRAFTED = "drafted"
    AWAITING_APPROVAL = "awaiting_approval"
    ACTIVE = "active"
    PAUSED_STRATEGY = "paused_strategy"
    BLOCKED = "blocked"
    COMPLETE = "complete"
    CANCELLED = "cancelled"


class StageStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    COMPLETE = "complete"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class MissionZone:
    id: str
    surface: str
    left_top_x: float
    left_top_y: float
    right_bottom_x: float
    right_bottom_y: float

    def __post_init__(self) -> None:
        if not self.id or not self.surface:
            raise ValueError("mission zone identity and surface are required")
        if self.right_bottom_x <= self.left_top_x:
            raise ValueError("mission zone width must be positive")
        if self.right_bottom_y <= self.left_top_y:
            raise ValueError("mission zone height must be positive")


@dataclass(frozen=True, slots=True)
class MissionGrant:
    envelope_hash: str
    approved_by: int
    approved_tick: int

    def __post_init__(self) -> None:
        if not self.envelope_hash:
            raise ValueError("mission grant requires an envelope hash")


@dataclass(frozen=True, slots=True)
class MissionStage:
    id: str
    kind: str
    status: StageStatus = StageStatus.PENDING
    plan_ids: tuple[str, ...] = ()
    blocker: str = ""

    def __post_init__(self) -> None:
        if not self.id or not self.kind:
            raise ValueError("mission stage ID and kind are required")
        if len(self.plan_ids) != len(set(self.plan_ids)):
            raise ValueError("mission stage plan IDs must be unique")


@dataclass(frozen=True, slots=True)
class Mission:
    id: str
    objective: str
    owner_player: int
    force: str
    envelope_hash: str
    material_budget: tuple[MaterialAmount, ...]
    stages: tuple[MissionStage, ...]
    status: MissionStatus = MissionStatus.AWAITING_APPROVAL
    grant: MissionGrant | None = None
    current_stage_id: str = ""
    consumed_materials: tuple[MaterialAmount, ...] = ()
    active_plan_ids: tuple[str, ...] = ()
    blocker: str = ""
    approved_surfaces: tuple[str, ...] = ("nauvis",)
    allowed_actions: tuple[str, ...] = (
        "construction",
        "configuration",
        "research",
    )
    power_budget_kw: float = 0
    area_budget_tiles: int = 0
    consumed_power_kw: float = 0
    consumed_area_tiles: int = 0
    queued_research: tuple[str, ...] = ()
    zones: tuple[MissionZone, ...] = ()
    envelope_schema: int = 1
    kind: str = "factory_campaign"
    architecture: str = "auto"
    completion_target: str = ""
    completion_amount: float = 0

    def __post_init__(self) -> None:
        if not self.id or not self.objective or not self.envelope_hash:
            raise ValueError("mission identity, objective, and envelope are required")
        stage_ids = tuple(stage.id for stage in self.stages)
        if not stage_ids:
            raise ValueError("mission requires at least one stage")
        if len(stage_ids) != len(set(stage_ids)):
            raise ValueError("mission stage IDs must be unique")
        budget_names = tuple(value.name for value in self.material_budget)
        if len(budget_names) != len(set(budget_names)):
            raise ValueError("mission material budgets must be unique by item")
        consumed_names = tuple(value.name for value in self.consumed_materials)
        if len(consumed_names) != len(set(consumed_names)):
            raise ValueError("consumed mission materials must be unique by item")
        if not set(consumed_names).issubset(budget_names):
            raise ValueError("consumed mission materials require a budget")
        if not self.approved_surfaces or not self.allowed_actions:
            raise ValueError("mission surfaces and allowed actions are required")
        if len(self.approved_surfaces) != len(set(self.approved_surfaces)):
            raise ValueError("approved mission surfaces must be unique")
        if len(self.allowed_actions) != len(set(self.allowed_actions)):
            raise ValueError("mission allowed actions must be unique")
        if self.power_budget_kw < 0 or self.area_budget_tiles < 0:
            raise ValueError("mission capacity budgets cannot be negative")
        if not 0 <= self.consumed_power_kw <= self.power_budget_kw:
            raise ValueError("mission power consumption exceeds its budget")
        if not 0 <= self.consumed_area_tiles <= self.area_budget_tiles:
            raise ValueError("mission area consumption exceeds its budget")
        if len(self.queued_research) != len(set(self.queued_research)):
            raise ValueError("queued mission research must be unique")
        if self.envelope_schema not in {1, 2}:
            raise ValueError("unsupported mission envelope schema")
        if not self.kind or not self.architecture:
            raise ValueError("mission kind and architecture are required")
        if self.completion_amount < 0:
            raise ValueError("mission completion amount cannot be negative")
        zone_ids = tuple(zone.id for zone in self.zones)
        if len(zone_ids) != len(set(zone_ids)):
            raise ValueError("mission zone IDs must be unique")
        if any(zone.surface not in self.approved_surfaces for zone in self.zones):
            raise ValueError("mission zones must use approved surfaces")

    def approve(self, grant: MissionGrant) -> Mission:
        if self.status != MissionStatus.AWAITING_APPROVAL:
            raise ValueError("only an awaiting mission can be approved")
        if grant.envelope_hash != self.envelope_hash:
            raise ValueError("mission grant does not match the envelope")
        first = next(
            stage for stage in self.stages if stage.status == StageStatus.PENDING
        )
        stages = tuple(
            replace(stage, status=StageStatus.ACTIVE) if stage.id == first.id else stage
            for stage in self.stages
        )
        return replace(
            self,
            grant=grant,
            status=MissionStatus.ACTIVE,
            stages=stages,
            current_stage_id=first.id,
        )

    def consume(self, materials: tuple[MaterialAmount, ...]) -> Mission:
        if self.status != MissionStatus.ACTIVE:
            raise ValueError("only an active mission may consume its budget")
        budget = {value.name: value.amount for value in self.material_budget}
        consumed = {value.name: value.amount for value in self.consumed_materials}
        for value in materials:
            total = consumed.get(value.name, 0) + value.amount
            if total > budget.get(value.name, 0):
                raise ValueError(f"mission budget exceeded for {value.name}")
            consumed[value.name] = total
        return replace(
            self,
            consumed_materials=tuple(
                MaterialAmount(name, amount)
                for name, amount in sorted(consumed.items())
            ),
        )

    def activate_plan(self, plan_id: str) -> Mission:
        if self.status != MissionStatus.ACTIVE:
            raise ValueError("only an active mission may activate a plan")
        if not plan_id:
            raise ValueError("plan ID is required")
        return replace(
            self,
            active_plan_ids=tuple(dict.fromkeys((*self.active_plan_ids, plan_id))),
        )

    def consume_capacity(self, power_kw: float, area_tiles: int) -> Mission:
        if self.status != MissionStatus.ACTIVE:
            raise ValueError("only an active mission may consume capacity")
        next_power = self.consumed_power_kw + power_kw
        next_area = self.consumed_area_tiles + area_tiles
        if power_kw < 0 or next_power > self.power_budget_kw:
            raise ValueError("mission power budget exceeded")
        if area_tiles < 0 or next_area > self.area_budget_tiles:
            raise ValueError("mission area budget exceeded")
        return replace(
            self,
            consumed_power_kw=next_power,
            consumed_area_tiles=next_area,
        )

    def queue_research(self, technologies: tuple[str, ...]) -> Mission:
        if self.status != MissionStatus.ACTIVE:
            raise ValueError("only an active mission may queue research")
        if "research" not in self.allowed_actions:
            raise ValueError("mission grant does not permit research")
        if any(not value for value in technologies):
            raise ValueError("research technology names cannot be empty")
        return replace(
            self,
            queued_research=tuple(
                dict.fromkeys((*self.queued_research, *technologies))
            ),
        )

    def complete_stage(self, stage_id: str) -> Mission:
        if self.status != MissionStatus.ACTIVE:
            raise ValueError("only an active mission stage may complete")
        if stage_id != self.current_stage_id:
            raise ValueError("only the current mission stage may complete")
        current = next(stage for stage in self.stages if stage.id == stage_id)
        if current.status != StageStatus.ACTIVE:
            raise ValueError("current mission stage is not active")
        stages = tuple(
            replace(stage, status=StageStatus.COMPLETE, blocker="")
            if stage.id == stage_id
            else stage
            for stage in self.stages
        )
        next_stage = next(
            (stage for stage in stages if stage.status == StageStatus.PENDING),
            None,
        )
        if next_stage is not None:
            stages = tuple(
                replace(stage, status=StageStatus.ACTIVE)
                if stage.id == next_stage.id
                else stage
                for stage in stages
            )
        return replace(
            self,
            stages=stages,
            current_stage_id=next_stage.id if next_stage else "",
            status=MissionStatus.ACTIVE if next_stage else MissionStatus.COMPLETE,
            active_plan_ids=(),
        )

    def block(self, reason: str) -> Mission:
        if self.status in {MissionStatus.COMPLETE, MissionStatus.CANCELLED}:
            raise ValueError("terminal mission cannot be blocked")
        if not reason:
            raise ValueError("mission blocker is required")
        return replace(self, status=MissionStatus.BLOCKED, blocker=reason)

    def cancel(self) -> Mission:
        if self.status == MissionStatus.COMPLETE:
            raise ValueError("completed mission cannot be cancelled")
        return replace(
            self,
            status=MissionStatus.CANCELLED,
            active_plan_ids=(),
            blocker="",
        )
