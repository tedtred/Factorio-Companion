from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any

from factorio_companion.contracts.models.topology import (
    PlanSketch,
    ValidationIssue,
)
from factorio_companion.domain.gameplay import (
    FluidEndpoint,
    GoalSpec,
    InputEndpoint,
    RiskAssessment,
)
from factorio_companion.domain.planning import (
    FluidAllocation,
    InputAllocation,
    MaterialFlow,
    PlanAction,
    PlanRevision,
    VerificationSpec,
    VerificationTarget,
)
from factorio_companion.domain.technology import (
    CapabilitySnapshot,
)

from .capability_coverage import generic_recipe_supported
from .foreman_tools import reject_geometry_payload
from .geometry.fluid_routing import (
    FluidRouteRequest,
    compile_fluid_pipe_routes,
    fluid_connection_points,
)
from .geometry.routing import (
    position_tile as _tile,
)
from .geometry.routing import (
    site_blocker_tiles as _site_blocker_tiles,
)
from .models import Direction, Position, WorldSnapshot
from .planning.catalog import (
    MachineSpec,
    PrototypeCatalog,
    RecipeIngredient,
    RecipeSpec,
)
from .planning.compact import (
    COMPACT_MIXED_PLANNER_VERSION,
    CompactSolidProductionCompiler,
)
from .planning.fluid_allocations import allocate_fluid_endpoints
from .planning.kernel import ProceduralPlanner
from .planning.kernel import select_anchor as _select_anchor
from .planning.packages import make_work_packages as _make_work_packages
from .planning.recipe_solver import (
    FluidSupply,
    ProductionSolution,
    ProductionSolverError,
    solve_production,
)
from .planning.roles import RoleUnavailableError, bind_roles
from .planning.types import ProductionNode


@dataclass(frozen=True)
class GenericProductionGraph:
    nodes: tuple[ProductionNode, ...]
    item_requirements: dict[str, float]
    fluid_requirements: dict[str, float]
    solution: ProductionSolution | None = None


class CompactMixedProductionCompiler:
    """Compile mixed registered-source graphs through one complete IR."""

    id = COMPACT_MIXED_PLANNER_VERSION

    def __init__(self, catalog: PrototypeCatalog):
        self.catalog = catalog
        self.compiler = CompactSolidProductionCompiler()

    def compile(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        graph: GenericProductionGraph,
        item_endpoints: tuple[InputEndpoint, ...],
        item_allocations: tuple[InputAllocation, ...],
        fluid_endpoints: tuple[FluidEndpoint, ...],
        fluid_allocations: tuple[FluidAllocation, ...],
        *,
        revision: int,
        planner_workers: int | None = None,
    ) -> PlanRevision:
        targets: list[VerificationTarget] = []
        for node in graph.nodes:
            product = next(
                (
                    value
                    for value in node.recipe.products
                    if value.type == "item"
                ),
                None,
            )
            if product is None:
                raise ValueError(
                    f"{node.recipe.name} has no primary item output"
                )
            rate = node.crafts_per_minute * product.amount
            is_final = product.name == goal.target_item
            targets.append(
                VerificationTarget(
                    product.name,
                    rate,
                    rate * (0.9 if is_final else 0.8),
                    "final" if is_final else "intermediate",
                )
            )
        targets.sort(
            key=lambda value: (
                value.role != "intermediate",
                value.item,
            )
        )
        return self.compiler.compile(
            goal,
            snapshot,
            self.catalog,
            list(graph.nodes),
            item_endpoints,
            tuple(item_allocations),
            _select_anchor(goal, snapshot),
            revision,
            verification_targets=tuple(targets),
            risk=RiskAssessment(),
            fluid_endpoints=fluid_endpoints,
            fluid_allocations=fluid_allocations,
            compiler_version=self.id,
            planner_workers=(
                planner_workers
                if planner_workers is not None
                else (
                    int(goal.constraints["planner_workers"])
                    if goal.constraints.get("planner_workers") is not None
                    else None
                )
            ),
        )


