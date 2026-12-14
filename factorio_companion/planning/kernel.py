from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any, Protocol

from factorio_companion.domain.enums import (
    RiskLevel,
)
from factorio_companion.domain.gameplay import (
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
)
from factorio_companion.domain.planning import (
    InputAllocation,
    MaterialFlow,
    PlanAction,
    PlanRevision,
    ProductionBlock,
    VerificationSpec,
    VerificationTarget,
)
from factorio_companion.geometry.routing import (
    bounded_path,
    direction_between,
    position_distance,
    position_tile,
    site_blocker_tiles,
    straight_pole_chain,
)
from factorio_companion.models import Direction, Position, WorldSnapshot

from .catalog import MachineSpec, PrototypeCatalog, RecipeSpec
from .packages import make_work_packages
from .roles import RoleResolver, RoleUnavailableError
from .solid_layout import compile_solid_layout
from .solid_planning import connected_general_solid_plan
from .types import MissingInputError, ProductionNode


class BuildEmitter(Protocol):
    def __call__(
        self,
        entity: str,
        item: str,
        position: Position,
        direction: int,
        role: str,
        recipe: str = "",
        depends_on: Iterable[str] = (),
    ) -> str: ...


class ProceduralPlanner:
    def __init__(self, catalog: PrototypeCatalog | None = None):
        self.catalog = catalog or PrototypeCatalog.from_dict(None)

    def plan(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog | None = None,
        revision: int = 1,
    ) -> PlanRevision:
        active_catalog = catalog or self.catalog
        target_item = goal.target_item or infer_target_item(goal.text)
        target_rate = goal.target_rate or infer_target_rate(goal.text) or 60.0
        anchor = select_anchor(goal, snapshot)
        if goal.surface == "nauvis":
            connected = self._connected_solid_item_plan(
                goal,
                snapshot,
                active_catalog,
                [],
                anchor,
                revision,
                target_rate,
            )
            if connected is not None:
                return connected

        nodes = self._production_graph(
            active_catalog, target_item, target_rate, goal.surface
        )
        if not nodes:
            return self._fallback_plan(goal, anchor, revision, target_item, target_rate)

        placements = self._layout_nodes(nodes, anchor, goal.surface)
        actions, previews, required_items = self._actions_for_layout(goal, placements)
        estimated_power = sum(
            node.machine_count * node.machine.energy_usage_kw for node in nodes
        )
        risks = self._assess_risk(goal, placements, estimated_power)
        title = goal.title or f"Produce {target_item}"
        summary = (
            f"Procedural {goal.surface} layout for {target_rate:g} "
            f"{target_item} per minute "
            f"using {sum(node.machine_count for node in nodes)} production machines."
        )
        return PlanRevision(
            plan_id=f"fc-plan-{goal.created_event_id or goal.id}",
            revision=revision,
            goal=GoalSpec(
                **{
                    **goal.to_dict(),
                    "target_item": target_item,
                    "target_rate": target_rate,
                }
            ),
            title=title,
            summary=summary,
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required_items),
            acceptance_criteria=(
                f"All planned entities for {target_item} exist.",
                f"Configured production target is {target_rate:g} per minute.",
                "The plan area has no unresolved placement conflicts.",
            ),
            risk=risks,
            anchor=anchor,
            expected_metrics={
                target_item: target_rate,
                "estimated_power_kw": estimated_power,
            },
        )

    def _connected_solid_item_plan(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        nodes: list[ProductionNode],
        anchor: Position,
        revision: int,
        target_rate: float,
    ) -> PlanRevision | None:
        target_item = goal.target_item or infer_target_item(goal.text)
        endpoints = tuple(
            sorted(
                (
                    endpoint
                    for value in snapshot.input_endpoints
                    for endpoint in (
                        value
                        if isinstance(value, InputEndpoint)
                        else InputEndpoint.from_dict(value),
                    )
                    if endpoint.force == goal.force
                    and endpoint.surface == goal.surface
                    and endpoint.item != target_item
                ),
                key=lambda endpoint: (
                    endpoint.item,
                    endpoint.position.x,
                    endpoint.position.y,
                    endpoint.id,
                ),
            )
        )
        if not endpoints and not goal.constraints.get("require_input_endpoints"):
            return None
        terminals = {endpoint.item for endpoint in endpoints}
        requirements = self.external_requirements(
            catalog,
            target_item,
            target_rate,
            terminal_items=terminals,
        )
        allocations = self.allocate_inputs(endpoints, requirements)

        nodes = self._production_graph(
            catalog,
            target_item,
            target_rate,
            goal.surface,
            terminal_items=terminals,
        )
        return self._connected_general_solid_plan(
            goal,
            snapshot,
            catalog,
            anchor,
            revision,
            target_item,
            target_rate,
            endpoints,
            allocations,
            nodes,
        )

    def plan_from_nodes(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        nodes: list[ProductionNode],
        requirements: dict[str, float],
        revision: int = 1,
    ) -> PlanRevision:
        """Lay out an already solved solid recipe graph.

        The recipe solver decides what to craft and at what rate; this only
        allocates the registered inputs and compiles the connected layout.
        """
        target_item = goal.target_item
        endpoints = tuple(
            sorted(
                (
                    endpoint
                    for value in snapshot.input_endpoints
                    for endpoint in (
                        value
                        if isinstance(value, InputEndpoint)
                        else InputEndpoint.from_dict(value),
                    )
                    if endpoint.force == goal.force
                    and endpoint.surface == goal.surface
                    and endpoint.item != target_item
                ),
                key=lambda endpoint: (
                    endpoint.item,
                    endpoint.position.x,
                    endpoint.position.y,
                    endpoint.id,
                ),
            )
        )
        allocations = self.allocate_inputs(endpoints, requirements)
        return self._connected_general_solid_plan(
            goal,
            snapshot,
            catalog,
            select_anchor(goal, snapshot),
            revision,
            target_item,
            float(goal.target_rate or 0),
            endpoints,
            allocations,
            nodes,
        )

    @staticmethod
    def allocate_inputs(
        endpoints: tuple[InputEndpoint, ...],
        requirements: dict[str, float],
    ) -> tuple[InputAllocation, ...]:
        allocations: list[InputAllocation] = []
        diagnostics: dict[str, dict[str, float]] = {}
        missing: dict[str, float] = {}
        for item, required in sorted(requirements.items()):
            matching = sorted(
                (endpoint for endpoint in endpoints if endpoint.item == item),
                key=lambda endpoint: (
                    endpoint.available_rate
                    < min(120.0, max(0.0, endpoint.rate_per_minute)) - 1e-6,
                    endpoint.position.y,
                    endpoint.position.x,
                    endpoint.id,
                ),
            )
            declared = sum(max(0.0, endpoint.rate_per_minute) for endpoint in matching)
            usable = sum(endpoint.available_rate for endpoint in matching)
            remaining = required
            for endpoint in matching:
                endpoint_usable = endpoint.available_rate
                allocated = min(endpoint_usable, max(0.0, remaining))
                allocations.append(
                    InputAllocation(
                        endpoint.id,
                        item,
                        endpoint.rate_per_minute,
                        endpoint_usable,
                        allocated,
                    )
                )
                remaining -= allocated
            diagnostics[item] = {
                "required": required,
                "declared": declared,
                "usable": usable,
                "missing": max(0.0, remaining),
            }
            if remaining > 1e-6:
                missing[item] = required
        if missing:
            raise MissingInputError(missing, diagnostics)
        return tuple(allocations)

    _allocate_inputs = allocate_inputs

    @staticmethod
    def _metadata_blocks(
        nodes: list[ProductionNode],
        actions: tuple[PlanAction, ...],
        fallback_anchor: Position,
        target_item: str,
        target_rate: float,
    ) -> tuple[ProductionBlock, ...]:
        node_by_product = {
            product.name: node for node in nodes for product in node.recipe.products
        }
        depths: dict[str, int] = {}

        def depth(node: ProductionNode, path: frozenset[str] = frozenset()) -> int:
            if node.recipe.name in depths:
                return depths[node.recipe.name]
            if node.recipe.name in path:
                raise ValueError(f"cyclic recipe dependency at {node.recipe.name}")
            upstream = [
                node_by_product[ingredient.name]
                for ingredient in node.recipe.ingredients
                if ingredient.name in node_by_product
            ]
            value = (
                0
                if not upstream
                else 1
                + max(depth(item, path | {node.recipe.name}) for item in upstream)
            )
            depths[node.recipe.name] = value
            return value

        machine_actions: dict[str, list[PlanAction]] = defaultdict(list)
        for action in actions:
            recipe = str(action.payload.get("recipe", ""))
            if recipe:
                machine_actions[recipe].append(action)

        pending: list[tuple[ProductionNode, int, Position]] = []
        for node in nodes:
            matching = machine_actions.get(node.recipe.name, [])
            anchor = (
                Position.from_dict(matching[0].payload.get("position"))
                if matching
                else fallback_anchor
            )
            pending.append((node, depth(node), anchor))
        pending.sort(key=lambda value: (value[1], value[0].recipe.name))

        block_ids = {
            node.recipe.name: f"block-{graph_depth:02d}-{node.recipe.name}"
            for node, graph_depth, _ in pending
        }
        positions_by_block: dict[str, list[Position]] = defaultdict(list)
        action_ids_by_block: dict[str, list[str]] = defaultdict(list)
        for action in actions:
            position = Position.from_dict(action.payload.get("position"))
            nearest = min(
                pending,
                key=lambda value: (
                    position_distance(position, value[2]),
                    block_ids[value[0].recipe.name],
                ),
            )
            block_id = block_ids[nearest[0].recipe.name]
            positions_by_block[block_id].append(position)
            action_ids_by_block[block_id].append(action.id)

        blocks: list[ProductionBlock] = []
        for node, graph_depth, anchor in pending:
            block_id = block_ids[node.recipe.name]
            input_rates = {
                ingredient.name: node.crafts_per_minute * ingredient.amount
                for ingredient in node.recipe.ingredients
            }
            output_rates = {
                product.name: node.crafts_per_minute * product.amount
                for product in node.recipe.products
            }
            ports = tuple(
                {
                    "id": f"{block_id}-port-{index + 1}",
                    "item": ingredient.name,
                    "rate_per_minute": input_rates[ingredient.name],
                    "kind": (
                        "north-near"
                        if index == 0
                        else "north-far"
                        if index == 1
                        else "south"
                    ),
                }
                for index, ingredient in enumerate(
                    sorted(
                        node.recipe.ingredients,
                        key=lambda item: (
                            -input_rates[item.name],
                            item.name,
                        ),
                    )
                )
            )
            positions = positions_by_block.get(block_id) or [anchor]
            blocks.append(
                ProductionBlock(
                    block_id,
                    node.recipe.name,
                    node.machine.name,
                    node.machine_count,
                    graph_depth,
                    anchor,
                    input_rates,
                    output_rates,
                    ports,
                    tuple(action_ids_by_block.get(block_id, [])),
                    {
                        "left_top_x": min(item.x for item in positions) - 1,
                        "left_top_y": min(item.y for item in positions) - 1,
                        "right_bottom_x": max(item.x for item in positions) + 1,
                        "right_bottom_y": max(item.y for item in positions) + 1,
                    },
                )
            )
        return tuple(blocks)

    @staticmethod
    def _metadata_flows(
        nodes: list[ProductionNode],
        blocks: tuple[ProductionBlock, ...],
        endpoints: tuple[InputEndpoint, ...],
    ) -> tuple[MaterialFlow, ...]:
        block_by_recipe = {block.recipe: block for block in blocks}
        source_by_item = {
            product.name: block_by_recipe[node.recipe.name]
            for node in nodes
            for product in node.recipe.products
            if node.recipe.name in block_by_recipe
        }
        endpoint_by_item = {
            endpoint.item: endpoint
            for endpoint in sorted(
                endpoints,
                key=lambda item: (
                    item.item,
                    item.position.x,
                    item.position.y,
                    item.id,
                ),
            )
        }
        flows: list[MaterialFlow] = []
        for node in nodes:
            target = block_by_recipe[node.recipe.name]
            ports = {
                str(port["item"]): str(port["id"]) for port in target.port_assignments
            }
            for ingredient in sorted(
                node.recipe.ingredients, key=lambda item: item.name
            ):
                source_block = source_by_item.get(ingredient.name)
                source_endpoint = endpoint_by_item.get(ingredient.name)
                flows.append(
                    MaterialFlow(
                        id=f"flow-{len(flows) + 1:03d}-{ingredient.name}",
                        item=ingredient.name,
                        rate_per_minute=node.crafts_per_minute * ingredient.amount,
                        source_endpoint_id=source_endpoint.id
                        if source_endpoint
                        else "",
                        source_block_id=source_block.id if source_block else "",
                        target_block_id=target.id,
                        ingredient_port_id=ports[ingredient.name],
                    )
                )
        flows.sort(
            key=lambda flow: (
                0 if flow.source_block_id else 1,
                next(
                    block.graph_depth
                    for block in blocks
                    if block.id == flow.target_block_id
                ),
                flow.item,
                flow.source_endpoint_id or flow.source_block_id,
                flow.target_block_id,
            )
        )
        return tuple(
            replace(flow, id=f"flow-{index + 1:03d}-{flow.item}")
            for index, flow in enumerate(flows)
        )

    @staticmethod
    def _annotate_actions(
        actions: tuple[PlanAction, ...],
        blocks: tuple[ProductionBlock, ...],
    ) -> tuple[PlanAction, ...]:
        annotated: list[PlanAction] = []
        for action in actions:
            position = Position.from_dict(action.payload.get("position"))
            block = min(
                blocks,
                key=lambda item: (position_distance(position, item.anchor), item.id),
            )
            payload = {**action.payload, "block_id": block.id}
            annotated.append(replace(action, payload=payload))
        return tuple(annotated)

    def _connected_red_science_plan(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        nodes: list[ProductionNode],
        anchor: Position,
        revision: int,
        target_rate: float,
    ) -> PlanRevision | None:
        endpoints = [
            endpoint
            for value in snapshot.input_endpoints
            for endpoint in (
                value
                if isinstance(value, InputEndpoint)
                else InputEndpoint.from_dict(value),
            )
            if endpoint.force == goal.force and endpoint.surface == goal.surface
        ]
        requirements = self.external_requirements(
            catalog,
            "automation-science-pack",
            target_rate,
            terminal_items={endpoint.item for endpoint in endpoints},
        )
        nodes = self._production_graph(
            catalog,
            "automation-science-pack",
            target_rate,
            goal.surface,
            terminal_items={endpoint.item for endpoint in endpoints},
        )
        selected: dict[str, InputEndpoint] = {}
        missing: dict[str, float] = {}
        for item, rate in sorted(requirements.items()):
            matches = [
                endpoint
                for endpoint in endpoints
                if endpoint.item == item and endpoint.rate_per_minute >= rate
            ]
            matches.sort(
                key=lambda endpoint: (
                    endpoint.position.x,
                    endpoint.position.y,
                    endpoint.id,
                )
            )
            if matches:
                selected[item] = matches[0]
            else:
                missing[item] = rate
        if missing:
            if goal.constraints.get("require_input_endpoints"):
                raise MissingInputError(missing)
            return None

        power_poles = list((snapshot.site_context or {}).get("power_poles", []))
        if not power_poles:
            if goal.constraints.get("require_input_endpoints"):
                raise ValueError(
                    "a reachable existing electric pole is required near the plan site"
                )
            return None
        candidate_offsets = (
            (0, 0),
            (0, 24),
            (0, -24),
            (24, 0),
            (-24, 0),
            (24, 24),
            (-24, 24),
            (24, -24),
            (-24, -24),
        )
        last_layout_error: ValueError | None = None
        selected_anchor = anchor
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required_items: Counter[str] = Counter()
        for offset_x, offset_y in candidate_offsets:
            candidate = anchor.offset(offset_x, offset_y)
            power_poles.sort(
                key=lambda pole: (
                    position_distance(
                        candidate, Position.from_dict(pole.get("position"))
                    ),
                    str(pole.get("name", "")),
                )
            )
            try:
                fast_inserter = catalog.entities.get("fast-inserter")
                standard_inserter = catalog.entities.get("inserter")
                if fast_inserter is not None and fast_inserter.available:
                    inserter_name = "fast-inserter"
                elif not catalog.strict_entities or (
                    standard_inserter is not None and standard_inserter.available
                ):
                    inserter_name = "inserter"
                else:
                    raise ValueError("no currently placeable inserter is available")
                if catalog.strict_entities:
                    for entity_name in (
                        "transport-belt",
                        "steel-chest",
                        "medium-electric-pole",
                    ):
                        entity = catalog.entities.get(entity_name)
                        if entity is None or not entity.available:
                            raise ValueError(
                                f"{entity_name} is not currently placeable"
                            )
                actions, previews, required_items = self._connected_red_science_actions(
                    goal,
                    nodes,
                    candidate,
                    selected,
                    Position.from_dict(power_poles[0].get("position")),
                    inserter_name,
                )
                selected_anchor = candidate
                break
            except ValueError as exc:
                last_layout_error = exc
        else:
            raise ValueError(
                f"no connected layout candidate could be routed: {last_layout_error}"
            )

        packages = make_work_packages(
            actions, catalog, selected_anchor, package_count=2
        )
        estimated_power = sum(
            node.machine_count * node.machine.energy_usage_kw for node in nodes
        )
        verification = VerificationSpec(
            target_item="automation-science-pack",
            target_rate_per_minute=target_rate,
            minimum_rate_per_minute=target_rate * 0.9,
        )
        return PlanRevision(
            plan_id=f"fc-plan-{goal.created_event_id or goal.id}",
            revision=revision,
            goal=GoalSpec(
                **{
                    **goal.to_dict(),
                    "target_item": "automation-science-pack",
                    "target_rate": target_rate,
                }
            ),
            title=goal.title or "Produce automation science",
            summary=(
                f"Connected Nauvis belt layout for {target_rate:g} automation "
                "science per minute "
                f"from registered iron and copper inputs using two worker packages."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required_items),
            acceptance_criteria=(
                "All approved entities, recipes, inserters, belts, and power "
                "poles exist.",
                "Measured automation science production remains at or above "
                f"{target_rate * 0.9:g} per minute.",
                "Both work packages finish without duplicate mutations.",
            ),
            risk=self._assess_risk(
                goal, [(node, selected_anchor, 0) for node in nodes], estimated_power
            ),
            anchor=selected_anchor,
            expected_metrics={
                "automation-science-pack": target_rate,
                "minimum_automation_science_per_minute": target_rate * 0.9,
                "estimated_power_kw": estimated_power,
            },
            planner_version="nauvis-belt-v2",
            input_endpoints=tuple(selected[name] for name in sorted(selected)),
            work_packages=tuple(packages),
            verification=verification,
        )

    def _connected_general_solid_plan(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        anchor: Position,
        revision: int,
        target_item: str,
        target_rate: float,
        endpoints: tuple[InputEndpoint, ...],
        allocations: tuple[InputAllocation, ...],
        nodes: list[ProductionNode],
    ) -> PlanRevision:
        return connected_general_solid_plan(
            self,
            goal,
            snapshot,
            catalog,
            anchor,
            revision,
            target_item,
            target_rate,
            endpoints,
            allocations,
            nodes,
        )

    @staticmethod
    def _verification_targets(
        target_item: str,
        target_rate: float,
        nodes: Iterable[ProductionNode],
    ) -> tuple[VerificationTarget, ...]:
        output_rates = {
            product.name: node.crafts_per_minute * product.amount
            for node in nodes
            for product in node.recipe.products
        }
        order: tuple[str, ...]
        if target_item == "logistic-science-pack":
            order = (
                "logistic-science-pack",
                "iron-gear-wheel",
                "copper-cable",
                "electronic-circuit",
                "transport-belt",
                "inserter",
            )
        elif target_item == "automation-science-pack":
            order = ("automation-science-pack", "iron-gear-wheel")
        else:
            order = (target_item,) + tuple(
                sorted(item for item in output_rates if item != target_item)
            )
        return tuple(
            VerificationTarget(
                item,
                target_rate if item == target_item else output_rates[item],
                (
                    target_rate * 0.9
                    if item == target_item
                    else output_rates[item] * 0.8
                ),
                "final" if item == target_item else "intermediate",
            )
            for item in order
            if item == target_item or item in output_rates
        )

    @staticmethod
    def _require_solid_entities(
        catalog: PrototypeCatalog,
        nodes: Iterable[ProductionNode],
    ) -> None:
        if not catalog.strict_entities:
            return
        resolver = RoleResolver(catalog)
        roles: dict[str, Callable[[], object]] = {
            "transport belt": resolver.belt,
            "solid-item inserter": resolver.inserter,
            "output chest": resolver.chest,
            "compact electric pole": resolver.pole,
        }
        if any(len(node.recipe.ingredients) >= 2 for node in nodes):
            roles["long-handed inserter"] = lambda: resolver.inserter(reach=2)
        missing = []
        for role, resolve in roles.items():
            try:
                resolve()
            except RoleUnavailableError:
                missing.append(role)
        if missing:
            raise ValueError(
                "the solid-item compiler has no currently placeable "
                + ", ".join(missing)
            )

    def _compile_solid_layout(
        self,
        goal: GoalSpec,
        nodes: list[ProductionNode],
        anchor: Position,
        column_spacing: int,
        endpoints: tuple[InputEndpoint, ...],
        allocations: tuple[InputAllocation, ...],
        power_anchor: Position,
        catalog: PrototypeCatalog,
        route_variant: int = 0,
        existing_power_anchors: tuple[Position, ...] = (),
        site_blocked: set[tuple[int, int]] | None = None,
        existing_underground_tunnels: frozenset[tuple[int, int, int]] = frozenset(),
    ) -> tuple[
        Position,
        tuple[PlanAction, ...],
        tuple[dict[str, Any], ...],
        Counter[str],
        tuple[ProductionBlock, ...],
        tuple[MaterialFlow, ...],
    ]:
        return compile_solid_layout(
            self,
            goal,
            nodes,
            anchor,
            column_spacing,
            endpoints,
            allocations,
            power_anchor,
            catalog,
            route_variant,
            existing_power_anchors,
            site_blocked,
            existing_underground_tunnels,
        )

    def external_requirements(
        self,
        catalog: PrototypeCatalog,
        target_item: str,
        target_rate: float,
        terminal_items: set[str] | None = None,
    ) -> dict[str, float]:
        external: dict[str, float] = defaultdict(float)
        terminals = terminal_items or set()

        def expand(item: str, rate: float, path: frozenset[str]) -> None:
            if item in path:
                return
            if item in terminals:
                external[item] += rate
                return
            recipe = catalog.recipe_for_product(item)
            if recipe is None:
                external[item] += rate
                return
            output = sum(
                product.amount * product.probability
                for product in recipe.products
                if product.name == item
            )
            if output <= 0:
                external[item] += rate
                return
            crafts = rate / output
            for ingredient in recipe.ingredients:
                if ingredient.type != "item":
                    raise ValueError(
                        "the Nauvis vertical slice does not support fluid ingredients"
                    )
                expand(ingredient.name, crafts * ingredient.amount, path | {item})

        expand(target_item, target_rate, frozenset())
        return dict(external)

    def _connected_red_science_actions(
        self,
        goal: GoalSpec,
        nodes: list[ProductionNode],
        anchor: Position,
        endpoints: dict[str, InputEndpoint],
        power_anchor: Position,
        inserter_name: str,
    ) -> tuple[list[PlanAction], list[dict[str, Any]], Counter[str]]:
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required: Counter[str] = Counter()
        occupied: set[tuple[int, int]] = set()
        action_by_position: dict[tuple[int, int], str] = {}
        entity_by_position: dict[tuple[int, int], str] = {}

        def add(
            entity: str,
            item: str,
            position: Position,
            direction: int,
            role: str,
            recipe: str = "",
            depends_on: Iterable[str] = (),
        ) -> str:
            return _append_red_science_action(
                goal, actions, previews, required, occupied,
                action_by_position, entity_by_position, entity, item,
                position, direction, role, recipe, depends_on,
            )

        node_by_recipe = {node.recipe.name: node for node in nodes}
        gear_node = node_by_recipe.get("iron-gear-wheel")
        science_node = node_by_recipe.get("automation-science-pack")
        if gear_node is None or science_node is None:
            raise ValueError(
                "automation science graph is missing its gear or science recipe"
            )
        gear_center = Position(round(anchor.x), round(anchor.y))
        science_y = round(anchor.y) + 12
        science_centers = [
            Position(round(anchor.x) + index * 7, science_y)
            for index in range(science_node.machine_count)
        ]

        gear_machine = add(
            gear_node.machine.name,
            gear_node.machine.item,
            gear_center,
            0,
            "machine:iron-gear-wheel",
            "iron-gear-wheel",
        )
        gear_input = gear_center.offset(0, -3)
        add(
            "transport-belt",
            "transport-belt",
            gear_input,
            Direction.EAST,
            "input:iron-plate",
        )
        add(
            inserter_name,
            inserter_name,
            gear_center.offset(0, -2),
            Direction.NORTH,
            "feed:iron-gear-wheel",
            depends_on=(gear_machine,),
        )
        gear_output_inserter = add(
            inserter_name,
            inserter_name,
            gear_center.offset(0, 2),
            Direction.NORTH,
            "output:iron-gear-wheel",
            depends_on=(gear_machine,),
        )
        gear_chest = add(
            "steel-chest",
            "steel-chest",
            gear_center.offset(0, 3),
            0,
            "buffer:iron-gear-wheel",
            depends_on=(gear_output_inserter,),
        )
        gear_feed_inserter = add(
            inserter_name,
            inserter_name,
            gear_center.offset(0, 4),
            Direction.NORTH,
            "source:iron-gear-wheel",
            depends_on=(gear_chest,),
        )

        last_science_x = science_centers[-1].x
        for center in science_centers:
            machine = add(
                science_node.machine.name,
                science_node.machine.item,
                center,
                0,
                "machine:automation-science-pack",
                "automation-science-pack",
            )
            add(
                "transport-belt",
                "transport-belt",
                center.offset(0, -3),
                Direction.EAST,
                "input:iron-gear-wheel",
            )
            add(
                "transport-belt",
                "transport-belt",
                center.offset(0, 3),
                Direction.EAST,
                "input:copper-plate",
            )
            add(
                inserter_name,
                inserter_name,
                center.offset(0, -2),
                Direction.NORTH,
                "feed:iron-gear-wheel",
                depends_on=(machine,),
            )
            add(
                inserter_name,
                inserter_name,
                center.offset(0, 2),
                Direction.SOUTH,
                "feed:copper-plate",
                depends_on=(machine,),
            )
            output = add(
                inserter_name,
                inserter_name,
                center.offset(2, 0),
                Direction.WEST,
                "output:automation-science-pack",
                depends_on=(machine,),
            )
            add(
                "steel-chest",
                "steel-chest",
                center.offset(3, 0),
                0,
                "output-buffer:automation-science-pack",
                depends_on=(output,),
            )
        for x in range(round(science_centers[0].x), round(last_science_x) + 1):
            add(
                "transport-belt",
                "transport-belt",
                Position(x, science_y - 3),
                Direction.EAST,
                "input:iron-gear-wheel",
            )
            add(
                "transport-belt",
                "transport-belt",
                Position(x, science_y + 3),
                Direction.EAST,
                "input:copper-plate",
            )

        blocked = site_blocker_tiles(goal.constraints.get("site_blockers") or [])
        blocked.update(occupied)
        iron_source = self._add_endpoint_route(
            add,
            endpoints["iron-plate"],
            gear_input,
            "iron-plate",
            blocked,
            inserter_name,
        )
        self._add_planned_chest_route(
            add,
            gear_center.offset(0, 3),
            gear_center.offset(0, 5),
            Position(science_centers[0].x, science_y - 3),
            "iron-gear-wheel",
            blocked,
            gear_feed_inserter,
        )
        copper_source = self._add_endpoint_route(
            add,
            endpoints["copper-plate"],
            Position(science_centers[0].x, science_y + 3),
            "copper-plate",
            blocked,
            inserter_name,
        )

        def add_pole_chain(target: Position) -> None:
            for point in straight_pole_chain(power_anchor, target, 6):
                placed = False
                for offset_x, offset_y in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
                    try:
                        add(
                            "medium-electric-pole",
                            "medium-electric-pole",
                            point.offset(offset_x, offset_y),
                            0,
                            "power",
                        )
                        placed = True
                        break
                    except ValueError:
                        continue
                if not placed:
                    raise ValueError(
                        "could not place a collision-free power pole near "
                        f"{point.x},{point.y}"
                    )

        add_pole_chain(gear_center.offset(3, 1))
        add_pole_chain(iron_source.offset(0, -2))
        add_pole_chain(copper_source.offset(0, 2))
        add_pole_chain(science_centers[0].offset(-3, 0))
        for center in science_centers:
            add(
                "medium-electric-pole",
                "medium-electric-pole",
                center.offset(-3, 0),
                0,
                "power",
            )
        add(
            "medium-electric-pole",
            "medium-electric-pole",
            science_centers[-1].offset(4, 0),
            0,
            "power",
        )
        return actions, previews, required

    @staticmethod
    def _add_endpoint_route(
        add: BuildEmitter,
        endpoint: InputEndpoint,
        goal: Position,
        item: str,
        blocked: set[tuple[int, int]],
        inserter_name: str,
    ) -> Position:
        source = endpoint.position
        choices = [
            (
                Position(source.x + 1, source.y),
                Position(source.x + 2, source.y),
                Direction.WEST,
            ),
            (
                Position(source.x - 1, source.y),
                Position(source.x - 2, source.y),
                Direction.EAST,
            ),
            (
                Position(source.x, source.y + 1),
                Position(source.x, source.y + 2),
                Direction.NORTH,
            ),
            (
                Position(source.x, source.y - 1),
                Position(source.x, source.y - 2),
                Direction.SOUTH,
            ),
        ]
        for inserter_position, start, direction in choices:
            if (
                position_tile(inserter_position) in blocked
                or position_tile(start) in blocked
            ):
                continue
            path = bounded_path(start, goal, blocked - {position_tile(goal)}, 160)
            if path:
                source_action = add(
                    inserter_name,
                    inserter_name,
                    inserter_position,
                    direction,
                    f"endpoint:{item}",
                )
                add_belt_path(add, path, f"route:{item}", source_action)
                blocked.add(position_tile(inserter_position))
                blocked.update(position_tile(position) for position in path)
                return Position(
                    math.floor(inserter_position.x) + 0.5,
                    math.floor(inserter_position.y) + 0.5,
                )
        raise ValueError(
            f"could not route {item} from registered endpoint {endpoint.id}"
        )

    @staticmethod
    def _add_planned_chest_route(
        add: BuildEmitter,
        chest: Position,
        start: Position,
        goal: Position,
        item: str,
        blocked: set[tuple[int, int]],
        source_action: str,
    ) -> None:
        path = bounded_path(
            start, goal, blocked - {position_tile(goal), position_tile(start)}, 160
        )
        if not path:
            raise ValueError(f"could not route intermediate {item}")
        add_belt_path(add, path, f"route:{item}", source_action)
        blocked.update(position_tile(position) for position in path)

    def _production_graph(
        self,
        catalog: PrototypeCatalog,
        target_item: str,
        target_rate: float,
        surface: str,
        terminal_items: set[str] | None = None,
    ) -> list[ProductionNode]:
        recipes_by_name: dict[str, RecipeSpec] = {}
        crafts_by_recipe: dict[str, float] = defaultdict(float)
        expansion_order: list[str] = []
        terminals = terminal_items or set()

        def expand(
            item_name: str, amount_per_minute: float, depth: int, path: frozenset[str]
        ) -> None:
            if depth > 16:
                raise ValueError(
                    f"recipe graph exceeds the supported depth at {item_name}"
                )
            if item_name in path:
                raise ValueError(f"cyclic recipe dependency at {item_name}")
            if item_name in terminals:
                return
            recipe = catalog.recipe_for_product(item_name)
            if recipe is None:
                return
            if recipe.category in {
                "smelting",
                "chemistry",
                "oil-processing",
                "recycling",
                "metallurgy",
            }:
                raise ValueError(
                    f"{recipe.name} uses unsupported recipe category {recipe.category}"
                )
            if len(recipe.ingredients) > 8:
                raise ValueError(
                    f"{recipe.name} has {len(recipe.ingredients)} ingredients; "
                    "at most eight are supported"
                )
            if any(ingredient.type != "item" for ingredient in recipe.ingredients):
                raise ValueError(f"{recipe.name} has fluid ingredients")
            if len(recipe.products) != 1:
                raise ValueError(f"{recipe.name} has byproducts")
            if (
                recipe.products[0].type != "item"
                or recipe.products[0].probability != 1.0
            ):
                raise ValueError(
                    f"{recipe.name} has a probabilistic or non-item product"
                )
            if any(token in recipe.name for token in ("recycling", "scrap-recycling")):
                raise ValueError(f"{recipe.name} is a recycling recipe")
            output = sum(
                product.amount * product.probability
                for product in recipe.products
                if product.name == item_name
            )
            if output <= 0:
                return
            crafts_per_minute = amount_per_minute / output
            if recipe.name not in recipes_by_name:
                recipes_by_name[recipe.name] = recipe
                expansion_order.append(recipe.name)
            crafts_by_recipe[recipe.name] += crafts_per_minute
            next_path = path | {item_name}
            for ingredient in recipe.ingredients:
                ingredient_rate = crafts_per_minute * ingredient.amount
                expand(ingredient.name, ingredient_rate, depth + 1, next_path)

        expand(target_item, target_rate, 0, frozenset())
        return [
            ProceduralPlanner.size_solid_node(
                catalog,
                recipes_by_name[recipe_name],
                crafts_by_recipe[recipe_name],
                surface,
            )
            for recipe_name in reversed(expansion_order)
        ]

    @staticmethod
    def size_solid_node(
        catalog: PrototypeCatalog,
        recipe: RecipeSpec,
        crafts_per_minute: float,
        surface: str,
    ) -> ProductionNode:
        """Choose the machine and machine count for one solid recipe.

        Every candidate comes from the live catalog by crafting category. An
        electric machine is preferred over a fuel-burning one; among those,
        the choice that overshoots the requested rate least wins.
        """
        ingredient_rates = sorted(
            (
                crafts_per_minute * ingredient.amount
                for ingredient in recipe.ingredients
            ),
            reverse=True,
        )
        port_capacities = (
            (120.0,) * len(ingredient_rates)
            if len(ingredient_rates) > 5
            else (
                120.0 * 2,
                60.0,
                120.0 * 2,
                60.0,
                120.0,
            )
        )
        handling_count = max(
            (
                math.ceil(rate / port_capacities[index])
                for index, rate in enumerate(ingredient_rates)
            ),
            default=1,
        )
        output_rate = crafts_per_minute * recipe.products[0].amount
        handling_count = max(handling_count, math.ceil(output_rate / (120.0 * 3)))
        machine_options: dict[str, MachineSpec] = {}
        for category in recipe.all_categories:
            try:
                candidates = catalog.machines_for_category(category, surface)
            except ValueError:
                if len(recipe.all_categories) == 1:
                    raise
                continue
            for machine in candidates:
                if (
                    machine.entity_type in {"assembling-machine", "furnace", ""}
                    and not machine.hidden
                    and machine.fixed_recipe in {"", recipe.name}
                ):
                    machine_options[machine.name] = machine
        if not machine_options:
            raise ValueError(f"{recipe.name} requires an unsupported machine type")
        standard = {
            name: machine
            for name, machine in machine_options.items()
            if (machine.width, machine.height) == (3, 3)
        }
        # The compact templates are drawn around a 3x3 machine, so one of
        # that size is used whenever the recipe allows it.
        machine_options = standard or machine_options
        machine, machine_count = min(
            (
                (
                    machine,
                    max(
                        1,
                        handling_count,
                        math.ceil(
                            crafts_per_minute
                            * recipe.energy
                            / (60 * machine.crafting_speed)
                        ),
                    ),
                )
                for machine in machine_options.values()
            ),
            key=lambda value: (
                value[0].burns_fuel,
                round(
                    value[1]
                    * 60
                    * value[0].crafting_speed
                    / recipe.energy
                    * recipe.products[0].amount
                    - output_rate,
                    9,
                ),
                value[1],
                value[1] * value[0].energy_usage_kw,
                value[0].name,
            ),
        )
        if len(recipe.ingredients) >= 2 and catalog.strict_entities:
            try:
                RoleResolver(catalog).inserter(reach=2)
            except RoleUnavailableError as exc:
                raise ValueError(
                    f"{recipe.name} requires a currently placeable "
                    "long-handed inserter"
                ) from exc
        return ProductionNode(recipe, machine, crafts_per_minute, machine_count)

    @staticmethod
    def _layout_nodes(
        nodes: list[ProductionNode],
        anchor: Position,
        surface: str,
    ) -> list[tuple[ProductionNode, Position, int]]:
        placements: list[tuple[ProductionNode, Position, int]] = []
        cursor_y = anchor.y
        platform = "platform" in surface
        row_gap = 2 if platform else 4
        for node in nodes:
            columns = min(8, max(1, math.ceil(math.sqrt(node.machine_count))))
            for index in range(node.machine_count):
                column = index % columns
                row = index // columns
                x = anchor.x + column * (node.machine.width + 3)
                y = cursor_y + row * (node.machine.height + row_gap)
                placements.append((node, Position(x, y), 0))
            rows = math.ceil(node.machine_count / columns)
            cursor_y += rows * (node.machine.height + row_gap) + 5
        return placements

    @staticmethod
    def _actions_for_layout(
        goal: GoalSpec,
        placements: list[tuple[ProductionNode, Position, int]],
    ) -> tuple[list[PlanAction], list[dict[str, Any]], Counter[str]]:
        actions: list[PlanAction] = []
        previews: list[dict[str, Any]] = []
        required_items: Counter[str] = Counter()
        occupied: set[tuple[float, float]] = set()

        def add_build(
            entity: str,
            item: str,
            position: Position,
            direction: int,
            role: str,
            recipe: str = "",
        ) -> None:
            key = (position.x, position.y)
            if key in occupied:
                return
            occupied.add(key)
            index = len(actions)
            build_id = f"build-{index}-{entity}"
            required_items[item] += 1
            payload: dict[str, Any] = {
                "entity": entity,
                "item": item,
                "position": position.to_dict(),
                "direction": direction,
                "owner_player": goal.player_index,
            }
            if recipe:
                payload["recipe"] = recipe
            actions.append(
                PlanAction(
                    id=build_id,
                    type="build",
                    description=f"Build {entity}"
                    + (f" for {recipe}." if recipe else "."),
                    payload=payload,
                    preconditions=(
                        "approved_revision",
                        "reserved_area",
                        "reserved_item",
                    ),
                    idempotency_key=f"{goal.id}:{build_id}",
                )
            )
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": direction,
                    "role": role,
                }
            )

        for index, (node, position, direction) in enumerate(placements):
            add_build(
                node.machine.name,
                node.machine.item,
                position,
                direction,
                f"recipe:{node.recipe.name}",
                node.recipe.name,
            )
            edge = math.ceil(node.machine.height / 2)
            has_fluids = any(
                item.type == "fluid" for item in node.recipe.ingredients
            ) or any(item.type == "fluid" for item in node.recipe.products)
            if has_fluids:
                add_build(
                    "pipe", "pipe", position.offset(0, edge + 1), 0, "fluid-routing"
                )
                add_build(
                    "pipe", "pipe", position.offset(1, edge + 1), 0, "fluid-routing"
                )
            else:
                input_belt = position.offset(0, edge + 2)
                output_belt = position.offset(0, -(edge + 2))
                add_build(
                    "transport-belt",
                    "transport-belt",
                    input_belt,
                    Direction.EAST,
                    "input-belt",
                )
                add_build(
                    "transport-belt",
                    "transport-belt",
                    output_belt,
                    Direction.EAST,
                    "output-belt",
                )
                add_build(
                    "inserter",
                    "inserter",
                    position.offset(0, edge + 1),
                    0,
                    "input-inserter",
                )
                add_build(
                    "inserter",
                    "inserter",
                    position.offset(0, -(edge + 1)),
                    Direction.SOUTH,
                    "output-inserter",
                )
            if "platform" not in goal.surface and index % 2 == 0:
                add_build(
                    "small-electric-pole",
                    "small-electric-pole",
                    position.offset(math.ceil(node.machine.width / 2) + 1, 0),
                    0,
                    "power",
                )
        rows: dict[tuple[str, float], list[tuple[ProductionNode, Position]]] = (
            defaultdict(list)
        )
        for node, position, _ in placements:
            rows[(node.recipe.name, position.y)].append((node, position))
        for row in rows.values():
            if len(row) < 2:
                continue
            row.sort(key=lambda value: value[1].x)
            node = row[0][0]
            left = math.floor(row[0][1].x)
            right = math.ceil(row[-1][1].x)
            edge = math.ceil(node.machine.height / 2)
            has_fluids = any(
                item.type == "fluid" for item in node.recipe.ingredients
            ) or any(item.type == "fluid" for item in node.recipe.products)
            for x in range(left, right + 1):
                if has_fluids:
                    add_build(
                        "pipe",
                        "pipe",
                        Position(x, row[0][1].y + edge + 1),
                        0,
                        "fluid-routing",
                    )
                else:
                    add_build(
                        "transport-belt",
                        "transport-belt",
                        Position(x, row[0][1].y + edge + 2),
                        2,
                        "input-belt",
                    )
                    add_build(
                        "transport-belt",
                        "transport-belt",
                        Position(x, row[0][1].y - edge - 2),
                        2,
                        "output-belt",
                    )
        return actions, previews, required_items

    @staticmethod
    def _assess_risk(
        goal: GoalSpec,
        placements: list[tuple[ProductionNode, Position, int]],
        estimated_power: float,
    ) -> RiskAssessment:
        reasons: list[str] = []
        level = RiskLevel.LOW
        if len(placements) > 50:
            level = RiskLevel.MEDIUM
            reasons.append("The plan places more than 50 production entities.")
        if estimated_power > 20_000:
            level = RiskLevel.MEDIUM
            reasons.append("Estimated power demand exceeds 20 MW.")
        if goal.constraints.get("allow_deconstruction"):
            level = RiskLevel.HIGH
            reasons.append("The goal permits deconstruction or replacement.")
        if goal.constraints.get("cross_surface"):
            level = RiskLevel.HIGH
            reasons.append("The goal changes inter-surface logistics.")
        return RiskAssessment(
            level=level,
            reasons=tuple(reasons),
            requires_reapproval=level in {RiskLevel.HIGH, RiskLevel.CRITICAL},
        )

    @staticmethod
    def _fallback_plan(
        goal: GoalSpec,
        anchor: Position,
        revision: int,
        target_item: str,
        target_rate: float,
    ) -> PlanRevision:
        entity = fallback_entity(target_item, goal.surface)
        previews: list[dict[str, Any]] = []
        actions: list[PlanAction] = []
        for index in range(2):
            position = anchor.offset(index * 4, 0)
            action_id = f"build-{index}-{entity}"
            previews.append(
                {
                    "name": entity,
                    "position": position.to_dict(),
                    "direction": 0,
                    "role": "fallback",
                }
            )
            actions.append(
                PlanAction(
                    id=action_id,
                    type="build",
                    description=f"Build {entity} for {target_item}.",
                    payload={
                        "entity": entity,
                        "item": entity,
                        "position": position.to_dict(),
                        "direction": 0,
                        "owner_player": goal.player_index,
                    },
                    idempotency_key=f"{goal.id}:{action_id}",
                )
            )
        return PlanRevision(
            plan_id=f"fc-plan-{goal.created_event_id or goal.id}",
            revision=revision,
            goal=GoalSpec(
                **{
                    **goal.to_dict(),
                    "target_item": target_item,
                    "target_rate": target_rate,
                }
            ),
            title=goal.title or f"Build capacity for {target_item}",
            summary=(
                "The live prototype catalog did not contain the complete recipe "
                "chain; this is a bounded starter layout."
            ),
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items={entity: 2},
            acceptance_criteria=(
                f"Two {entity} entities are placed and available for configuration.",
            ),
            risk=RiskAssessment(
                RiskLevel.MEDIUM, ("Recipe-chain data was incomplete.",), False
            ),
            anchor=anchor,
            expected_metrics={target_item: target_rate},
        )


