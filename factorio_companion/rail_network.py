from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from factorio_companion.domain.enums import (
    FactoryArchitecture,
)
from factorio_companion.domain.factory import (
    RailNetworkSpec,
    RailService,
    RailStopContract,
)

RAIL_DISTANCE_THRESHOLD = 256
SIGNAL_SPACING = 64
ITEM_WAGON_SLOTS = 40
CONSERVATIVE_FLUID_WAGON_CAPACITY = 25_000
DELIVERY_HEADROOM = 1.15


class RailNetworkPlanningError(ValueError):
    pass


@dataclass(frozen=True)
class RailServiceRequest:
    id: str
    material_kind: str
    material_name: str
    source_id: str
    target_id: str
    target_rate_per_minute: float
    route_distance_tiles: float
    round_trip_minutes: float
    stack_size: int = 1
    force_rail: bool = False


@dataclass(frozen=True)
class RailNetworkQuote:
    feasible: bool
    use_rail: bool
    materials: dict[str, int]
    train_count: int
    route_distance_tiles: float
    transport_cost: float
    reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "feasible": self.feasible,
            "use_rail": self.use_rail,
            "materials": dict(self.materials),
            "train_count": self.train_count,
            "route_distance_tiles": float(self.route_distance_tiles),
            "transport_cost": float(self.transport_cost),
            "reasons": list(self.reasons),
        }