def validate_generic_topology(
    sketch: PlanSketch,
    capabilities: CapabilitySnapshot,
    catalog_payload: dict[str, Any],
    *,
    material_source_ids: Iterable[str] = (),
) -> tuple[ValidationIssue, ...]:
    issues: list[ValidationIssue] = []
    try:
        reject_geometry_payload(sketch.to_dict())
    except ValueError as exc:
        issues.append(
            ValidationIssue(
                "forbidden_geometry",
                str(exc),
                path="sketch",
                repair_options=("remove_geometry", "choose_zone"),
            )
        )
        return tuple(issues)
    if sketch.sketch_schema < 2:
        issues.append(
            ValidationIssue(
                "legacy_topology",
                "AI-composed production requires topology schema 2.",
                path="sketch_schema",
                repair_options=("emit_schema_2",),
            )
        )
    if (
        sketch.capability_fingerprint
        and sketch.capability_fingerprint != capabilities.fingerprint
    ):
        issues.append(
            ValidationIssue(
                "stale_capabilities",
                "The force capability fingerprint changed after the draft.",
                path="capability_fingerprint",
                repair_options=("inspect_capabilities", "redraft"),
            )
        )

    block_ids: set[str] = set()
    for index, block in enumerate(sketch.topology_blocks):
        if not block.id:
            issues.append(
                ValidationIssue(
                    "missing_block_id",
                    "Every topology block requires a stable ID.",
                    path=f"blocks[{index}].id",
                    repair_options=("assign_block_id",),
                )
            )
        elif block.id in block_ids:
            issues.append(
                ValidationIssue(
                    "duplicate_block_id",
                    f"Topology block ID {block.id} is duplicated.",
                    block.id,
                    f"blocks[{index}].id",
                    ("rename_block",),
                )
            )
        block_ids.add(block.id)
        target = block.target_item or block.recipe
        recipe = next(
            (
                value
                for value in catalog_payload.get("recipes", [])
                if str(value.get("name", "")) == (block.recipe or target)
            ),
            None,
        )
        if target and target not in capabilities.recipes:
            issues.append(
                ValidationIssue(
                    "unavailable_recipe",
                    f"Recipe {target} is not currently unlocked.",
                    block.id,
                    f"blocks[{index}].target_item",
                    ("choose_unlocked_recipe", "propose_research_stage"),
                )
            )
        if recipe is not None:
            supported, reason = generic_recipe_supported(
                recipe,
                catalog_payload,
            )
            if not supported:
                issues.append(
                    ValidationIssue(
                        "unsupported_recipe_mechanic",
                        reason,
                        block.id,
                        f"blocks[{index}].recipe",
                        ("choose_supported_recipe", "use_special_capability"),
                    )
                )

    flow_ids: set[str] = set()
    source_ids = block_ids | {
        str(value)
        for value in material_source_ids
        if str(value)
    }
    for index, flow in enumerate(sketch.topology_flows):
        if not flow.id or flow.id in flow_ids:
            issues.append(
                ValidationIssue(
                    "invalid_flow_id",
                    "Every topology flow requires a unique stable ID.",
                    flow.id,
                    f"flows[{index}].id",
                    ("assign_flow_id",),
                )
            )
        flow_ids.add(flow.id)
        if flow.source_id and flow.source_id not in source_ids:
            issues.append(
                ValidationIssue(
                    "missing_flow_source",
                    f"Flow {flow.id} references unknown source {flow.source_id}.",
                    flow.id,
                    f"flows[{index}].source_id",
                    ("inspect_material_sources", "change_source"),
                )
            )
        if flow.target_id and flow.target_id not in block_ids:
            issues.append(
                ValidationIssue(
                    "missing_flow_target",
                    f"Flow {flow.id} references unknown target {flow.target_id}.",
                    flow.id,
                    f"flows[{index}].target_id",
                    ("change_target",),
                )
            )
    return tuple(issues)