def add_belt_path(
    add: BuildEmitter,
    path: list[Position],
    role: str,
    source_action: str,
) -> None:
    previous_action = source_action
    for index, position in enumerate(path):
        if index + 1 < len(path):
            direction = direction_between(
                position_tile(position), position_tile(path[index + 1])
            )
        elif index > 0:
            direction = direction_between(
                position_tile(path[index - 1]), position_tile(position)
            )
        else:
            direction = Direction.EAST
        previous_action = add(
            "transport-belt",
            "transport-belt",
            position,
            direction,
            role,
            depends_on=(previous_action,),
        )


def infer_target_item(text: str) -> str:
    normalized = text.lower()
    aliases = {
        "red science": "automation-science-pack",
        "automation science": "automation-science-pack",
        "green science": "logistic-science-pack",
        "logistic science": "logistic-science-pack",
        "blue science": "chemical-science-pack",
        "chemical science": "chemical-science-pack",
        "purple science": "production-science-pack",
        "production science": "production-science-pack",
        "yellow science": "utility-science-pack",
        "utility science": "utility-science-pack",
        "space science": "space-science-pack",
        "metallurgic science": "metallurgic-science-pack",
        "electromagnetic science": "electromagnetic-science-pack",
        "agricultural science": "agricultural-science-pack",
        "cryogenic science": "cryogenic-science-pack",
        "promethium science": "promethium-science-pack",
        "iron plate": "iron-plate",
        "copper plate": "copper-plate",
        "steel": "steel-plate",
        "processing unit": "processing-unit",
        "low density structure": "low-density-structure",
        "rocket fuel": "rocket-fuel",
    }
    for phrase, item in aliases.items():
        if phrase in normalized:
            return item
    item_match = re.search(
        r"(?:produce|make|build|expand)\s+([a-z][a-z0-9 -]{2,40})", normalized
    )
    if item_match:
        return item_match.group(1).strip().replace(" ", "-")
    return "automation-science-pack"


