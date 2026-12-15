from __future__ import annotations

import hashlib
import json
import math
import os
import time
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor, TimeoutError
from dataclasses import dataclass

MAX_LAYOUT_CANDIDATES = 256
# The layout search is bounded by counts, so the same request gives the same
# plan on a fast and a slow machine: at most MAX_LAYOUT_CANDIDATES packings are
# scored and at most MAX_COMPOSE_ATTEMPTS of them are routed. The wall-clock
# deadline is only a backstop against a hung search and must stay far above
# the time those counts need.
MAX_COMPOSE_ATTEMPTS = 48
DEFAULT_LAYOUT_DEADLINE_SECONDS = 120.0


def layout_deadline_seconds() -> float:
    """Wall-clock backstop for one layout search.

    The search is bounded by counts (see ``MAX_COMPOSE_ATTEMPTS``), so this
    only guards against a hung search. ``FC_LAYOUT_DEADLINE_SECONDS``
    overrides it; a value too small for the host brings back
    machine-dependent plans.
    """

    try:
        value = float(os.environ.get("FC_LAYOUT_DEADLINE_SECONDS", ""))
    except ValueError:
        return DEFAULT_LAYOUT_DEADLINE_SECONDS
    return value if value > 0 else DEFAULT_LAYOUT_DEADLINE_SECONDS


class CompactLayoutError(ValueError):
    pass


@dataclass(frozen=True)
class PackPort:
    id: str
    x: int
    y: int
    facing: int
    material_kind: str = "item"
    material_name: str = ""
    direction: str = "input"


@dataclass(frozen=True)
class PackBlock:
    id: str
    depth: int
    width: int
    height: int
    rotations: tuple[int, ...] = (0, 1)
    material_count: int = 0
    pole_count: int = 0
    occupied_tiles: tuple[tuple[int, int], ...] = ()
    ports: tuple[PackPort, ...] = ()
    route_tiles: tuple[tuple[int, int], ...] = ()

    def dimensions(self, rotation: int) -> tuple[int, int]:
        return (
            (self.height, self.width)
            if int(rotation) % 2
            else (self.width, self.height)
        )

    def shape(self, rotation: int) -> frozenset[tuple[int, int]]:
        source = (
            self.occupied_tiles
            if self.occupied_tiles
            else tuple(
                (x, y)
                for x in range(self.width)
                for y in range(self.height)
            )
        )
        return self.rotated_tiles(source, rotation)

    def routing_shape(self, rotation: int) -> frozenset[tuple[int, int]]:
        return self.rotated_tiles(self.route_tiles, rotation)

    def rotated_tiles(
        self,
        source: tuple[tuple[int, int], ...],
        rotation: int,
    ) -> frozenset[tuple[int, int]]:
        turns = int(rotation) % 4
        if turns == 0:
            return frozenset(source)
        if turns == 1:
            return frozenset(
                (self.height - 1 - y, x) for x, y in source
            )
        if turns == 2:
            return frozenset(
                (self.width - 1 - x, self.height - 1 - y)
                for x, y in source
            )
        return frozenset(
            (y, self.width - 1 - x) for x, y in source
        )


@dataclass(frozen=True)
class PackFlow:
    id: str
    source_id: str
    target_id: str
    rate_per_minute: float
    source_port_id: str = ""
    target_port_id: str = ""
    material_kind: str = "item"
    material_name: str = ""


@dataclass(frozen=True)
class PackedPlacement:
    block_id: str
    x: int
    y: int
    width: int
    height: int
    rotation: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    @property
    def center(self) -> tuple[float, float]:
        return (
            self.x + self.width / 2,
            self.y + self.height / 2,
        )

    def to_dict(self) -> dict[str, int | str]:
        return {
            "block_id": self.block_id,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "rotation": self.rotation,
        }


