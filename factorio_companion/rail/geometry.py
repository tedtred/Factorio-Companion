"""Rail service geometry, corridor selection, and mission-zone checks."""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from factorio_companion.domain.mission import MissionState
from factorio_companion.models import Position

from .routing import odd_at_or_after, odd_nearest
from .types import RailPlanningError, RailServiceGeometry
from .validation import position_in_zone


class RailGeometryPlanner:
    def __init__(
        self,
        mission: MissionState,
        supported_items: tuple[str, ...],
        output_endpoints_per_service: int,
        maximum_endpoint_rate: float,
        minimum_parallel_line_spacing: int,
    ) -> None:
        self.mission = mission
        self.supported_items = supported_items
        self.output_endpoints_per_service = output_endpoints_per_service
        self.maximum_endpoint_rate = maximum_endpoint_rate
        self.minimum_parallel_line_spacing = minimum_parallel_line_spacing

    def planning_center(self, owner: Any) -> Position:
        configured = self.mission.spec.constraints.get("planning_center")
        if isinstance(configured, dict):
            return Position.from_dict(configured)
        return owner.position if owner is not None else Position(0, 0)

    def service_geometries(
        self,
        rates: dict[str, float],
        patches: dict[str, dict[str, Any]],
        center: Position,
        zone: dict[str, Any],
        blocked: set[tuple[int, int]],
    ) -> tuple[RailServiceGeometry, ...]:
        selected_x: list[int] = []
        services: list[RailServiceGeometry] = []
        maximum_service_rate = (
            self.output_endpoints_per_service * self.maximum_endpoint_rate
        )
        for item in self.supported_items:
            patch = patches.get(item)
            if patch is None:
                raise RailPlanningError(f"bounded survey is missing {item}")
            patch_center = Position.from_dict(patch.get("center"))
            patch_bottom = float(patch.get("maximum_y", patch_center.y))
            patch_top = float(patch.get("minimum_y", patch_center.y))
            loading_candidates = tuple(
                dict.fromkeys(
                    odd_at_or_after(value)
                    for value in (
                        patch_bottom + 15,
                        patch_top - 50,
                        patch_bottom + 63,
                        patch_top - 98,
                        patch_bottom + 111,
                        patch_top - 146,
                    )
                    if float(zone["left_top_y"]) + 7
                    <= value
                    <= float(zone["right_bottom_y"]) - 36
                )
            )
            unloading_candidates = tuple(
                dict.fromkeys(
                    odd_at_or_after(center.y + offset)
                    for offset in (35, 99, 163, 227, -29, 291)
                    if float(zone["left_top_y"]) + 35
                    <= center.y + offset
                    <= float(zone["right_bottom_y"]) - 7
                )
            )
            if not loading_candidates or not unloading_candidates:
                raise RailPlanningError(
                    f"bounded rail survey has no station rows for {item}"
                )
            shard_count = max(
                1,
                math.ceil(rates[item] / maximum_service_rate),
            )
            shard_rate = rates[item] / shard_count
            patch_left = float(patch.get("minimum_x", patch_center.x))
            patch_right = float(patch.get("maximum_x", patch_center.x))
            if patch_center.x >= center.x:
                preferred_line_x = patch_right + 26
                secondary_line_x = patch_left - 26
            else:
                preferred_line_x = patch_left - 26
                secondary_line_x = patch_right + 26
            candidates = self.line_candidates(
                patch_center.x,
                zone,
                preferred_x=preferred_line_x,
                secondary_x=secondary_line_x,
            )
            for shard_index in range(1, shard_count + 1):
                geometry = next(
                    (
                        (candidate, loading_y, unloading_y)
                        for candidate in candidates
                        for loading_y in loading_candidates
                        for unloading_y in unloading_candidates
                        if unloading_y - loading_y >= 64
                        if all(
                            abs(candidate - prior) >= self.minimum_parallel_line_spacing
                            for prior in selected_x
                        )
                        and self.line_is_clear(
                            candidate,
                            loading_y,
                            unloading_y,
                            blocked,
                            zone,
                        )
                    ),
                    None,
                )
                if geometry is None:
                    raise RailPlanningError(
                        "no clear dedicated north-south rail corridor reaches "
                        f"{item} service {shard_index}/{shard_count}"
                    )
                line_x, loading_y, unloading_y = geometry
                selected_x.append(line_x)
                suffix = f"-{shard_index:02d}" if shard_count > 1 else ""
                label = f" {shard_index:02d}" if shard_count > 1 else ""
                service_id = f"{self.mission.spec.id}-{item}-shuttle{suffix}"
                services.append(
                    RailServiceGeometry(
                        service_id=service_id,
                        item=item,
                        target_rate=shard_rate,
                        minimum_rate=shard_rate * 0.8,
                        line_x=line_x,
                        loading_stop_y=loading_y,
                        unloading_stop_y=unloading_y,
                        loading_station=(
                            f"FC {self.mission.spec.id} {item} Load{label}"
                        ),
                        unloading_station=(
                            f"FC {self.mission.spec.id} {item} Unload{label}"
                        ),
                    )
                )
        return tuple(services)

    def services_for_routing(
        self,
        services: Iterable[RailServiceGeometry],
        patches: dict[str, dict[str, Any]],
    ) -> tuple[RailServiceGeometry, ...]:
        item_order = {item: index for index, item in enumerate(self.supported_items)}
        return tuple(
            sorted(
                services,
                key=lambda service: (
                    item_order.get(service.item, len(item_order)),
                    -abs(
                        service.line_x
                        - Position.from_dict(patches[service.item].get("center")).x
                    ),
                    service.service_id,
                ),
            )
        )

    @staticmethod
    def line_candidates(
        patch_x: float,
        zone: dict[str, Any],
        *,
        preferred_x: float | None = None,
        secondary_x: float | None = None,
    ) -> tuple[int, ...]:
        minimum_x = math.ceil(float(zone["left_top_x"]) + 28)
        maximum_x = math.floor(float(zone["right_bottom_x"]) - 28)
        available = [value for value in range(minimum_x, maximum_x + 1) if value % 2]
        preferred_x = patch_x if preferred_x is None else preferred_x
        outward = 1 if preferred_x >= patch_x else -1
        preferred_offsets = (
            0,
            *(
                value
                for distance in range(4, 133, 4)
                for value in (outward * distance, -outward * distance)
            ),
        )
        preferred = [odd_nearest(preferred_x + offset) for offset in preferred_offsets]
        if secondary_x is not None:
            preferred.extend(
                odd_nearest(secondary_x + offset) for offset in preferred_offsets
            )
        fallback = sorted(
            available,
            key=lambda value: (
                abs(value - preferred_x),
                abs(value - patch_x),
                value > preferred_x,
                value,
            ),
        )
        return tuple(
            dict.fromkeys(
                value
                for value in (*preferred, *fallback)
                if minimum_x <= value <= maximum_x
            )
        )

    @staticmethod
    def line_is_clear(
        line_x: int,
        loading_y: int,
        unloading_y: int,
        blocked: set[tuple[int, int]],
        zone: dict[str, Any],
    ) -> bool:
        def area_is_clear(
            minimum_x: int,
            maximum_x: int,
            minimum_y: int,
            maximum_y: int,
        ) -> bool:
            return not any(
                (x, y) in blocked
                for x in range(minimum_x, maximum_x + 1)
                for y in range(minimum_y, maximum_y + 1)
            )

        for y in range(loading_y - 6, unloading_y + 7):
            position = Position(line_x, y)
            if not position_in_zone(position, zone):
                return False
            if any((x, y) in blocked for x in range(line_x - 1, line_x + 2)):
                return False
        station_areas = (
            (line_x + 1, line_x + 3, loading_y - 1, loading_y + 1),
            (line_x - 28, line_x + 28, loading_y + 5, loading_y + 35),
            (line_x - 3, line_x - 1, unloading_y - 1, unloading_y + 1),
            (line_x - 4, line_x + 4, unloading_y - 34, unloading_y - 7),
        )
        for minimum_x, maximum_x, minimum_y, maximum_y in station_areas:
            corners = (
                Position(minimum_x, minimum_y),
                Position(maximum_x, minimum_y),
                Position(minimum_x, maximum_y),
                Position(maximum_x, maximum_y),
            )
            if not all(position_in_zone(position, zone) for position in corners):
                return False
            if not area_is_clear(
                minimum_x,
                maximum_x,
                minimum_y,
                maximum_y,
            ):
                return False
        return True

    @staticmethod
    def service_routing_reservation(
        service: RailServiceGeometry,
    ) -> set[tuple[int, int]]:
        areas = (
            (
                service.line_x - 2,
                service.line_x + 2,
                service.loading_stop_y - 6,
                service.unloading_stop_y + 6,
            ),
            (
                service.line_x - 18,
                service.line_x + 18,
                service.loading_stop_y + 5,
                service.loading_stop_y + 35,
            ),
            (
                service.line_x - 4,
                service.line_x + 4,
                service.unloading_stop_y - 34,
                service.unloading_stop_y + 3,
            ),
        )
        return {
            (x, y)
            for minimum_x, maximum_x, minimum_y, maximum_y in areas
            for x in range(minimum_x, maximum_x + 1)
            for y in range(minimum_y, maximum_y + 1)
        }

    def mission_zone(self, surface: str) -> dict[str, Any]:
        for value in self.mission.envelope.expansion_zones:
            if str(value.get("surface", "")) == surface:
                return dict(value.get("area") or value)
        raise RailPlanningError("mission has no approved rail expansion zone")

    @staticmethod
    def surveyed_zone(
        zone: dict[str, Any],
        context: dict[str, Any],
    ) -> dict[str, Any]:
        center_data = context.get("center")
        radius = float(context.get("radius", 0) or 0)
        if not isinstance(center_data, dict) or radius <= 0:
            return zone
        center = Position.from_dict(center_data)
        surveyed = {
            **zone,
            "left_top_x": max(
                float(zone["left_top_x"]),
                center.x - radius + 1,
            ),
            "left_top_y": max(
                float(zone["left_top_y"]),
                center.y - radius + 1,
            ),
            "right_bottom_x": min(
                float(zone["right_bottom_x"]),
                center.x + radius - 1,
            ),
            "right_bottom_y": min(
                float(zone["right_bottom_y"]),
                center.y + radius - 1,
            ),
        }
        if (
            surveyed["right_bottom_x"] <= surveyed["left_top_x"]
            or surveyed["right_bottom_y"] <= surveyed["left_top_y"]
        ):
            raise RailPlanningError(
                "rail mission zone does not overlap the bounded site survey"
            )
        return surveyed

    @staticmethod
    def require_positions_in_zone(
        previews: Iterable[dict[str, Any]],
        zone: dict[str, Any],
    ) -> None:
        outside = [
            value
            for value in previews
            if not position_in_zone(
                Position.from_dict(value.get("position")),
                zone,
            )
        ]
        if outside:
            first = Position.from_dict(outside[0].get("position"))
            name = str(outside[0].get("name", "") or "entity")
            raise RailPlanningError(
                "compiled rail geometry leaves the approved zone at "
                f"{first.x:g},{first.y:g} ({name}, {len(outside)} in all)"
            )
