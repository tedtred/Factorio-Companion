from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from factorio_companion.capabilities.site_support import (
    is_clearable_natural_blocker as _is_clearable_natural_blocker,
)
from factorio_companion.capabilities.site_support import (
    position_tile as _position_tile,
)
from factorio_companion.capabilities.site_support import (
    preview_area as _preview_area,
)
from factorio_companion.capabilities.site_support import (
    resource_patch_blockers as _resource_patch_blockers,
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
from factorio_companion.domain.gameplay import (
    GoalSpec,
    InputEndpoint,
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
)
from factorio_companion.models import Direction, Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.kernel import ProceduralPlanner
from factorio_companion.planning.packages import (
    make_work_packages as _make_work_packages,
)
from factorio_companion.planning.types import MissingInputError

# A stock line slowed to fit its inputs is still built down to this rate.
MINIMUM_STOCK_LINE_RATE = 1.0


class SolidAssemblyCapabilityPlanner:
    id = "nauvis-solid-v3"

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        planner: ProceduralPlanner,
        goal_compiler: Callable[[GoalSpec], PlanRevision] | None = None,
        item_source_requirements: Callable[[str, float, set[str]], dict[str, float]]
        | None = None,
    ):
        self.mission = mission
        self.stage = stage
        self.snapshot = snapshot
        self.catalog = catalog
        self.planner = planner
        self._compiled: dict[str, PlanRevision] = {}
        self._goal_compiler = goal_compiler or self._compile_goal
        self._source_requirements = (
            item_source_requirements or self._item_source_requirements
        )

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        domain = str(sketch.strategy_preferences.get("domain", ""))
        target = self._target(sketch)
        reasons: list[str] = []
        if domain not in {"solid-assembly", "advanced-assembly"}:
            reasons.append(
                f"domain {domain or 'unspecified'} is not supported assembly"
            )
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current solid compiler supports Nauvis only")
        if not target:
            reasons.append("a target item is required")
        elif target not in capabilities.recipes:
            reasons.append(f"recipe {target} is not currently unlocked")
        else:
            target_rate = float(
                sketch.strategy_preferences.get(
                    "target_rate_per_minute",
                    sketch.acceptance_metrics.get(target, 60),
                )
            )
            terminals = {
                str(value.get("item", ""))
                for value in self.snapshot.input_endpoints
                if value.get("item") and str(value.get("item", "")) != target
            }
            graph_builder = getattr(self.planner, "_production_graph", None)
            if callable(graph_builder):
                try:
                    graph_builder(
                        self.catalog,
                        target,
                        target_rate,
                        "nauvis",
                        terminal_items=terminals,
                    )
                except ValueError as exc:
                    reasons.append(str(exc))
        return not reasons, tuple(reasons)

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._plan(sketch, capabilities)
        power_kw = float(plan.expected_metrics.get("estimated_power_kw", 0))
        area_tiles = _preview_area(plan)
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=power_kw,
            area_tiles=area_tiles,
            throughput_headroom=1.0,
            risk=plan.risk,
            score=1000.0 - len(plan.actions) / 1000.0,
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
        measured = observation.get("measured_rates") or {}
        targets = plan.verification.targets if plan.verification else ()
        deficient = [
            target.item
            for target in targets
            if float(measured.get(target.item, 0)) < target.minimum_rate_per_minute
        ]
        return {"ok": not deficient, "deficient_items": deficient}

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        target = self._target(sketch)
        target_rate = float(
            sketch.strategy_preferences.get(
                "target_rate_per_minute",
                sketch.acceptance_metrics.get(target, 60),
            )
        )
        zone = self.mission.envelope.expansion_zones[0]
        context = self.snapshot.site_context or {}
        if context.get("blockers_truncated"):
            raise MissionStrategyRequired(
                "the bounded site context is truncated; inspect a smaller "
                "construction zone before compiling"
            )
        player = next(
            (
                value
                for value in self.snapshot.players
                if value.index == self.mission.spec.owner_player
            ),
            None,
        )
        player_x = player.position.x if player else 0.0
        player_y = player.position.y if player else 0.0
        bounds = dict(zone.get("area") or zone)
        left = float(bounds.get("left_top_x", player_x - 128))
        top = float(bounds.get("left_top_y", player_y - 128))
        right = float(bounds.get("right_bottom_x", player_x + 384))
        bottom = float(bounds.get("right_bottom_y", player_y + 128))
        context_center = context.get("center")
        context_radius = float(context.get("radius", 0) or 0)
        if isinstance(context_center, dict) and context_radius > 0:
            surveyed = Position.from_dict(context_center)
            left = max(left, surveyed.x - context_radius)
            top = max(top, surveyed.y - context_radius)
            right = min(right, surveyed.x + context_radius)
            bottom = min(bottom, surveyed.y + context_radius)
            if right <= left or bottom <= top:
                raise MissionStrategyRequired(
                    "the surveyed construction area does not overlap the "
                    "approved mission zone"
                )
        endpoints = tuple(
            endpoint
            for value in self.snapshot.input_endpoints
            for endpoint in (
                value
                if isinstance(value, InputEndpoint)
                else InputEndpoint.from_dict(value),
            )
            if endpoint.force == self.mission.spec.force
            and endpoint.surface == sketch.surfaces[0]
            and endpoint.item != target
        )
        terminals = {endpoint.item for endpoint in endpoints}
        requirements = self._source_requirements(
            target,
            target_rate,
            terminals,
        )
        relevant_endpoints = tuple(
            endpoint for endpoint in endpoints if endpoint.item in requirements
        )
        if not relevant_endpoints:
            relevant_endpoints = endpoints
        source_x = max(
            (endpoint.position.x for endpoint in relevant_endpoints),
            default=player_x - 32,
        )
        source_y = (
            sum(endpoint.position.y for endpoint in relevant_endpoints)
            / len(relevant_endpoints)
            if relevant_endpoints
            else player_y
        )
        desired_x = min(
            right - 160,
            max(left + 48, source_x + 48),
        )
        zone_center_y = (top + bottom) / 2
        if abs(source_y - zone_center_y) > 48:
            source_y += -48 if source_y > zone_center_y else 48
        desired_y = min(
            bottom - 96,
            max(top + 96, source_y),
        )
        water_blockers = [
            {
                "name": "water",
                "type": "tile",
                "position": {
                    "x": tile_x + 0.5,
                    "y": tile_y + 0.5,
                },
            }
            for tile_x, tile_y in sorted(_site_water_tiles(context))
        ]
        resource_blockers = _resource_patch_blockers(context)
        fixed_blockers = list(context.get("blockers", []))
        if "gathering" in self.mission.envelope.allowed_actions:
            fixed_blockers = [
                value
                for value in fixed_blockers
                if not _is_clearable_natural_blocker(value)
            ]
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
            target_item=target,
            target_rate=target_rate,
            constraints={
                "preserve_existing": True,
                "allow_deconstruction": False,
                "cross_surface": False,
                "require_input_endpoints": True,
                # The finished product's buffer is registered as an output
                # below, which needs a free run of tiles beside it.
                "require_output_egress": not (
                    self.stage.verification.get("defer_output_registration", False)
                    or self.stage.verification.get("batch_production", False)
                ),
                # A robot mall leaves its product in a logistic chest.
                "output_buffer_entity": str(
                    self.stage.verification.get("output_chest", "")
                ),
                "site_blockers": list(
                    (
                        *fixed_blockers,
                        *context.get("power_poles", []),
                        *water_blockers,
                        *resource_blockers,
                    )
                ),
                "construction_bounds": {
                    "left_top_x": left,
                    "left_top_y": top,
                    "right_bottom_x": right,
                    "right_bottom_y": bottom,
                },
                "anchor_offset_x": desired_x - player_x - 16,
                "anchor_offset_y": desired_y - player_y,
                "minimum_output_buffers": max(
                    1,
                    int(
                        self.stage.verification.get(
                            "minimum_output_buffers",
                            1,
                        )
                    ),
                ),
            },
        )
        base, target_rate = self._compile_within_inputs(goal, target_rate)
        goal = replace(goal, target_rate=target_rate)
        wanted_chest = str(goal.constraints["output_buffer_entity"])
        if wanted_chest:
            spec = self.catalog.entities.get(wanted_chest)
            item = (spec.item or wanted_chest) if spec is not None else wanted_chest
            held = self._construction_supply_counts(goal.surface).get(item, 0)
            if base.required_items.get(item, 0) > held:
                # Not enough of them in the depot: keep the usual chest.
                base = self._goal_compiler(
                    replace(
                        goal,
                        constraints={**goal.constraints, "output_buffer_entity": ""},
                    )
                )
        if not self.stage.verification.get(
            "defer_output_registration",
            False,
        ):
            base = self._register_output_contracts(
                base,
                target,
                target_rate,
            )
        power_kw = float(base.expected_metrics.get("estimated_power_kw", 0))
        quote = {
            "materials": dict(base.required_items),
            "power_kw": power_kw,
            "area_tiles": _preview_area(base),
        }
        plan = replace(
            base,
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision_schema=6,
            mission_id=self.mission.spec.id,
            mission_stage_id=self.stage.id,
            mission_envelope_hash=self.mission.envelope.envelope_hash,
            mission_quote=quote,
        )
        self._compiled[sketch.id] = plan
        return plan

    def _compile_within_inputs(
        self,
        goal: GoalSpec,
        target_rate: float,
    ) -> tuple[PlanRevision, float]:
        """Compile the line, slowing a stock line to what its inputs can feed.

        A stock line is judged by the level its chest reaches, not by its
        rate, so on a young base it is better built slower than not at all.
        A line asked for by rate keeps its rate and reports the shortfall.
        """

        try:
            return self._goal_compiler(goal), target_rate
        except MissingInputError as exc:
            if int(self.stage.verification.get("minimum_supply_count", 0) or 0) <= 0:
                raise
            fit = min(
                (
                    values["usable"] / values["required"]
                    for values in exc.diagnostics.values()
                    if values["missing"] > 0 and values["required"] > 0
                ),
                default=0.0,
            )
            slower = math.floor(target_rate * fit * 0.95 * 10) / 10
            if slower < MINIMUM_STOCK_LINE_RATE:
                raise
            return (
                self._goal_compiler(replace(goal, target_rate=slower)),
                slower,
            )

    def _item_source_requirements(
        self,
        target: str,
        target_rate: float,
        terminals: set[str],
    ) -> dict[str, float]:
        requirements_builder = getattr(
            self.planner,
            "external_requirements",
            None,
        )
        if not callable(requirements_builder):
            return {item: 1.0 for item in terminals}
        return requirements_builder(
            self.catalog,
            target,
            target_rate,
            terminal_items=terminals,
        )

    def _compile_goal(self, goal: GoalSpec) -> PlanRevision:
        catalog = self.catalog
        if goal.target_item in {
            "assembling-machine-2",
            "assembling-machine-3",
        }:
            target_machine = catalog.machines.get(goal.target_item)
            if target_machine is not None and target_machine.available:
                catalog = replace(
                    catalog,
                    machines={
                        **catalog.machines,
                        goal.target_item: replace(
                            target_machine,
                            available=False,
                        ),
                    },
                )
        supplies = self._construction_supply_counts(goal.surface)
        previous_plan: PlanRevision | None = None
        while True:
            try:
                plan = self.planner.plan(
                    goal,
                    self.snapshot,
                    catalog=catalog,
                )
            except ValueError:
                if previous_plan is not None:
                    return previous_plan
                raise
            machine_by_item = {
                (machine.item or name): name
                for name, machine in self.catalog.machines.items()
            }
            unavailable_selection = any(
                required > 0
                and item in machine_by_item
                and not catalog.machines[machine_by_item[item]].available
                for item, required in plan.required_items.items()
                if item in machine_by_item and machine_by_item[item] in catalog.machines
            )
            if unavailable_selection:
                return previous_plan or plan
            shortages = sorted(
                (
                    catalog.machines[machine_by_item[item]]
                    for item, required in plan.required_items.items()
                    if item in machine_by_item
                    and machine_by_item[item] in catalog.machines
                    and catalog.machines[machine_by_item[item]].available
                    and required > supplies.get(item, 0)
                ),
                key=lambda machine: (
                    -machine.crafting_speed,
                    machine.name,
                ),
            )
            if not shortages:
                return plan
            selected = shortages[0]
            stocked_alternative = any(
                machine.available
                and machine.name != selected.name
                and supplies.get(machine.item or machine.name, 0) > 0
                for machine in catalog.machines.values()
            )
            if not stocked_alternative:
                return plan
            previous_plan = plan
            catalog = replace(
                catalog,
                machines={
                    **catalog.machines,
                    selected.name: replace(selected, available=False),
                },
            )

    def _construction_supply_counts(self, surface: str) -> Counter[str]:
        supplies: Counter[str] = Counter()
        for chest in self.snapshot.supply_chests.get(
            self.mission.spec.force,
            [],
        ):
            if str(chest.get("surface", "")) != surface:
                continue
            supplies.update(
                {
                    str(item): int(count)
                    for item, count in (chest.get("inventory") or {}).items()
                }
            )
        return supplies

    @staticmethod
    def _target(sketch: PlanSketch) -> str:
        explicit = str(sketch.strategy_preferences.get("target_item", ""))
        if explicit:
            return explicit
        source_blocks = {
            flow.source_id for flow in sketch.topology_flows if flow.source_id
        }
        candidates = [
            block
            for block in sketch.topology_blocks
            if block.id not in source_blocks and (block.target_item or block.recipe)
        ]
        if not candidates:
            candidates = [
                block
                for block in sketch.topology_blocks
                if block.target_item or block.recipe
            ]
        candidates.sort(key=lambda block: block.id)
        if len(candidates) == 1:
            return candidates[0].target_item or candidates[0].recipe
        return ""

    def _register_output_contracts(
        self,
        plan: PlanRevision,
        target_item: str,
        target_rate: float,
        *,
        final_recipe: str = "",
        chest_indexes: tuple[int, ...] = (),
    ) -> PlanRevision:
        final_recipe = final_recipe or target_item
        final_blocks = [
            block for block in plan.production_blocks if block.recipe == final_recipe
        ]
        if not final_blocks:
            return plan
        final_action_ids = {
            action_id for block in final_blocks for action_id in block.action_ids
        }
        chest_actions = [
            action
            for action in plan.actions
            if action.id in final_action_ids
            and action.type == "build"
            and (
                self.catalog.entities.get(str(action.payload.get("entity", "")))
                is not None
            )
            and self.catalog.entities[str(action.payload.get("entity", ""))].type
            in {"container", "logistic-container", "linked-container"}
        ]
        ordered_chests = sorted(
            chest_actions,
            key=lambda action: (
                float(action.payload["position"]["y"]),
                float(action.payload["position"]["x"]),
                action.id,
            ),
        )
        if chest_indexes:
            selected = set(chest_indexes)
            ordered_chests = [
                action
                for index, action in enumerate(ordered_chests, start=1)
                if index in selected
            ]
        if not ordered_chests:
            raise MissionStrategyRequired(
                f"the {target_item} compiler produced no registerable output buffers"
            )
        per_chest_rate = target_rate / len(ordered_chests)
        actions = list(plan.actions)
        contracts: list[dict[str, Any]] = []
        action_by_id = {action.id: action for action in actions}
        reserved_egress: set[tuple[int, int]] = set()
        blocked_egress: set[tuple[int, int]] = set()
        for action in actions:
            if action.type != "build" or not action.payload.get("position"):
                continue
            position = Position.from_dict(action.payload.get("position"))
            entity = self.catalog.entities.get(str(action.payload.get("entity", "")))
            width = entity.width if entity is not None else 1
            height = entity.height if entity is not None else 1
            if int(action.payload.get("direction", Direction.NORTH)) in {
                Direction.EAST,
                Direction.WEST,
            }:
                width, height = height, width
            center_x, center_y = _position_tile(position)
            left = center_x - width // 2
            top = center_y - height // 2
            blocked_egress.update(
                (x, y)
                for x in range(left, left + width)
                for y in range(top, top + height)
            )
        output_context = self.snapshot.site_context or {}
        if "gathering" in self.mission.envelope.allowed_actions:
            output_context = {
                **output_context,
                "blockers": [
                    value
                    for value in output_context.get("blockers", [])
                    if not _is_clearable_natural_blocker(value)
                ],
            }
        blocked_egress.update(_site_blocked_tiles(output_context))
        blocked_egress.update(_site_water_tiles(self.snapshot.site_context or {}))
        batch_production = bool(self.stage.verification.get("batch_production", False))
        contracts = append_output_registration_actions(
            actions,
            ordered_chests,
            action_by_id,
            blocked_egress,
            reserved_egress,
            self.catalog,
            target_item=target_item,
            per_chest_rate=per_chest_rate,
            batch_production=batch_production,
            register_supply=bool(self.stage.verification.get("register_supply", False)),
            owner_player=self.mission.spec.owner_player,
            mission_id=self.mission.spec.id,
            stage_id=self.stage.id,
        )
        verification = plan.verification or VerificationSpec(
            target_item,
            target_rate,
            target_rate * 0.9,
        )
        minimum_supply_count = max(
            0,
            int(self.stage.verification.get("minimum_supply_count", 0)),
        )
        deadline_ticks = verification.deadline_ticks
        if minimum_supply_count > 0:
            minimum_rate = max(target_rate * 0.9, 0.1)
            stock_ticks = math.ceil(minimum_supply_count / minimum_rate * 3600)
            deadline_ticks = max(
                deadline_ticks,
                verification.warmup_ticks
                + verification.window_ticks
                + stock_ticks
                + 3600,
            )
        verification = replace(
            verification,
            domain="production-outputs",
            deadline_ticks=deadline_ticks,
            contracts={
                **verification.contracts,
                "endpoints": [
                    *verification.contracts.get("endpoints", []),
                    *contracts,
                ],
                "pause_and_release_inputs_on_complete": batch_production,
                **(
                    {
                        "supply_item": target_item,
                        "minimum_supply_count": minimum_supply_count,
                    }
                    if minimum_supply_count > 0
                    else {}
                ),
            },
        )
        return replace(
            plan,
            actions=tuple(actions),
            work_packages=tuple(
                _make_work_packages(
                    actions,
                    self.catalog,
                    plan.anchor,
                    package_count=2,
                )
            ),
            verification=verification,
        )