class GenericProductionCompiler:
    id = "generic-production-v1"

    def __init__(
        self,
        catalog: PrototypeCatalog,
        procedural_planner: Any,
    ):
        self.catalog = catalog
        self.procedural_planner = procedural_planner

    def graph(
        self,
        target: str,
        target_rate: float,
        surface: str,
        *,
        item_terminals: set[str],
        fluid_terminals: set[str] | Mapping[str, FluidSupply],
        recipe_overrides: Mapping[str, str] | None = None,
    ) -> GenericProductionGraph:
        """Solve the recipe graph for one target from live prototype data.

        Recipes, yields, machines and fuel all come from the catalog the
        running game exported, so a modded item is planned the same way as a
        vanilla one. Chance products are planned at their average yield and
        fluid ingredients are matched to a supply inside their temperature
        window.
        """
        supplies = (
            dict(fluid_terminals)
            if isinstance(fluid_terminals, Mapping)
            else {name: FluidSupply() for name in fluid_terminals}
        )
        target_recipe = self.catalog.recipe_for_product(target)
        target_kind = next(
            (
                product.type
                for product in (target_recipe.products if target_recipe else ())
                if product.name == target
            ),
            "fluid" if target in self.catalog.fluids else "item",
        )
        if target_kind == "fluid" and target not in supplies:
            raise ValueError(
                f"registered fluid endpoint required for {target}: "
                f"{target_rate:g}/min"
            )
        try:
            solution = solve_production(
                self.catalog,
                {(target_kind, target): target_rate},
                item_terminals=item_terminals,
                fluid_terminals=supplies,
                craft_fluids=False,
                recipe_overrides=recipe_overrides,
            )
        except ProductionSolverError as exc:
            raise ValueError(str(exc)) from exc

        item_requirements: dict[str, float] = defaultdict(float)
        for name, rate in solution.item_imports.items():
            item_requirements[name] += rate
        nodes: list[ProductionNode] = []
        for recipe in solution.recipes:
            primary = solution.primary_products[recipe.name][1]
            recipe_crafts = solution.crafts_per_minute[recipe.name]
            layout_recipe = self._layout_recipe(recipe, primary)
            if solution.fluid_imports:
                machine = self.catalog.machine_for_recipe(recipe, surface)
                count = max(
                    1,
                    math.ceil(
                        solution.exact_crafts_per_minute[recipe.name]
                        * Fraction(str(recipe.energy))
                        / (60 * Fraction(str(machine.crafting_speed)))
                    ),
                )
            else:
                sized = ProceduralPlanner.size_solid_node(
                    self.catalog,
                    layout_recipe,
                    recipe_crafts,
                    surface,
                )
                machine, count = sized.machine, sized.machine_count
            if machine.entity_type not in {
                "",
                "assembling-machine",
                "furnace",
                "rocket-silo",
            }:
                raise ValueError(
                    f"{recipe.name} requires specialized machine type "
                    f"{machine.entity_type}"
                )
            if machine.burns_fuel:
                fuel, fuel_rate = self._fuel_supply(
                    machine,
                    count,
                    item_terminals,
                )
                item_requirements[fuel] += fuel_rate
                layout_recipe = replace(
                    layout_recipe,
                    ingredients=(
                        *layout_recipe.ingredients,
                        RecipeIngredient(fuel, fuel_rate / recipe_crafts),
                    ),
                )
            self._require_generic_recipe(layout_recipe, primary)
            nodes.append(
                ProductionNode(layout_recipe, machine, recipe_crafts, count)
            )
        return GenericProductionGraph(
            tuple(nodes),
            dict(sorted(item_requirements.items())),
            dict(sorted(solution.fluid_imports.items())),
            solution,
        )

    @staticmethod
    def _layout_recipe(recipe: RecipeSpec, primary: str) -> RecipeSpec:
        """The recipe as the layout engine sees it.

        A chance or ranged primary product becomes one deterministic product
        at its average yield, which is what belts and inserters have to carry.
        Any other product is a byproduct and stays listed for the checks.
        """
        products = []
        for product in recipe.products:
            if product.name == primary:
                products.insert(
                    0,
                    replace(
                        product,
                        amount=sum(
                            value.expected_amount
                            for value in recipe.products
                            if value.name == primary
                        ),
                        probability=1.0,
                        amount_min=None,
                        amount_max=None,
                        extra_count_fraction=0.0,
                    ),
                )
                break
        products.extend(
            product for product in recipe.products if product.name != primary
        )
        return replace(recipe, products=tuple(products))

    def _fuel_supply(
        self,
        machine: MachineSpec,
        machine_count: int,
        item_terminals: Iterable[str],
    ) -> tuple[str, float]:
        """Fuel item and rate per minute for fuel-burning machines.

        Fuel is delivered like any other ingredient: an inserter feeds it
        from a belt, so the plan needs a registered input that carries it.
        """
        terminals = set(item_terminals)
        accepted = self.catalog.fuels_for(machine)
        fuel = next((item for item in accepted if item.name in terminals), None)
        if fuel is None:
            examples = ", ".join(item.name for item in accepted[-3:]) or "a fuel item"
            raise ValueError(
                f"{machine.name} burns fuel and no electric machine for this "
                f"recipe is unlocked; register an input chest of fuel "
                f"({examples}) or research an electric machine"
            )
        if machine.energy_usage_kw <= 0:
            raise ValueError(
                f"{machine.name} burns fuel but exports no energy usage"
            )
        return (
            fuel.name,
            machine_count * machine.energy_usage_kw * 60 / fuel.fuel_value_kj,
        )

    def compile(
        self,
        goal: GoalSpec,
        snapshot: WorldSnapshot,
        *,
        revision: int = 1,
    ) -> PlanRevision:
        try:
            binding = bind_roles(self.catalog)
        except RoleUnavailableError as exc:
            raise ValueError(str(exc)) from exc
        if binding.active:
            # A mod replaced some basic logistics entity. Plan with the
            # resolved prototypes standing in, then name the real ones.
            planner = self.procedural_planner
            bound = GenericProductionCompiler(
                binding.catalog,
                type(planner)(binding.catalog) if planner is not None else None,
            )
            plan = bound.compile(goal, snapshot, revision=revision)
            payload = binding.apply_payload(plan.to_dict())
            assert isinstance(payload, dict)
            # The names changed, so the revision hash is recomputed.
            payload.pop("revision_hash", None)
            return PlanRevision.from_dict(payload)
        target = goal.target_item
        target_rate = float(goal.target_rate or 0)
        if not target or target_rate <= 0:
            raise ValueError(
                "generic production requires a target and positive rate"
            )
        item_endpoint_values = tuple(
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
                ),
                key=lambda value: (
                    value.item,
                    value.position.y,
                    value.position.x,
                    value.id,
                ),
            )
        )
        fluid_endpoints = tuple(
            sorted(
                (
                    endpoint
                    for value in snapshot.fluid_endpoints
                    for endpoint in (
                        value
                        if isinstance(value, FluidEndpoint)
                        else FluidEndpoint.from_dict(value),
                    )
                    if endpoint.force == goal.force
                    and endpoint.surface == goal.surface
                ),
                key=lambda value: (
                    value.fluid,
                    value.position.y,
                    value.position.x,
                    value.id,
                ),
            )
        )
        graph = self.graph(
            target,
            target_rate,
            goal.surface,
            item_terminals={
                value.item for value in item_endpoint_values
            },
            fluid_terminals=_fluid_supplies(fluid_endpoints),
            recipe_overrides={
                str(material): str(recipe)
                for material, recipe in dict(
                    goal.constraints.get("recipes") or {}
                ).items()
            },
        )
        for node in graph.nodes:
            if (node.machine.width, node.machine.height) != (3, 3):
                raise ValueError(
                    f"{node.recipe.name} is made in {node.machine.name}, which is "
                    f"{node.machine.width}x{node.machine.height}; compact "
                    "layouts are only drawn for 3x3 machines so far"
                )
        allocations = allocate_fluid_endpoints(
            fluid_endpoints,
            graph.fluid_requirements,
        )
        if graph.fluid_requirements:
            self._require_mixed_graph_compilable(graph)
            item_allocations = self.procedural_planner.allocate_inputs(
                item_endpoint_values,
                graph.item_requirements,
            )
            return CompactMixedProductionCompiler(self.catalog).compile(
                goal,
                snapshot,
                graph,
                item_endpoint_values,
                item_allocations,
                fluid_endpoints,
                allocations,
                revision=revision,
            )
        base = self.procedural_planner.plan_from_nodes(
            goal,
            snapshot,
            self._solidized_catalog(graph.nodes),
            list(graph.nodes),
            graph.item_requirements,
            revision=revision,
        )
        return replace(
            base,
            planner_version=self.id,
            revision_schema=6,
        )

    def _solidized_catalog(
        self,
        nodes: Iterable[ProductionNode],
    ) -> PrototypeCatalog:
        node_recipes = {
            node.recipe.name: replace(
                node.recipe,
                ingredients=tuple(
                    ingredient
                    for ingredient in node.recipe.ingredients
                    if ingredient.type == "item"
                ),
            )
            for node in nodes
        }
        return PrototypeCatalog(
            recipes=node_recipes,
            machines=dict(self.catalog.machines),
            items=dict(self.catalog.items),
            entities=dict(self.catalog.entities),
            resources=dict(self.catalog.resources),
            strict_machines=self.catalog.strict_machines,
            strict_entities=self.catalog.strict_entities,
        )

    @staticmethod
    def _require_mixed_graph_compilable(
        graph: GenericProductionGraph,
    ) -> None:
        for node in graph.nodes:
            recipe = node.recipe
            if any(
                value.catalyst_amount
                for value in (
                    *recipe.ingredients,
                    *recipe.products,
                )
            ):
                raise ValueError(
                    f"{recipe.name} has catalyst mechanics"
                )

    def _attach_fluid_routes(
        self,
        base: PlanRevision,
        graph: GenericProductionGraph,
        endpoints: tuple[FluidEndpoint, ...],
        allocations: tuple[FluidAllocation, ...],
        goal: GoalSpec,
    ) -> PlanRevision:
        base = self._orient_fluid_machines(base, graph)
        actions = list(base.actions)
        endpoints_by_fluid = _allocated_fluid_endpoints(endpoints, allocations)
        machine_actions_by_recipe = _machine_actions_by_recipe(actions)

        route_requests: list[FluidRouteRequest] = []
        route_source_ids: dict[str, str] = {}
        route_rates: dict[str, float] = {}
        for node in sorted(graph.nodes, key=lambda value: value.recipe.name):
            fluid_ingredients = [
                ingredient
                for ingredient in node.recipe.ingredients
                if ingredient.type == "fluid"
            ]
            if not fluid_ingredients:
                continue
            machine_actions = machine_actions_by_recipe[node.recipe.name]
            if not machine_actions:
                raise ValueError(
                    f"compiled block for {node.recipe.name} has no machines"
                )
            for ingredient in sorted(
                fluid_ingredients,
                key=lambda value: value.name,
            ):
                sources = endpoints_by_fluid.get(ingredient.name, [])
                if not sources:
                    raise ValueError(
                        f"no allocated fluid endpoint supplies {ingredient.name}"
                    )
                per_machine_rate = (
                    node.crafts_per_minute
                    * ingredient.amount
                    / len(machine_actions)
                )
                for index, action in enumerate(machine_actions):
                    machine = self.catalog.machines.get(
                        str(action.payload.get("entity", ""))
                    )
                    if machine is None:
                        raise ValueError(
                            f"machine metadata disappeared for {node.recipe.name}"
                        )
                    position = Position.from_dict(action.payload["position"])
                    direction = int(action.payload.get("direction", 0))
                    ports = fluid_connection_points(
                        machine,
                        position,
                        direction=direction,
                        production_type="input",
                        fluidbox_index=ingredient.fluidbox_index,
                    )
                    if not ports:
                        raise ValueError(
                            f"{machine.name} exposes no input port for "
                            f"{ingredient.name} in {node.recipe.name}"
                        )
                    endpoint = sources[index % len(sources)]
                    source = (
                        endpoint.connection_position
                        or endpoint.position
                    )
                    source_direction = (
                        endpoint.connection_direction
                        if endpoint.connection_direction is not None
                        else endpoint.direction
                    )
                    route_id = (
                        f"fluid-{node.recipe.name}-{ingredient.name}-"
                        f"{index + 1:03d}"
                    )
                    route_requests.append(
                        FluidRouteRequest(
                            route_id,
                            ingredient.name,
                            source,
                            ports[0][0],
                            target_dependency=action.id,
                            block_id=str(
                                action.payload.get("block_id", "")
                            ),
                            source_clearance=_port_clearance(
                                source,
                                source_direction,
                            ),
                            target_clearance=_port_clearance(
                                ports[0][0],
                                ports[0][1],
                            ),
                        )
                    )
                    route_source_ids[route_id] = endpoint.id
                    route_rates[route_id] = per_machine_rate

        blocked: set[tuple[int, int]] = set()
        for action in actions:
            if not action.payload.get("position"):
                continue
            blocked.update(
                self._entity_footprint_tiles(
                    str(action.payload.get("entity", "")),
                    Position.from_dict(action.payload["position"]),
                )
            )
        for endpoint in endpoints:
            blocked.update(
                self._entity_footprint_tiles(
                    endpoint.entity_name,
                    endpoint.position,
                )
            )
        blocked.update(
            _site_blocker_tiles(
                goal.constraints.get("site_blockers") or []
            )
        )
        route_terminals = {
            _tile(request.source) for request in route_requests
        } | {
            _tile(request.target) for request in route_requests
        }
        belt_tiles = {
            _tile(Position.from_dict(action.payload["position"]))
            for action in actions
            if action.payload.get("entity")
            in {"transport-belt", "underground-belt"}
        }
        pipe_actions, route_action_ids = compile_fluid_pipe_routes(
            route_requests,
            blocked_tiles=blocked - route_terminals,
            underground_crossing_tiles=belt_tiles,
            owner_player=goal.player_index,
            idempotency_prefix=goal.id,
            action_id_prefix="generic-pipe",
            fluid_priority=tuple(sorted(endpoints_by_fluid)),
            compact_straight_runs=True,
        )
        actions.extend(pipe_actions)

        previews = list(base.entity_previews)
        required = Counter(base.required_items)
        for action in pipe_actions:
            entity = str(action.payload.get("entity", "pipe"))
            item = str(action.payload.get("item", entity))
            required[item] += 1
            previews.append(
                {
                    "name": entity,
                    "position": dict(action.payload["position"]),
                    "direction": int(action.payload.get("direction", 0)),
                    "role": "fluid-routing",
                    "block_id": str(action.payload.get("block_id", "")),
                    "flow_id": str(action.payload.get("flow_id", "")),
                }
            )

        fluid_flows = tuple(
            MaterialFlow(
                request.id,
                request.fluid,
                route_rates[request.id],
                "",
                "",
                request.block_id,
                request.fluid,
                route_action_ids.get(request.id, ()),
                "fluid",
                route_source_ids[request.id],
            )
            for request in route_requests
        )
        fluid_input_rates: dict[str, dict[str, float]] = defaultdict(dict)
        for node in graph.nodes:
            for ingredient in node.recipe.ingredients:
                if ingredient.type == "fluid":
                    fluid_input_rates[node.recipe.name][ingredient.name] = (
                        node.crafts_per_minute * ingredient.amount
                    )
        blocks = tuple(
            replace(
                block,
                input_rates={
                    **block.input_rates,
                    **fluid_input_rates.get(block.recipe, {}),
                },
                action_ids=tuple(
                    dict.fromkeys(
                        (
                            *block.action_ids,
                            *(
                                action_id
                                for flow in fluid_flows
                                if flow.target_block_id == block.id
                                for action_id in flow.action_ids
                            ),
                        )
                    )
                ),
            )
            for block in base.production_blocks
        )
        verification = _with_fluid_route_contracts(
            base.verification, fluid_flows
        )
        allocated_ids = {
            allocation.endpoint_id
            for allocation in allocations
            if allocation.allocated_rate_per_minute > 0
        }
        return replace(
            base,
            actions=tuple(actions),
            entity_previews=tuple(previews),
            required_items=dict(required),
            work_packages=tuple(
                _make_work_packages(
                    actions,
                    self.catalog,
                    base.anchor,
                    package_count=2,
                )
            ),
            verification=verification,
            planner_version=self.id,
            revision_schema=6,
            production_blocks=blocks,
            material_flows=tuple(
                (*base.material_flows, *fluid_flows)
            ),
            fluid_endpoints=tuple(
                endpoint
                for endpoint in endpoints
                if endpoint.id in allocated_ids
            ),
            fluid_allocations=allocations,
        )

    def _orient_fluid_machines(
        self,
        plan: PlanRevision,
        graph: GenericProductionGraph,
    ) -> PlanRevision:
        fluid_ingredients = {
            node.recipe.name: tuple(
                ingredient
                for ingredient in node.recipe.ingredients
                if ingredient.type == "fluid"
            )
            for node in graph.nodes
            if any(
                ingredient.type == "fluid"
                for ingredient in node.recipe.ingredients
            )
        }
        if not fluid_ingredients:
            return plan
        actions = list(plan.actions)
        reserved_legs: set[tuple[int, int]] = set()
        for action_index, action in enumerate(actions):
            recipe_name = str(action.payload.get("recipe", ""))
            ingredients = fluid_ingredients.get(recipe_name)
            if action.type != "build" or not ingredients:
                continue
            entity_name = str(action.payload.get("entity", ""))
            machine = self.catalog.machines.get(entity_name)
            if machine is None:
                raise ValueError(
                    f"machine metadata disappeared for {recipe_name}"
                )
            position = Position.from_dict(action.payload["position"])
            own_footprint = self._entity_footprint_tiles(
                entity_name,
                position,
            )
            blocked: set[tuple[int, int]] = set(reserved_legs)
            for other in actions:
                if other.id == action.id or not other.payload.get("position"):
                    continue
                blocked.update(
                    self._entity_footprint_tiles(
                        str(other.payload.get("entity", "")),
                        Position.from_dict(other.payload["position"]),
                    )
                )

            selected_direction: int | None = None
            selected_legs: set[tuple[int, int]] = set()
            for direction in (
                Direction.NORTH,
                Direction.WEST,
                Direction.SOUTH,
                Direction.EAST,
            ):
                candidate_legs: set[tuple[int, int]] = set()
                valid = True
                for ingredient in ingredients:
                    ports = fluid_connection_points(
                        machine,
                        position,
                        direction=int(direction),
                        production_type="input",
                        fluidbox_index=ingredient.fluidbox_index,
                    )
                    selected_leg: set[tuple[int, int]] | None = None
                    for port_position, port_direction in ports:
                        leg = {
                            _tile(port_position),
                            *(
                                _tile(point)
                                for point in _port_clearance(
                                    port_position,
                                    port_direction,
                                )
                            ),
                        }
                        if not leg & blocked and not leg & candidate_legs:
                            selected_leg = leg
                            break
                    if selected_leg is None:
                        valid = False
                        break
                    candidate_legs.update(selected_leg)
                if valid:
                    selected_direction = int(direction)
                    selected_legs = candidate_legs
                    break
            if selected_direction is None:
                raise ValueError(
                    f"no collision-free fluid port orientation exists for "
                    f"{recipe_name} at {position.x:g},{position.y:g}"
                )
            payload = {
                **action.payload,
                "direction": selected_direction,
            }
            actions[action_index] = replace(action, payload=payload)
            reserved_legs.update(selected_legs - own_footprint)

        direction_by_entity_position = {
            (
                str(action.payload.get("entity", "")),
                _tile(Position.from_dict(action.payload["position"])),
            ): int(action.payload.get("direction", 0))
            for action in actions
            if action.payload.get("position")
            and action.payload.get("recipe") in fluid_ingredients
        }
        previews = tuple(
            {
                **preview,
                **(
                    {
                        "direction": direction_by_entity_position[
                            (
                                str(preview.get("name", "")),
                                _tile(
                                    Position.from_dict(
                                        preview.get("position")
                                    )
                                ),
                            )
                        ]
                    }
                    if (
                        str(preview.get("name", "")),
                        _tile(
                            Position.from_dict(preview.get("position"))
                        ),
                    )
                    in direction_by_entity_position
                    else {}
                ),
            }
            for preview in plan.entity_previews
        )
        return replace(
            plan,
            actions=tuple(actions),
            entity_previews=previews,
        )

    def _entity_footprint_tiles(
        self,
        entity_name: str,
        position: Position,
    ) -> set[tuple[int, int]]:
        machine = self.catalog.machines.get(entity_name)
        entity = self.catalog.entities.get(entity_name)
        width = machine.width if machine is not None else (
            entity.width if entity is not None else 1
        )
        height = machine.height if machine is not None else (
            entity.height if entity is not None else 1
        )
        center_x, center_y = _tile(position)
        left = center_x - width // 2
        top = center_y - height // 2
        return {
            (x, y)
            for x in range(left, left + width)
            for y in range(top, top + height)
        }

    @staticmethod
    def _require_generic_recipe(
        recipe: RecipeSpec,
        target: str,
    ) -> None:
        """Refuse, precisely, what the layout engine cannot build yet."""
        product = recipe.products[0] if recipe.products else None
        if product is None or product.name != target or product.amount <= 0:
            raise ValueError(f"recipe {recipe.name} has no fixed output")
        if product.type != "item":
            raise ValueError(
                f"{recipe.name} does not have a primary item output"
            )
        byproducts = sorted(
            {value.name for value in recipe.products[1:]}
        )
        if byproducts:
            raise ValueError(
                f"{recipe.name} has byproducts ({', '.join(byproducts)}); the "
                "rates are solved, but no layout can carry a second output "
                "away from the machine yet"
            )
        fluid_ingredients = tuple(
            ingredient
            for ingredient in recipe.ingredients
            if ingredient.type == "fluid"
        )
        item_ingredients = tuple(
            ingredient
            for ingredient in recipe.ingredients
            if ingredient.type == "item"
        )
        if fluid_ingredients and len(item_ingredients) > 3:
            raise ValueError(
                f"{recipe.name} has {len(item_ingredients)} item inputs "
                "(fuel included); mixed production supports at most three"
            )
        if len(fluid_ingredients) > 2:
            raise ValueError(
                f"{recipe.name} has {len(fluid_ingredients)} fluid inputs; "
                "mixed production supports at most two"
            )
        for ingredient in recipe.ingredients:
            if ingredient.type not in {"item", "fluid"}:
                raise ValueError(
                    f"{recipe.name} has unsupported material kind "
                    f"{ingredient.type}"
                )


