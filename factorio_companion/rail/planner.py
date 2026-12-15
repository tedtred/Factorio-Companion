"""Capability adapter for deterministic dedicated-rail ore outposts."""

from __future__ import annotations

import math
from typing import Any

from factorio_companion.contracts.models.topology import (
    PlanSketch,
    StrategyCandidate,
)
from factorio_companion.domain.enums import RiskLevel
from factorio_companion.domain.gameplay import (
    GoalSpec,
    RiskAssessment,
)
from factorio_companion.domain.mission import MissionStage, MissionState
from factorio_companion.domain.planning import (
    PlanRevision,
    VerificationSpec,
)
from factorio_companion.domain.technology import CapabilitySnapshot
from factorio_companion.models import Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.packages import make_work_packages

from .assembly import RailPlanAssembly
from .geometry import RailGeometryPlanner
from .power import add_power_network
from .resources import RailResourcePlanner
from .routing import (
    existing_underground_interference,
    foreign_belt_egress_tiles,
)
from .service import compile_rail_service
from .types import PatchTooSmall, RailPlanningError
from .validation import (
    bind_rolling_stock_activation_dependencies,
    bind_train_activation_dependencies,
    preview_area,
    site_blocked_tiles,
    validate_underground_endpoint_clearance,
    validate_underground_side_ingress,
    validate_unique_build_tiles,
    water_tiles,
)

# Fewer drills than this is not worth a train: refuse and say why instead.
MINIMUM_PATCH_DRILLS = 4