@dataclass(frozen=True)
class PackedCandidate:
    id: str
    placements: tuple[PackedPlacement, ...]
    strategy: str
    gap: int

    @property
    def fingerprint(self) -> str:
        encoded = json.dumps(
            {
                "placements": [
                    value.to_dict()
                    for value in sorted(
                        self.placements,
                        key=lambda item: item.block_id,
                    )
                ],
                "strategy": self.strategy,
                "gap": self.gap,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class CandidateEvaluation:
    candidate_id: str
    valid: bool
    area: int
    width: int
    height: int
    route_tiles: int
    underground_pairs: int
    pole_count: int
    material_count: int
    fingerprint: str
    reason: str = ""
    clearance_penalty: int = 0

    @property
    def ordering_key(
        self,
    ) -> tuple[int, int, int, int, int, int, str]:
        return (
            self.clearance_penalty,
            self.area,
            self.route_tiles,
            self.underground_pairs,
            self.pole_count,
            self.material_count,
            self.fingerprint,
        )


@dataclass(frozen=True)
class PackedLayout:
    candidate: PackedCandidate
    evaluation: CandidateEvaluation
    evaluated_candidates: int
    planner_workers: int
    elapsed_seconds: float
    ranked_candidates: tuple[
        tuple[PackedCandidate, CandidateEvaluation],
        ...,
    ] = ()


class CompactLayoutSearch:
    def __init__(
        self,
        *,
        maximum_candidates: int = MAX_LAYOUT_CANDIDATES,
        deadline_seconds: float = DEFAULT_LAYOUT_DEADLINE_SECONDS,
    ):
        self.maximum_candidates = min(
            MAX_LAYOUT_CANDIDATES,
            max(1, int(maximum_candidates)),
        )
        self.deadline_seconds = max(0.1, float(deadline_seconds))

    @staticmethod
    def default_workers() -> int:
        return min(4, max(1, (os.cpu_count() or 1) - 1))

    def search(
        self,
        blocks: Iterable[PackBlock],
        flows: Iterable[PackFlow],
        *,
        width: int,
        height: int,
        seed: int,
        planner_workers: int | None = None,
    ) -> PackedLayout:
        started = time.monotonic()
        normalized_blocks = tuple(
            sorted(blocks, key=lambda value: value.id)
        )
        normalized_flows = tuple(
            sorted(flows, key=lambda value: value.id)
        )
        if not normalized_blocks:
            raise CompactLayoutError(
                "compact layout requires at least one block"
            )
        if len({value.id for value in normalized_blocks}) != len(
            normalized_blocks
        ):
            raise CompactLayoutError("compact block IDs must be unique")
        known_blocks = {value.id for value in normalized_blocks}
        missing_flow_blocks = sorted(
            {
                value
                for flow in normalized_flows
                for value in (flow.source_id, flow.target_id)
                if value and value not in known_blocks
            }
        )
        if missing_flow_blocks:
            raise CompactLayoutError(
                "compact flows reference unknown blocks: "
                + ", ".join(missing_flow_blocks)
            )
        if width <= 0 or height <= 0:
            raise CompactLayoutError(
                "compact layout bounds must be positive"
            )
        candidates = _generate_candidates(
            normalized_blocks,
            normalized_flows,
            int(width),
            int(height),
            int(seed),
            self.maximum_candidates,
        )
        if not candidates:
            raise CompactLayoutError(
                f"no compact packing fits inside {width}x{height}"
            )
        worker_count = (
            self.default_workers()
            if planner_workers is None
            else min(4, max(1, int(planner_workers)))
        )
        jobs = tuple(
            (
                candidate,
                normalized_blocks,
                normalized_flows,
                int(width),
                int(height),
            )
            for candidate in candidates
        )
        remaining = self.deadline_seconds - (
            time.monotonic() - started
        )
        if remaining <= 0:
            raise CompactLayoutError(
                "compact candidate generation exceeded the layout deadline"
            )
        if worker_count == 1:
            evaluations = tuple(
                _evaluate_candidate(job) for job in jobs
            )
        else:
            executor = ProcessPoolExecutor(max_workers=worker_count)
            try:
                evaluations = tuple(
                    executor.map(
                        _evaluate_candidate,
                        jobs,
                        timeout=remaining,
                        chunksize=max(1, len(jobs) // (worker_count * 4)),
                    )
                )
            except TimeoutError as exc:
                executor.shutdown(wait=False, cancel_futures=True)
                raise CompactLayoutError(
                    "parallel compact layout evaluation exceeded "
                    f"{self.deadline_seconds:g} seconds"
                ) from exc
            else:
                executor.shutdown(wait=True)
        elapsed = time.monotonic() - started
        if elapsed > self.deadline_seconds:
            raise CompactLayoutError(
                "compact layout evaluation exceeded "
                f"{self.deadline_seconds:g} seconds"
            )
        valid = {
            value.candidate_id: value
            for value in evaluations
            if value.valid
        }
        if not valid:
            reasons = "; ".join(
                sorted(
                    {
                        value.reason
                        for value in evaluations
                        if value.reason
                    }
                )
            )
            raise CompactLayoutError(
                "no compact candidate passed deterministic validation"
                + (f": {reasons}" if reasons else "")
            )
        candidate_by_id = {value.id: value for value in candidates}
        winner_evaluation = min(
            valid.values(),
            key=lambda value: value.ordering_key,
        )
        ranked = tuple(
            sorted(
                (
                    (candidate_by_id[value.candidate_id], value)
                    for value in valid.values()
                ),
                key=lambda value: value[1].ordering_key,
            )
        )
        return PackedLayout(
            candidate=candidate_by_id[winner_evaluation.candidate_id],
            evaluation=winner_evaluation,
            evaluated_candidates=len(evaluations),
            planner_workers=worker_count,
            elapsed_seconds=elapsed,
            ranked_candidates=ranked,
        )


def _generate_candidates(
    blocks: tuple[PackBlock, ...],
    flows: tuple[PackFlow, ...],
    width: int,
    height: int,
    seed: int,
    maximum_candidates: int,
) -> tuple[PackedCandidate, ...]:
    if any(value.occupied_tiles for value in blocks):
        maximum_candidates = min(maximum_candidates, 64)
    flow_weight: dict[str, float] = {value.id: 0.0 for value in blocks}
    for flow in flows:
        if flow.source_id:
            flow_weight[flow.source_id] += max(
                1.0,
                flow.rate_per_minute,
            )
        if flow.target_id:
            flow_weight[flow.target_id] += max(
                1.0,
                flow.rate_per_minute,
            )
    orders = _block_orders(blocks, flow_weight, seed)
    orientation_options = [
        tuple(sorted(set(value.rotations)))
        for value in blocks
    ]
    orientation_products = _orientation_assignments(
        tuple(orientation_options),
        maximum_candidates,
    )
    families = tuple(
        (order_name, order, gap, bias)
        for order_name, order in orders
        for gap in (0, 1, 2, 3)
        for bias in ("area-yx", "area-xy", "flow-yx", "flow-xy")
    )
    candidates: dict[str, PackedCandidate] = {}
    for round_index in range(len(orientation_products)):
        for family_index, (
            order_name,
            order,
            gap,
            bias,
        ) in enumerate(families):
            rotations = orientation_products[
                (family_index * 17 + round_index) % len(orientation_products)
            ]
            rotation_by_id = {
                block.id: int(rotation) % 4
                for block, rotation in zip(blocks, rotations, strict=False)
            }
            placements = _corner_pack(
                order,
                rotation_by_id,
                flows,
                width,
                height,
                gap,
                bias,
            )
            if placements is None:
                continue
            candidate = PackedCandidate(
                id="",
                placements=placements,
                strategy=f"{order_name}:{bias}",
                gap=gap,
            )
            candidate_id = f"candidate-{candidate.fingerprint[:16]}"
            candidate = PackedCandidate(
                candidate_id,
                candidate.placements,
                candidate.strategy,
                candidate.gap,
            )
            candidates.setdefault(candidate.fingerprint, candidate)
            if len(candidates) >= maximum_candidates:
                return tuple(
                    sorted(
                        candidates.values(),
                        key=lambda value: value.fingerprint,
                    )
                )
    return tuple(
        sorted(
            candidates.values(),
            key=lambda value: value.fingerprint,
        )
    )


def _orientation_assignments(
    options: tuple[tuple[int, ...], ...],
    limit: int,
) -> tuple[tuple[int, ...], ...]:
    if not options:
        return ((),)
    total = math.prod(len(value) for value in options)
    count = min(total, max(1, int(limit)))
    stride = 2654435761
    while math.gcd(stride, total) != 1:
        stride += 2
    assignments: list[tuple[int, ...]] = []
    for sequence in range(count):
        encoded = (sequence * stride) % total
        values = [0] * len(options)
        for index in range(len(options) - 1, -1, -1):
            choices = options[index]
            encoded, choice = divmod(encoded, len(choices))
            values[index] = choices[choice]
        assignments.append(tuple(values))
    return tuple(assignments)


def _block_orders(
    blocks: tuple[PackBlock, ...],
    flow_weight: dict[str, float],
    seed: int,
) -> tuple[tuple[str, tuple[PackBlock, ...]], ...]:
    orders = (
        (
            "depth",
            tuple(sorted(blocks, key=lambda value: (value.depth, value.id))),
        ),
        (
            "reverse-depth",
            tuple(
                sorted(
                    blocks,
                    key=lambda value: (-value.depth, value.id),
                )
            ),
        ),
        (
            "area",
            tuple(
                sorted(
                    blocks,
                    key=lambda value: (
                        -(value.width * value.height),
                        value.depth,
                        value.id,
                    ),
                )
            ),
        ),
        (
            "connected",
            tuple(
                sorted(
                    blocks,
                    key=lambda value: (
                        -flow_weight[value.id],
                        value.depth,
                        value.id,
                    ),
                )
            ),
        ),
        (
            "seeded",
            tuple(
                sorted(
                    blocks,
                    key=lambda value: (
                        _stable_seed_key(seed, value.id),
                        value.id,
                    ),
                )
            ),
        ),
    )
    unique: dict[tuple[str, ...], tuple[str, tuple[PackBlock, ...]]] = {}
    for name, values in orders:
        unique.setdefault(
            tuple(value.id for value in values),
            (name, values),
        )
    return tuple(unique.values())


def _corner_pack(
    order: tuple[PackBlock, ...],
    rotation_by_id: dict[str, int],
    flows: tuple[PackFlow, ...],
    width: int,
    height: int,
    gap: int,
    bias: str,
) -> tuple[PackedPlacement, ...] | None:
    placements: dict[str, PackedPlacement] = {}
    block_by_id = {value.id: value for value in order}
    shape_mode = any(value.occupied_tiles for value in order)
    clearance_rows: dict[int, int] = {}
    shape_rows_by_key: dict[
        tuple[str, int],
        tuple[tuple[int, int], ...],
    ] = {}
    for block in order:
        rotation = rotation_by_id[block.id]
        block_width, block_height = block.dimensions(rotation)
        local_shape_rows = ()
        if shape_mode:
            shape_key = (block.id, rotation)
            local_shape_rows = shape_rows_by_key.get(shape_key, ())
            if not local_shape_rows:
                rows: dict[int, int] = {}
                for tile_x, tile_y in block.shape(rotation):
                    rows[tile_y] = rows.get(tile_y, 0) | (
                        1 << tile_x
                    )
                local_shape_rows = tuple(sorted(rows.items()))
                shape_rows_by_key[shape_key] = local_shape_rows
        x_values = {0}
        y_values = {0}
        for placed in placements.values():
            x_values.update(
                {
                    placed.right + gap,
                    max(0, placed.x - block_width - gap),
                }
            )
            y_values.update(
                {
                    placed.bottom + gap,
                    max(0, placed.y - block_height - gap),
                }
            )
        if shape_mode:
            x_values.update(range(0, width - block_width + 1))
            y_values.update(range(0, height - block_height + 1))
        options: list[
            tuple[
                tuple[float, ...],
                PackedPlacement,
            ]
        ] = []
        for y in sorted(y_values):
            for x in sorted(x_values):
                candidate = PackedPlacement(
                    block.id,
                    x,
                    y,
                    block_width,
                    block_height,
                    rotation,
                )
                if candidate.right > width or candidate.bottom > height:
                    continue
                if shape_mode:
                    if any(
                        (row_mask << x)
                        & clearance_rows.get(y + row_y, 0)
                        for row_y, row_mask in local_shape_rows
                    ):
                        continue
                elif any(
                    _placements_overlap(candidate, value, gap)
                    for value in placements.values()
                ):
                    continue
                all_placements = (*placements.values(), candidate)
                bounds_width = max(value.right for value in all_placements)
                bounds_height = max(value.bottom for value in all_placements)
                area = bounds_width * bounds_height
                flow_distance = _placed_flow_distance(
                    candidate,
                    placements,
                    flows,
                    block_by_id,
                )
                if bias == "area-yx":
                    key = (
                        area,
                        flow_distance,
                        bounds_height,
                        bounds_width,
                        y,
                        x,
                    )
                elif bias == "area-xy":
                    key = (
                        area,
                        flow_distance,
                        bounds_width,
                        bounds_height,
                        x,
                        y,
                    )
                elif bias == "flow-yx":
                    key = (
                        flow_distance,
                        area,
                        bounds_height,
                        bounds_width,
                        y,
                        x,
                    )
                else:
                    key = (
                        flow_distance,
                        area,
                        bounds_width,
                        bounds_height,
                        x,
                        y,
                    )
                options.append((key, candidate))
        if not options:
            return None
        selected = min(options, key=lambda value: value[0])
        placements[block.id] = selected[1]
        if shape_mode:
            for row_y, row_mask in local_shape_rows:
                shifted = row_mask << selected[1].x
                expanded = shifted
                for distance in range(1, gap + 1):
                    expanded |= shifted << distance
                    expanded |= shifted >> distance
                for target_y in range(
                    selected[1].y + row_y - gap,
                    selected[1].y + row_y + gap + 1,
                ):
                    clearance_rows[target_y] = (
                        clearance_rows.get(target_y, 0) | expanded
                    )
    return tuple(
        sorted(placements.values(), key=lambda value: value.block_id)
    )


def _evaluate_candidate(
    job: tuple[
        PackedCandidate,
        tuple[PackBlock, ...],
        tuple[PackFlow, ...],
        int,
        int,
    ],
) -> CandidateEvaluation:
    candidate, blocks, flows, maximum_width, maximum_height = job
    placements = {
        value.block_id: value for value in candidate.placements
    }
    if len(placements) != len(blocks):
        return CandidateEvaluation(
            candidate.id,
            False,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            candidate.fingerprint,
            "candidate does not place every block",
        )
    values = tuple(placements.values())
    block_by_id = {value.id: value for value in blocks}
    if any(
        left.block_id != right.block_id
        and _pack_blocks_overlap(
            left,
            block_by_id[left.block_id],
            right,
            block_by_id[right.block_id],
            0,
        )
        for left in values
        for right in values
    ):
        return CandidateEvaluation(
            candidate.id,
            False,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            candidate.fingerprint,
            "candidate rectangles overlap",
        )
    width = max(value.right for value in values)
    height = max(value.bottom for value in values)
    if width > maximum_width or height > maximum_height:
        return CandidateEvaluation(
            candidate.id,
            False,
            width * height,
            width,
            height,
            0,
            0,
            0,
            0,
            candidate.fingerprint,
            "candidate exceeds district bounds",
        )
    occupied_by_block = {
        placement.block_id: {
            (placement.x + tile_x, placement.y + tile_y)
            for tile_x, tile_y in block_by_id[
                placement.block_id
            ].shape(placement.rotation)
        }
        for placement in values
    }
    routable_by_block = {
        placement.block_id: {
            (placement.x + tile_x, placement.y + tile_y)
            for tile_x, tile_y in block_by_id[
                placement.block_id
            ].routing_shape(placement.rotation)
        }
        for placement in values
    }
    for left in values:
        for right in values:
            if left.block_id >= right.block_id:
                continue
            if (
                routable_by_block[left.block_id]
                & occupied_by_block[right.block_id]
                or routable_by_block[right.block_id]
                & occupied_by_block[left.block_id]
                or routable_by_block[left.block_id]
                & routable_by_block[right.block_id]
            ):
                return _invalid_candidate(
                    candidate,
                    width,
                    height,
                    "candidate port clearances overlap block geometry",
                )
    occupied = set().union(*occupied_by_block.values())
    routable = set().union(*routable_by_block.values())
    blocked = occupied - routable
    route_tiles = 0
    for flow in flows:
        source = placements.get(flow.source_id)
        target = placements.get(flow.target_id)
        if target is None:
            continue
        target_geometry = _placed_port_geometry(
            target,
            block_by_id[target.block_id],
            flow.target_port_id,
        )
        target_position = (
            target_geometry[0] if target_geometry is not None else None
        )
        if flow.target_port_id and target_position is None:
            return _invalid_candidate(
                candidate,
                width,
                height,
                f"flow {flow.id} has no target port",
            )
        if target_position is not None and not _port_can_escape(
            target_position,
            target_geometry[1],
            blocked,
            maximum_width,
            maximum_height,
        ):
            return _invalid_candidate(
                candidate,
                width,
                height,
                f"flow {flow.id} target port cannot escape",
            )
        if source is None:
            if target_position is not None:
                route_tiles += min(
                    target_position[0],
                    target_position[1],
                    maximum_width - 1 - target_position[0],
                    maximum_height - 1 - target_position[1],
                )
            continue
        source_geometry = _placed_port_geometry(
            source,
            block_by_id[source.block_id],
            flow.source_port_id,
        )
        source_position = (
            source_geometry[0] if source_geometry is not None else None
        )
        if flow.source_port_id and source_position is None:
            return _invalid_candidate(
                candidate,
                width,
                height,
                f"flow {flow.id} has no source port",
            )
        if source_position is not None and not _port_can_escape(
            source_position,
            source_geometry[1],
            blocked,
            maximum_width,
            maximum_height,
        ):
            return _invalid_candidate(
                candidate,
                width,
                height,
                f"flow {flow.id} source port cannot escape",
            )
        source_point = source_position or source.center
        target_point = target_position or target.center
        route_tiles += math.ceil(
            abs(source_point[0] - target_point[0])
            + abs(source_point[1] - target_point[1])
        )
    return CandidateEvaluation(
        candidate.id,
        True,
        width * height,
        width,
        height,
        route_tiles,
        0,
        sum(block_by_id[value.block_id].pole_count for value in values),
        sum(
            block_by_id[value.block_id].material_count
            for value in values
        ),
        candidate.fingerprint,
        clearance_penalty=(
            abs(candidate.gap - 2)
            if any(value.ports for value in blocks) and flows
            else 0
        ),
    )


def _placements_overlap(
    left: PackedPlacement,
    right: PackedPlacement,
    gap: int,
) -> bool:
    return not (
        left.right + gap <= right.x
        or right.right + gap <= left.x
        or left.bottom + gap <= right.y
        or right.bottom + gap <= left.y
    )


def _pack_blocks_overlap(
    left: PackedPlacement,
    left_block: PackBlock,
    right: PackedPlacement,
    right_block: PackBlock,
    gap: int,
) -> bool:
    if not left_block.occupied_tiles and not right_block.occupied_tiles:
        return _placements_overlap(left, right, gap)
    if not _placements_overlap(left, right, 0) and gap <= 0:
        return False
    left_shape = {
        (left.x + x, left.y + y)
        for x, y in left_block.shape(left.rotation)
    }
    right_shape = {
        (right.x + x, right.y + y)
        for x, y in right_block.shape(right.rotation)
    }
    if gap <= 0:
        return not left_shape.isdisjoint(right_shape)
    if not _placements_overlap(left, right, gap):
        return False
    expanded_left = {
        (x + dx, y + dy)
        for x, y in left_shape
        for dx in range(-gap, gap + 1)
        for dy in range(-gap, gap + 1)
    }
    return not expanded_left.isdisjoint(right_shape)


def _placed_flow_distance(
    candidate: PackedPlacement,
    placements: dict[str, PackedPlacement],
    flows: tuple[PackFlow, ...],
    blocks: dict[str, PackBlock],
) -> float:
    total = 0.0
    matched = False
    for flow in flows:
        other_id = ""
        if flow.source_id == candidate.block_id:
            other_id = flow.target_id
        elif flow.target_id == candidate.block_id:
            other_id = flow.source_id
        other = placements.get(other_id)
        if other is None:
            continue
        matched = True
        candidate_port_id = (
            flow.source_port_id
            if flow.source_id == candidate.block_id
            else flow.target_port_id
        )
        other_port_id = (
            flow.target_port_id
            if flow.source_id == candidate.block_id
            else flow.source_port_id
        )
        candidate_point = _placed_port_position(
            candidate,
            blocks[candidate.block_id],
            candidate_port_id,
        ) or candidate.center
        other_point = _placed_port_position(
            other,
            blocks[other.block_id],
            other_port_id,
        ) or other.center
        total += (
            abs(candidate_point[0] - other_point[0])
            + abs(candidate_point[1] - other_point[1])
        ) * max(1.0, flow.rate_per_minute)
    return total if matched else 0.0


def _placed_port_position(
    placement: PackedPlacement,
    block: PackBlock,
    port_id: str,
) -> tuple[int, int] | None:
    geometry = _placed_port_geometry(placement, block, port_id)
    return geometry[0] if geometry is not None else None


def _placed_port_geometry(
    placement: PackedPlacement,
    block: PackBlock,
    port_id: str,
) -> tuple[tuple[int, int], int] | None:
    if not port_id:
        return None
    port = next((value for value in block.ports if value.id == port_id), None)
    if port is None:
        return None
    turns = int(placement.rotation) % 4
    if turns == 0:
        x, y = port.x, port.y
    elif turns == 1:
        x, y = block.height - 1 - port.y, port.x
    elif turns == 2:
        x, y = block.width - 1 - port.x, block.height - 1 - port.y
    else:
        x, y = port.y, block.width - 1 - port.x
    return (
        (placement.x + x, placement.y + y),
        (int(port.facing) + turns * 4) % 16,
    )


def _port_can_escape(
    position: tuple[int, int],
    facing: int,
    occupied: set[tuple[int, int]],
    width: int,
    height: int,
) -> bool:
    x, y = position
    offset = {
        0: (0, -1),
        4: (1, 0),
        8: (0, 1),
        12: (-1, 0),
    }.get(int(facing) % 16)
    if offset is None:
        return False
    next_position = (x + offset[0], y + offset[1])
    return next_position not in occupied or not (
        0 <= next_position[0] < width
        and 0 <= next_position[1] < height
    )


def _invalid_candidate(
    candidate: PackedCandidate,
    width: int,
    height: int,
    reason: str,
) -> CandidateEvaluation:
    return CandidateEvaluation(
        candidate.id,
        False,
        width * height,
        width,
        height,
        0,
        0,
        0,
        0,
        candidate.fingerprint,
        reason,
    )


def _stable_seed_key(seed: int, value: str) -> str:
    return hashlib.sha256(
        f"{int(seed)}:{value}".encode()
    ).hexdigest()