def _fluid_supplies(
    endpoints: Iterable[FluidEndpoint],
) -> dict[str, FluidSupply]:
    """Temperature window each registered fluid is delivered at."""
    grouped: dict[str, list[FluidEndpoint]] = defaultdict(list)
    for endpoint in endpoints:
        grouped[endpoint.fluid].append(endpoint)
    supplies: dict[str, FluidSupply] = {}
    for fluid, values in sorted(grouped.items()):
        lows = [value.minimum_temperature for value in values]
        highs = [value.maximum_temperature for value in values]
        supplies[fluid] = FluidSupply(
            None if any(v is None for v in lows) else min(v for v in lows if v is not None),
            None if any(v is None for v in highs) else max(v for v in highs if v is not None),
        )
    return supplies


def _allocated_fluid_endpoints(
    endpoints: tuple[FluidEndpoint, ...],
    allocations: tuple[FluidAllocation, ...],
) -> dict[str, list[FluidEndpoint]]:
    allocated_ids = {
        allocation.endpoint_id
        for allocation in allocations
        if allocation.allocated_rate_per_minute > 0
    }
    result: dict[str, list[FluidEndpoint]] = defaultdict(list)
    for endpoint in endpoints:
        if endpoint.id in allocated_ids:
            result[endpoint.fluid].append(endpoint)
    return result