class RailOutpostCapabilityPlanner:
    """Compile two dedicated, bidirectional ore shuttle services."""

    id = "rail-outpost-v1"
    supported_items = ("copper-ore", "iron-ore")
    mining_capacity_headroom = 16 / 15
    output_endpoints_per_service = 32
    maximum_endpoint_rate = 120.0
    loading_departure_window_minutes = 2.0
    maximum_loading_departure_items = 6400
    minimum_parallel_line_spacing = 38
    required_entities = (
        "cargo-wagon",
        "electric-mining-drill",
        "fast-inserter",
        "locomotive",
        "straight-rail",
        "train-stop",
        "transport-belt",
        "underground-belt",
    )

    def __init__(
        self,
        mission: MissionState,
        stage: MissionStage,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
    ) -> None:
        self.mission = mission
        self.stage = stage
        self.snapshot = snapshot
        self.catalog = catalog
        self._compiled: dict[str, PlanRevision] = {}
        self._routing_order = "inside-out"
        # Rates lowered because a patch cannot hold the drills for the quote.
        self._rate_limits: dict[str, float] = {}
        self.resources = RailResourcePlanner(
            snapshot,
            catalog,
            self.supported_items,
            self.mining_capacity_headroom,
        )
        self.geometry = RailGeometryPlanner(
            mission,
            self.supported_items,
            self.output_endpoints_per_service,
            self.maximum_endpoint_rate,
            self.minimum_parallel_line_spacing,
        )

    def supports(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> tuple[bool, tuple[str, ...]]:
        self._set_productivity(capabilities)
        reasons: list[str] = []
        domain = str(sketch.strategy_preferences.get("domain", ""))
        if domain not in {self.id, "rail-deliveries", "rail-outpost"}:
            reasons.append(f"domain {domain or 'unspecified'} is not rail-deliveries")
        if sketch.surfaces != ("nauvis",):
            reasons.append("the current rail outpost compiler supports Nauvis only")
        available = set(capabilities.entities)
        for entity in self.required_entities:
            if entity not in available:
                reasons.append(f"{entity} is not currently placeable")
        if not self._chest_name(capabilities):
            reasons.append("no currently placeable output chest is available")
        if not self._pole_name(capabilities):
            reasons.append("no currently placeable electric pole is available")
        if "coal" not in self.catalog.items:
            reasons.append("coal is unavailable as deterministic train fuel")
        context = self.snapshot.site_context or {}
        samples = context.get("resource_samples_by_name", {})
        for item, rate in self._service_rates(sketch).items():
            required = math.ceil(
                rate
                * self.mining_capacity_headroom
                / self.resources.rate_per_drill(item)
            )
            if len(samples.get(item, [])) < required:
                reasons.append(
                    f"bounded survey has only {len(samples.get(item, []))} "
                    f"{item} samples for {required} drills"
                )
        if not context.get("power_poles"):
            reasons.append("rail outpost has no existing same-force power anchor")
        if not self.resources.patch_candidates():
            reasons.append("bounded survey contains no iron and copper patches")
        return not reasons, tuple(reasons)

    def quote(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> StrategyCandidate:
        plan = self._plan(sketch, capabilities)
        drill_count = plan.required_items.get(
            self._placement_item("electric-mining-drill"),
            0,
        )
        return StrategyCandidate(
            id=f"{sketch.id}:{self.id}",
            planner_id=self.id,
            sketch_id=sketch.id,
            supported=True,
            material_quote=dict(plan.required_items),
            power_kw=drill_count * 90.0 + 2500.0,
            area_tiles=preview_area(plan.entity_previews),
            throughput_headroom=1.0,
            risk=plan.risk,
            reasons=(
                "dedicated lines avoid unapproved changes to existing signals",
                "one cargo item per service prevents mixed trains",
            ),
            score=850.0 - len(plan.actions) / 1000.0,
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
        contracts = plan.verification.contracts if plan.verification else {}
        expected = {str(value.get("id", "")) for value in contracts.get("services", [])}
        observed = {
            str(value.get("id", ""))
            for value in observation.get("rail_services", [])
            if int(value.get("delivery_count", 0)) >= 2
        }
        return {
            "ok": expected.issubset(observed),
            "missing_services": sorted(expected - observed),
        }

    def _plan(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        failures: list[RailPlanningError] = []
        # One round at the quoted rates, then one more for every ore whose
        # patch turned out smaller than the quote.
        for _ in range(len(self.supported_items) + 1):
            failures = []
            for routing_order in (
                "inside-out",
                "first-service-outside",
                "outside-in",
            ):
                self._routing_order = routing_order
                try:
                    return self._plan_variant(sketch, capabilities)
                except RailPlanningError as exc:
                    failures.append(exc)
            if not self._shrink_to_patch(sketch, failures):
                break
        self._routing_order = "inside-out"
        raise failures[-1]

    def _shrink_to_patch(
        self,
        sketch: PlanSketch,
        failures: list[RailPlanningError],
    ) -> bool:
        """Quote an ore at what its patch can hold, when that is still worth a train.

        A patch on a real map is not the rectangle the default quote assumes.
        Refusing the whole outpost over it helps nobody: mine what fits and
        say so in the plan.
        """

        small = [value for value in failures if isinstance(value, PatchTooSmall)]
        if not small or len(small) != len(failures):
            return False
        best = max(small, key=lambda value: value.room / value.needed)
        if best.room < MINIMUM_PATCH_DRILLS:
            return False
        current = self._service_rates(sketch)[best.item]
        reduced = math.floor(current * best.room / best.needed)
        if reduced >= current:
            return False
        self._rate_limits[best.item] = float(reduced)
        return True

    def _plan_variant(
        self,
        sketch: PlanSketch,
        capabilities: CapabilitySnapshot,
    ) -> PlanRevision:
        cached = self._compiled.get(sketch.id)
        if cached is not None:
            return cached
        self._set_productivity(capabilities)
        rates = self._service_rates(sketch)
        if set(rates) != set(self.supported_items):
            raise RailPlanningError(
                "the first rail outpost capability requires separate iron-ore "
                "and copper-ore services"
            )
        chest_name = self._chest_name(capabilities)
        pole_name = self._pole_name(capabilities)
        if not chest_name or not pole_name:
            raise RailPlanningError(
                "rail outpost requires a placeable chest and electric pole"
            )
        context = self.snapshot.site_context or {}
        owner = next(
            (
                value
                for value in self.snapshot.players
                if value.index == self.mission.spec.owner_player
            ),
            self.snapshot.players[0] if self.snapshot.players else None,
        )
        center = self.geometry.planning_center(owner)
        zone = self.geometry.surveyed_zone(
            self.geometry.mission_zone(sketch.surfaces[0]),
            context,
        )
        patches = self.resources.select_patches(rates, center, zone)
        blocked_world = site_blocked_tiles(context)
        blocked_world.update(foreign_belt_egress_tiles(context))
        water = water_tiles(context)
        services = self.geometry.service_geometries(
            rates,
            patches,
            center,
            zone,
            blocked_world | water,
        )
        routing_services = self.geometry.services_for_routing(
            services,
            patches,
        )
        first_service_by_item: dict[str, str] = {}
        for service in routing_services:
            first_service_by_item.setdefault(
                service.item,
                service.service_id,
            )
        service_reservations = {
            service.service_id: self.geometry.service_routing_reservation(service)
            for service in services
        }
        all_service_reservations = set().union(*service_reservations.values())
        pole_spec = self.catalog.entities.get(pole_name)
        pole_supply_radius = max(
            2.5,
            pole_spec.supply_area_distance if pole_spec is not None else 3.5,
        )
        existing_power = [
            Position.from_dict(value.get("position"))
            for value in context.get("power_poles", [])
        ]
        underground = existing_underground_interference(
            context,
            max_span=5,
        )
        assembly = RailPlanAssembly(
            mission_id=self.mission.spec.id,
            stage_id=self.stage.id,
            owner_player=self.mission.spec.owner_player,
            placement_item=self._placement_item,
            context=context,
            blocked_world=blocked_world,
            water=water,
            services=services,
            routing_services=routing_services,
            first_service_by_item=first_service_by_item,
            service_routing_reservations=service_reservations,
            all_service_routing_reservations=all_service_reservations,
            pole_name=pole_name,
            pole_supply_radius=pole_supply_radius,
            existing_power=existing_power,
            underground_tunnels=underground,
            underground_endpoints=set(underground),
        )
        for service in routing_services:
            compile_rail_service(
                assembly,
                service,
                capabilities=capabilities,
                catalog=self.catalog,
                patches=patches,
                routing_order=self._routing_order,
                first_service_by_item=first_service_by_item,
                select_drills=self.resources.select_drills,
                chest_name=chest_name,
                output_endpoints_per_service=(self.output_endpoints_per_service),
                maximum_endpoint_rate=self.maximum_endpoint_rate,
                loading_departure_window_minutes=(
                    self.loading_departure_window_minutes
                ),
                maximum_loading_departure_items=(self.maximum_loading_departure_items),
            )
        return self._finalize_plan(
            sketch,
            rates,
            zone,
            assembly,
        )

    def _finalize_plan(
        self,
        sketch: PlanSketch,
        rates: dict[str, float],
        zone: dict[str, Any],
        assembly: RailPlanAssembly,
    ) -> PlanRevision:
        add_power_network(assembly, self.catalog)
        validate_unique_build_tiles(assembly.actions)
        validate_underground_endpoint_clearance(
            assembly.actions,
            max_span=5,
        )
        validate_underground_side_ingress(assembly.actions)
        bind_train_activation_dependencies(assembly.actions)
        bind_rolling_stock_activation_dependencies(assembly.actions)
        self.geometry.require_positions_in_zone(assembly.previews, zone)
        power_anchor = Position.from_dict(
            assembly.context["power_poles"][0]["position"]
        )
        packages = make_work_packages(
            assembly.actions,
            self.catalog,
            power_anchor,
            package_count=2,
        )
        verification = VerificationSpec(
            target_item="iron-ore",
            target_rate_per_minute=rates["iron-ore"],
            minimum_rate_per_minute=rates["iron-ore"] * 0.8,
            warmup_ticks=0,
            window_ticks=7200,
            deadline_ticks=43200,
            domain="rail-deliveries",
            contracts={
                "services": assembly.service_contracts,
                "mining_drills": assembly.drill_contracts,
                "endpoints": assembly.endpoint_contracts,
            },
        )
        quote = {
            "materials": dict(assembly.required),
            "power_kw": (
                assembly.required[self._placement_item("electric-mining-drill")] * 90.0
                + 2500.0
            ),
            "area_tiles": preview_area(assembly.previews),
        }
        goal = GoalSpec(
            id=f"{self.mission.spec.id}-{self.stage.id}-goal",
            text=self.stage.objective,
            title=self.stage.objective,
            player_index=self.mission.spec.owner_player,
            force=self.mission.spec.force,
            surface=sketch.surfaces[0],
        )
        plan = PlanRevision(
            plan_id=f"fc-plan-{self.mission.spec.id}-{self.stage.id}",
            revision=1,
            goal=goal,
            title=self.stage.objective,
            summary=(
                "Two dedicated ore shuttles with powered mining, bounded "
                "loading and unloading stations, physical trains, and measured "
                "delivery contracts."
                + "".join(
                    f" The {item} patch only has room for {rates[item]:.0f} per "
                    "minute, so that service is quoted at that rate."
                    for item in sorted(self._rate_limits)
                    if item in rates
                )
            ),
            actions=tuple(assembly.actions),
            entity_previews=tuple(assembly.previews),
            required_items=dict(assembly.required),
            acceptance_criteria=(
                "Iron and copper use separate dedicated cargo services.",
                "Every mine and station is powered and connected to its rail.",
                "Each service completes two loaded deliveries.",
                "Measured delivery throughput reaches 80% of its quote.",
                "Both physical workers commit construction actions.",
            ),
            risk=RiskAssessment(
                RiskLevel.MEDIUM,
                (
                    "constructs rolling stock and autonomous train schedules",
                    "uses only dedicated rail without changing existing signals",
                ),
            ),
            anchor=power_anchor,
            expected_metrics={
                f"{item}-delivery-per-minute": rate for item, rate in rates.items()
            },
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

    def _set_productivity(self, capabilities: CapabilitySnapshot) -> None:
        self.resources.set_productivity_bonus(
            float(
                capabilities.modifiers.get(
                    "mining_drill_productivity_bonus",
                    0.0,
                )
            )
        )

    def _service_rates(self, sketch: PlanSketch) -> dict[str, float]:
        rates = {
            str(item): float(rate)
            for item, rate in (
                self.stage.verification.get("output_rates") or {}
            ).items()
            if str(item) in self.supported_items and float(rate) > 0
        }
        for block in sketch.topology_blocks:
            item = block.target_item
            if item in self.supported_items and block.target_rate_per_minute > 0:
                rates[item] = block.target_rate_per_minute
        for item in self.supported_items:
            rates.setdefault(item, 900.0)
        for item, limit in self._rate_limits.items():
            if item in rates:
                rates[item] = min(rates[item], limit)
        return dict(sorted(rates.items()))

    def _placement_item(self, entity: str) -> str:
        specification = self.catalog.entities.get(entity)
        return specification.item if specification else entity

    @staticmethod
    def _chest_name(capabilities: CapabilitySnapshot) -> str:
        return next(
            (
                value
                for value in ("steel-chest", "iron-chest", "wooden-chest")
                if value in capabilities.entities
            ),
            "",
        )

    @staticmethod
    def _pole_name(capabilities: CapabilitySnapshot) -> str:
        return next(
            (
                value
                for value in (
                    "substation",
                    "medium-electric-pole",
                    "small-electric-pole",
                )
                if value in capabilities.entities
            ),
            "",
        )