def append_output_registration_actions(
    actions: list[PlanAction],
    ordered_chests: list[PlanAction],
    action_by_id: dict[str, PlanAction],
    blocked_egress: set[tuple[int, int]],
    reserved_egress: set[tuple[int, int]],
    catalog: PrototypeCatalog,
    *,
    target_item: str,
    per_chest_rate: float,
    batch_production: bool,
    register_supply: bool,
    owner_player: int,
    mission_id: str,
    stage_id: str,
) -> list[dict[str, Any]]:
    contracts: list[dict[str, Any]] = []
    for index, chest_action in enumerate(ordered_chests, start=1):
        endpoint_id = (
            f"fc-mission-input-{mission_id}-{stage_id}-{target_item}-{index:02d}"
        )
        action_id = f"register-{target_item}-{index:02d}"
        position = dict(chest_action.payload["position"])
        chest_position = Position.from_dict(position)
        preferred_vectors: list[tuple[int, int, int]] = []
        for dependency_id in chest_action.depends_on:
            dependency = action_by_id.get(dependency_id)
            if dependency is None or not dependency.payload.get("position"):
                continue
            dependency_entity = catalog.entities.get(
                str(dependency.payload.get("entity", ""))
            )
            if dependency_entity is None or dependency_entity.type != "inserter":
                continue
            dependency_position = Position.from_dict(dependency.payload["position"])
            delta_x = round(chest_position.x - dependency_position.x)
            delta_y = round(chest_position.y - dependency_position.y)
            if abs(delta_x) + abs(delta_y) != 1:
                continue
            preferred_vectors.append(
                (
                    delta_x,
                    delta_y,
                    Direction.EAST
                    if delta_x > 0
                    else Direction.WEST
                    if delta_x < 0
                    else Direction.SOUTH
                    if delta_y > 0
                    else Direction.NORTH,
                )
            )
        preferred_vectors.extend(
            (
                (1, 0, Direction.EAST),
                (0, 1, Direction.SOUTH),
                (-1, 0, Direction.WEST),
                (0, -1, Direction.NORTH),
            )
        )
        egress_contract = select_output_egress_contract(
            chest_position,
            preferred_vectors,
            blocked_egress,
            reserved_egress,
        )
        if egress_contract is None and not batch_production:
            raise MissionStrategyRequired(
                f"the {target_item} output buffer at "
                f"{chest_position.x},{chest_position.y} has no reserved "
                "extraction corridor"
            )
        supply_dependency = chest_action.id
        if not batch_production:
            actions.append(
                PlanAction(
                    action_id,
                    "register_input",
                    f"Register {target_item} production output.",
                    {
                        "endpoint_id": endpoint_id,
                        "entity": str(chest_action.payload["entity"]),
                        "item": target_item,
                        "rate_per_minute": per_chest_rate,
                        "position": position,
                        "owner_player": owner_player,
                        "block_id": str(chest_action.payload.get("block_id", "")),
                        **egress_contract,
                    },
                    depends_on=(chest_action.id,),
                    idempotency_key=f"{mission_id}:{stage_id}:{action_id}",
                )
            )
            supply_dependency = action_id
        if target_item == "rocket-silo" or register_supply:
            supply_action_id = f"register-supply-{target_item}-{index:02d}"
            actions.append(
                PlanAction(
                    supply_action_id,
                    "register_supply",
                    f"Register the manufactured {target_item} buffer as "
                    "construction supply.",
                    {
                        "entity": str(chest_action.payload["entity"]),
                        "position": position,
                        "owner_player": owner_player,
                        "block_id": str(chest_action.payload.get("block_id", "")),
                    },
                    depends_on=(supply_dependency,),
                    idempotency_key=(f"{mission_id}:{stage_id}:{supply_action_id}"),
                )
            )
        if not batch_production:
            contracts.append(
                {
                    "endpoint_id": endpoint_id,
                    "item": target_item,
                    "rate_per_minute": per_chest_rate,
                    "position": position,
                    **egress_contract,
                }
            )
    return contracts


def select_output_egress_contract(
    chest_position: Position,
    preferred_vectors: list[tuple[int, int, int]],
    blocked_egress: set[tuple[int, int]],
    reserved_egress: set[tuple[int, int]],
) -> dict[str, Any] | None:
    seen_vectors: set[tuple[int, int]] = set()
    for delta_x, delta_y, direction in preferred_vectors:
        vector = (delta_x, delta_y)
        if vector in seen_vectors:
            continue
        seen_vectors.add(vector)
        inserter_position = chest_position.offset(delta_x, delta_y)
        belt_position = chest_position.offset(delta_x * 2, delta_y * 2)
        egress_tiles = {
            _position_tile(
                chest_position.offset(
                    delta_x * distance,
                    delta_y * distance,
                )
            )
            for distance in range(1, 7)
        }
        if egress_tiles & (blocked_egress | reserved_egress):
            continue
        reserved_egress.update(egress_tiles)
        return {
            "egress_direction": direction,
            "egress_inserter_position": inserter_position.to_dict(),
            "egress_belt_position": belt_position.to_dict(),
        }
    return None