def _with_fluid_route_contracts(
    verification: VerificationSpec | None,
    fluid_flows: tuple[MaterialFlow, ...],
) -> VerificationSpec | None:
    if verification is None:
        return None
    return replace(
        verification,
        contracts={
            **verification.contracts,
            "fluid_routes": [
                {
                    "id": flow.id,
                    "fluid": flow.item,
                    "action_ids": list(flow.action_ids),
                }
                for flow in fluid_flows
            ],
        },
    )


def _machine_actions_by_recipe(
    actions: list[PlanAction],
) -> dict[str, list[PlanAction]]:
    result: dict[str, list[PlanAction]] = defaultdict(list)
    for action in actions:
        recipe = str(action.payload.get("recipe", ""))
        if action.type == "build" and recipe:
            result[recipe].append(action)
    for values in result.values():
        values.sort(key=lambda action: (
            float(action.payload["position"]["y"]),
            float(action.payload["position"]["x"]),
            action.id,
        ))
    return result


def _port_clearance(
    port: Position,
    direction: int,
) -> tuple[Position, ...]:
    offset_x, offset_y = {
        Direction.NORTH: (0, -1),
        Direction.EAST: (1, 0),
        Direction.SOUTH: (0, 1),
        Direction.WEST: (-1, 0),
    }.get(int(direction), (0, 0))
    if offset_x == 0 and offset_y == 0:
        raise ValueError(
            f"unsupported fluid connection direction {direction}"
        )
    return (
        port.offset(offset_x, offset_y),
        port.offset(offset_x * 2, offset_y * 2),
    )