class RailNetworkPlanner:
    """Quote and bind reusable right-hand rail services.

    Exact rail geometry remains the responsibility of the Factorio-facing rail
    compiler. This layer owns train standards, capacity, service separation,
    station contracts, reuse legality, and stable network validation.
    """

    def quote(self, request: RailServiceRequest) -> RailNetworkQuote:
        reasons: list[str] = []
        if request.material_kind not in {"item", "fluid"}:
            reasons.append(
                f"unsupported rail material kind {request.material_kind}"
            )
        if not request.material_name:
            reasons.append("rail service requires a material")
        if request.target_rate_per_minute <= 0:
            reasons.append("rail service target rate must be positive")
        if request.route_distance_tiles <= 0:
            reasons.append("rail route distance must be positive")
        if request.round_trip_minutes <= 0:
            reasons.append("rail round-trip time must be positive")
        use_rail = request.force_rail or (
            request.route_distance_tiles >= RAIL_DISTANCE_THRESHOLD
        )
        train_count = (
            self.train_count(request)
            if not reasons and use_rail
            else 0
        )
        materials: Counter[str] = Counter()
        if use_rail:
            rail_segments = math.ceil(request.route_distance_tiles / 2)
            materials["rail"] = rail_segments * 2
            materials["rail-signal"] = (
                math.ceil(request.route_distance_tiles / SIGNAL_SPACING) * 2
            )
            materials["rail-chain-signal"] = 4
            materials["train-stop"] = 2
            materials["locomotive"] = train_count
            wagon_name = (
                "cargo-wagon"
                if request.material_kind == "item"
                else "fluid-wagon"
            )
            wagons = 4 if request.material_kind == "item" else 2
            materials[wagon_name] = train_count * wagons
            materials["medium-electric-pole"] = math.ceil(
                request.route_distance_tiles / 28
            )
        return RailNetworkQuote(
            feasible=not reasons,
            use_rail=use_rail,
            materials=dict(sorted(materials.items())),
            train_count=train_count,
            route_distance_tiles=request.route_distance_tiles,
            transport_cost=(
                request.target_rate_per_minute
                * request.route_distance_tiles
            ),
            reasons=tuple(reasons),
        )

    def train_count(self, request: RailServiceRequest) -> int:
        if request.material_kind == "item":
            capacity = (
                max(1, request.stack_size)
                * ITEM_WAGON_SLOTS
                * 4
            )
        elif request.material_kind == "fluid":
            capacity = CONSERVATIVE_FLUID_WAGON_CAPACITY * 2
        else:
            raise RailNetworkPlanningError(
                f"unsupported material kind: {request.material_kind}"
            )
        required_per_trip = (
            request.target_rate_per_minute
            * request.round_trip_minutes
            * DELIVERY_HEADROOM
        )
        return max(1, math.ceil(required_per_trip / capacity))

    def build_network(
        self,
        *,
        network_id: str,
        mission_id: str,
        force: str,
        surface: str,
        architecture: FactoryArchitecture | str,
        requests: Iterable[RailServiceRequest],
    ) -> RailNetworkSpec:
        selected_architecture = (
            architecture
            if isinstance(architecture, FactoryArchitecture)
            else FactoryArchitecture(str(architecture))
        )
        if selected_architecture == FactoryArchitecture.AUTO:
            raise RailNetworkPlanningError(
                "rail network requires a resolved factory architecture"
            )
        services: list[RailService] = []
        station_names: set[str] = set()
        for request in sorted(requests, key=lambda value: value.id):
            quote = self.quote(request)
            if not quote.feasible:
                raise RailNetworkPlanningError(
                    f"{request.id}: {'; '.join(quote.reasons)}"
                )
            if not quote.use_rail:
                continue
            loading_name = self._station_name(
                mission_id,
                request.material_name,
                "load",
            )
            unloading_name = self._station_name(
                mission_id,
                request.material_name,
                "unload",
            )
            if loading_name in station_names or unloading_name in station_names:
                raise RailNetworkPlanningError(
                    f"duplicate rail station for {request.material_name}"
                )
            station_names.update((loading_name, unloading_name))
            wagons = 4 if request.material_kind == "item" else 2
            services.append(
                RailService(
                    id=request.id,
                    network_id=network_id,
                    material_kind=request.material_kind,
                    material_name=request.material_name,
                    source_id=request.source_id,
                    target_id=request.target_id,
                    target_rate_per_minute=request.target_rate_per_minute,
                    minimum_rate_per_minute=(
                        request.target_rate_per_minute * 0.8
                    ),
                    locomotives=1,
                    wagons=wagons,
                    train_count=quote.train_count,
                    stops=(
                        RailStopContract(
                            id=f"{request.id}:load",
                            station_name=loading_name,
                            role="loading",
                            material_kind=request.material_kind,
                            material_name=request.material_name,
                            target_rate_per_minute=(
                                request.target_rate_per_minute
                            ),
                            train_limit=quote.train_count,
                            cargo_filter=(
                                request.material_name
                                if request.material_kind == "item"
                                else ""
                            ),
                        ),
                        RailStopContract(
                            id=f"{request.id}:unload",
                            station_name=unloading_name,
                            role="unloading",
                            material_kind=request.material_kind,
                            material_name=request.material_name,
                            target_rate_per_minute=(
                                request.target_rate_per_minute
                            ),
                            train_limit=quote.train_count,
                            cargo_filter=(
                                request.material_name
                                if request.material_kind == "item"
                                else ""
                            ),
                        ),
                    ),
                )
            )
        network = RailNetworkSpec(
            id=network_id,
            mission_id=mission_id,
            force=force,
            surface=surface,
            architecture=selected_architecture,
            services=tuple(services),
        )
        self.validate_network(network)
        return network

    def validate_network(self, network: RailNetworkSpec) -> None:
        errors: list[str] = []
        if network.handedness != "right":
            errors.append("rail backbone must use right-hand running")
        if network.track_count != 2:
            errors.append("rail backbone must contain two tracks")
        if network.signal_spacing <= 0 or network.signal_spacing > SIGNAL_SPACING:
            errors.append(
                f"rail signal spacing must not exceed {SIGNAL_SPACING} tiles"
            )
        if (
            network.item_train_locomotives != 1
            or network.item_train_wagons != 4
        ):
            errors.append("item train standard must be 1-4")
        if (
            network.fluid_train_locomotives != 1
            or network.fluid_train_wagons != 2
        ):
            errors.append("fluid train standard must be 1-2")
        service_ids: set[str] = set()
        station_names: set[str] = set()
        for service in network.services:
            if service.id in service_ids:
                errors.append(f"duplicate rail service ID {service.id}")
            service_ids.add(service.id)
            if service.network_id != network.id:
                errors.append(
                    f"rail service {service.id} belongs to another network"
                )
            expected_wagons = (
                4 if service.material_kind == "item" else 2
            )
            if service.wagons != expected_wagons:
                errors.append(
                    f"rail service {service.id} violates train standard"
                )
            if len(service.stops) != 2:
                errors.append(
                    f"rail service {service.id} requires load and unload stops"
                )
            roles = {stop.role for stop in service.stops}
            if roles != {"loading", "unloading"}:
                errors.append(
                    f"rail service {service.id} has invalid stop roles"
                )
            for stop in service.stops:
                if stop.station_name in station_names:
                    errors.append(
                        f"duplicate station name {stop.station_name}"
                    )
                station_names.add(stop.station_name)
                if (
                    stop.material_kind != service.material_kind
                    or stop.material_name != service.material_name
                ):
                    errors.append(
                        f"station {stop.id} mixes rail-service materials"
                    )
                if (
                    service.material_kind == "item"
                    and stop.cargo_filter != service.material_name
                ):
                    errors.append(
                        f"station {stop.id} lacks its cargo filter"
                    )
        if errors:
            raise RailNetworkPlanningError("; ".join(errors))

    def validate_reuse(
        self,
        candidate: dict[str, Any],
        *,
        force: str,
        surface: str,
        architecture: FactoryArchitecture,
        required_capacity_per_minute: float,
    ) -> tuple[bool, tuple[str, ...]]:
        reasons: list[str] = []
        if str(candidate.get("force", "")) != force:
            reasons.append("existing rail belongs to another force")
        if str(candidate.get("surface", "")) != surface:
            reasons.append("existing rail is on another surface")
        if str(candidate.get("handedness", "")) != "right":
            reasons.append("existing rail handedness is not validated")
        if int(candidate.get("track_count", 0)) != 2:
            reasons.append("existing rail is not a two-track backbone")
        if str(candidate.get("architecture", "")) not in {
            architecture.value,
            "shared",
        }:
            reasons.append("existing rail uses an incompatible architecture")
        if not bool(candidate.get("signals_valid", False)):
            reasons.append("existing signal topology is not validated")
        if not bool(candidate.get("reachable", False)):
            reasons.append("existing rail is not reachable")
        if bool(candidate.get("requires_modification", True)):
            reasons.append("existing rail requires unapproved modification")
        capacity = float(candidate.get("available_capacity_per_minute", 0))
        if capacity < required_capacity_per_minute:
            reasons.append(
                f"existing rail has {capacity:g}/min available capacity"
            )
        return not reasons, tuple(reasons)

    @staticmethod
    def uranium_support_requests(
        *,
        mission_id: str,
        source_id: str,
        acid_source_id: str,
        target_id: str,
        ore_rate_per_minute: float,
        acid_rate_per_minute: float,
        distance_tiles: float,
        round_trip_minutes: float,
        ore_stack_size: int,
    ) -> tuple[RailServiceRequest, ...]:
        return (
            RailServiceRequest(
                id=f"{mission_id}:uranium-ore",
                material_kind="item",
                material_name="uranium-ore",
                source_id=source_id,
                target_id=target_id,
                target_rate_per_minute=ore_rate_per_minute,
                route_distance_tiles=distance_tiles,
                round_trip_minutes=round_trip_minutes,
                stack_size=ore_stack_size,
                force_rail=True,
            ),
            RailServiceRequest(
                id=f"{mission_id}:sulfuric-acid",
                material_kind="fluid",
                material_name="sulfuric-acid",
                source_id=acid_source_id,
                target_id=source_id,
                target_rate_per_minute=acid_rate_per_minute,
                route_distance_tiles=distance_tiles,
                round_trip_minutes=round_trip_minutes,
                force_rail=True,
            ),
        )

    @staticmethod
    def _station_name(
        mission_id: str,
        material_name: str,
        role: str,
    ) -> str:
        return f"FC {mission_id} {material_name} {role}"
