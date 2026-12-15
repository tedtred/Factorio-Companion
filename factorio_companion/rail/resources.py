"""Resource-patch selection and mining-drill sizing for rail outposts."""

from __future__ import annotations

import math
from typing import Any

from factorio_companion.models import Position, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog

from .routing import box_tiles
from .types import PatchTooSmall, RailPlanningError, RailServiceGeometry

# Tiles kept between an ore patch and the edge of the approved zone, so the
# drills, their belts and their poles all fit inside.
PATCH_ZONE_MARGIN = 8.0


class RailResourcePlanner:
    def __init__(
        self,
        snapshot: WorldSnapshot,
        catalog: PrototypeCatalog,
        supported_items: tuple[str, ...],
        mining_capacity_headroom: float,
    ) -> None:
        self.snapshot = snapshot
        self.catalog = catalog
        self.supported_items = supported_items
        self.mining_capacity_headroom = mining_capacity_headroom
        self.mining_productivity_bonus = 0.0
        self.selected_patches: dict[str, dict[str, Any]] = {}

    def set_productivity_bonus(self, value: float) -> None:
        self.mining_productivity_bonus = max(0.0, float(value))

    def patch_candidates(self) -> dict[str, tuple[dict[str, Any], ...]]:
        context = self.snapshot.site_context or {}
        raw = context.get("resource_patch_clusters") or context.get(
            "resource_patches",
            [],
        )
        grouped: dict[str, list[dict[str, Any]]] = {
            item: [] for item in self.supported_items
        }
        for value in raw:
            name = str(value.get("name", ""))
            if name in grouped:
                grouped[name].append(dict(value))
        return {
            item: tuple(
                sorted(
                    values,
                    key=lambda value: (
                        float(value.get("minimum_y", 0)),
                        float(value.get("minimum_x", 0)),
                        str(value.get("id", "")),
                    ),
                )
            )
            for item, values in grouped.items()
            if values
        }

    def select_patches(
        self,
        rates: dict[str, float],
        center: Position,
        zone: dict[str, Any] | None = None,
    ) -> dict[str, dict[str, Any]]:
        candidates = self.patch_candidates()
        selected: dict[str, dict[str, Any]] = {}
        for item in self.supported_items:
            required = self.minimum_drills(item, rates[item])
            available = list(candidates.get(item, ()))
            if not available:
                raise RailPlanningError(f"bounded survey is missing {item}")
            capable = [
                patch
                for patch in available
                if self.sample_count_in_patch(item, patch) >= required
            ]
            if not capable:
                raise RailPlanningError(
                    f"no surveyed {item} patch has {required} usable samples"
                )
            # A patch cut off by the edge of the survey is only partly known,
            # and a mine on it would reach past the approved zone. Take one
            # that lies wholly inside whenever there is one.
            inside = [patch for patch in capable if self.patch_in_zone(patch, zone)]
            capable = inside or capable
            north = [
                patch
                for patch in capable
                if float(patch.get("maximum_y", math.inf)) < center.y + 20
            ]
            pool = north or capable
            selected[item] = min(
                pool,
                key=lambda patch: (
                    -self.patch_distance_squared(patch, center),
                    float(patch.get("minimum_y", 0)),
                    float(patch.get("minimum_x", 0)),
                    str(patch.get("id", "")),
                ),
            )
        self.selected_patches = selected
        return selected

    @staticmethod
    def patch_in_zone(
        patch: dict[str, Any],
        zone: dict[str, Any] | None,
        margin: float = PATCH_ZONE_MARGIN,
    ) -> bool:
        if zone is None:
            return True
        try:
            return (
                float(patch["minimum_x"]) >= float(zone["left_top_x"]) + margin
                and float(patch["maximum_x"]) <= float(zone["right_bottom_x"]) - margin
                and float(patch["minimum_y"]) >= float(zone["left_top_y"]) + margin
                and float(patch["maximum_y"]) <= float(zone["right_bottom_y"]) - margin
            )
        except (KeyError, TypeError, ValueError):
            return True

    def sample_count_in_patch(
        self,
        item: str,
        patch: dict[str, Any],
    ) -> int:
        return sum(
            1
            for value in (self.snapshot.site_context or {})
            .get("resource_samples_by_name", {})
            .get(item, [])
            if self.position_in_patch(
                Position.from_dict(value.get("position")),
                patch,
            )
        )

    @staticmethod
    def patch_distance_squared(
        patch: dict[str, Any],
        center: Position,
    ) -> float:
        patch_center = Position.from_dict(patch.get("center"))
        return (patch_center.x - center.x) ** 2 + (patch_center.y - center.y) ** 2

    @staticmethod
    def position_in_patch(
        position: Position,
        patch: dict[str, Any],
    ) -> bool:
        return float(patch.get("minimum_x", -math.inf)) <= position.x <= float(
            patch.get("maximum_x", math.inf)
        ) and float(patch.get("minimum_y", -math.inf)) <= position.y <= float(
            patch.get("maximum_y", math.inf)
        )

    def select_drills(
        self,
        service: RailServiceGeometry,
        context: dict[str, Any],
        blocked: set[tuple[int, int]],
    ) -> list[Position]:
        required = math.ceil(
            service.target_rate
            * self.mining_capacity_headroom
            / self.rate_per_drill(service.item)
        )
        samples = [
            Position.from_dict(value.get("position"))
            for value in context.get("resource_samples_by_name", {}).get(
                service.item,
                [],
            )
            if bool(
                value.get("placeable_entities", {}).get(
                    "electric-mining-drill",
                    True,
                )
            )
            if (
                service.item not in self.selected_patches
                or self.position_in_patch(
                    Position.from_dict(value.get("position")),
                    self.selected_patches[service.item],
                )
            )
        ]
        candidates = sorted(
            {
                Position(
                    math.floor(position.x) + 0.5,
                    math.floor(position.y) + 0.5,
                )
                for position in samples
            },
            key=lambda position: (
                -position.y,
                abs(position.x - service.line_x),
                position.x,
            ),
        )
        selected: list[Position] = []
        for candidate in candidates:
            footprint = box_tiles(candidate, 1)
            if footprint & blocked:
                continue
            if any(
                max(
                    abs(candidate.x - prior.x),
                    abs(candidate.y - prior.y),
                )
                < 5
                for prior in selected
            ):
                continue
            selected.append(candidate)
            if len(selected) >= required:
                return selected
        # The headroom is a margin, not part of the order. A patch that lost
        # a few spots to a tree, a pond or a rail still meets the rate with
        # the drills that do fit.
        minimum = self.minimum_drills(service.item, service.target_rate)
        if len(selected) >= minimum:
            return selected
        raise PatchTooSmall(service.item, minimum, len(selected))

    def minimum_drills(self, item: str, rate: float) -> int:
        """Drills that mine ``rate`` per minute with no margin at all."""

        return max(1, math.ceil(rate / self.rate_per_drill(item) - 1e-9))

    def rate_per_drill(self, item: str) -> float:
        drill = self.catalog.entities.get("electric-mining-drill")
        mining_speed = (
            drill.mining_speed if drill is not None and drill.mining_speed > 0 else 0.5
        )
        resource = self.catalog.resources.get(item)
        if resource is None:
            return 30.0
        amount = sum(
            product.amount * product.probability
            for product in resource.products
            if product.type == "item" and product.name == item
        )
        return (
            mining_speed
            / resource.mining_time
            * max(1.0, amount)
            * 60
            * (1.0 + self.mining_productivity_bonus)
        )