def infer_target_rate(text: str) -> float:
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:\/\s*m|spm|per\s+minute)", text.lower())
    return float(match.group(1)) if match else 0.0


def select_anchor(goal: GoalSpec, snapshot: WorldSnapshot) -> Position:
    player = next(
        (item for item in snapshot.players if item.index == goal.player_index), None
    )
    if player is None and snapshot.players:
        player = snapshot.players[0]
    position = player.position if player else Position(0, 0)
    grid = 2 if "platform" not in goal.surface else 1
    offset_x = float(goal.constraints.get("anchor_offset_x", 0))
    offset_y = float(goal.constraints.get("anchor_offset_y", 0))
    return Position(
        round((position.x + 16 + offset_x) / grid) * grid,
        round((position.y + offset_y) / grid) * grid,
    )


def _append_red_science_action(
    goal: GoalSpec,
    actions: list[PlanAction],
    previews: list[dict[str, Any]],
    required: Counter[str],
    occupied: set[tuple[int, int]],
    action_by_position: dict[tuple[int, int], str],
    entity_by_position: dict[tuple[int, int], str],
    entity: str,
    item: str,
    position: Position,
    direction: int,
    role: str,
    recipe: str = "",
    depends_on: Iterable[str] = (),
) -> str:
    position = Position(
        math.floor(position.x) + 0.5,
        math.floor(position.y) + 0.5,
    )
    key = position_tile(position)
    if key in occupied:
        if entity_by_position[key] != entity:
            raise ValueError(
                f"layout collision at {key[0]},{key[1]}: "
                f"{entity_by_position[key]} conflicts with {entity}"
            )
        return action_by_position[key]
    action_id = f"build-{len(actions)}-{entity}"
    payload: dict[str, Any] = {
        "entity": entity,
        "item": item,
        "position": position.to_dict(),
        "direction": direction,
        "owner_player": goal.player_index,
    }
    if recipe:
        payload["recipe"] = recipe
    actions.append(PlanAction(
        id=action_id,
        type="build",
        description=f"Build {entity}" + (f" for {recipe}." if recipe else "."),
        payload=payload,
        preconditions=("approved_revision", "reserved_area", "reserved_item"),
        depends_on=tuple(depends_on),
        idempotency_key=f"{goal.id}:{action_id}",
    ))
    previews.append({
        "name": entity,
        "position": position.to_dict(),
        "direction": direction,
        "role": role,
    })
    required[item] += 1
    occupied.add(key)
    action_by_position[key] = action_id
    entity_by_position[key] = entity
    return action_id


def fallback_entity(target_item: str, surface: str) -> str:
    if "platform" in surface:
        return "crusher"
    if "agricultural" in target_item or surface == "gleba":
        return "biochamber"
    if target_item in {"iron-plate", "copper-plate", "steel-plate"}:
        return "electric-furnace"
    if target_item in {"plastic-bar", "sulfur", "sulfuric-acid"}:
        return "chemical-plant"
    return "assembling-machine-2"

