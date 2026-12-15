from __future__ import annotations

import hashlib
import json
import math
import unittest
from dataclasses import replace

from factorio_companion.copilot_models import (
    CapabilitySnapshot,
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
    PlanAction,
    PlanSketch,
)
from factorio_companion.models import Direction, PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.procedural_planner import (
    BeltRouteStep,
    PrototypeCatalog,
)
from factorio_companion.rail.routing import (
    bounded_path_to_belt_network,
    existing_underground_interference,
    foreign_belt_egress_tiles,
    rail_underground_occupancy,
)
from factorio_companion.rail.validation import (
    validate_underground_endpoint_clearance,
)
from factorio_companion.rail_planner import (
    RailOutpostCapabilityPlanner,
    RailPlanningError,
)


def _catalog() -> PrototypeCatalog:
    entity_rows = [
        {
            "name": "straight-rail",
            "item": "rail",
            "type": "straight-rail",
        },
        {"name": "train-stop", "type": "train-stop"},
        {"name": "locomotive", "type": "locomotive"},
        {"name": "cargo-wagon", "type": "cargo-wagon"},
        {
            "name": "electric-mining-drill",
            "type": "mining-drill",
            "mining_speed": 0.5,
            "collision_box": {
                "left_top": {"x": -1.4, "y": -1.4},
                "right_bottom": {"x": 1.4, "y": 1.4},
            },
        },
        {"name": "transport-belt", "type": "transport-belt"},
        {
            "name": "underground-belt",
            "item": "underground-belt",
            "type": "underground-belt",
        },
        {"name": "fast-inserter", "type": "inserter"},
        {"name": "steel-chest", "type": "container"},
        {
            "name": "medium-electric-pole",
            "type": "electric-pole",
            "supply_area_distance": 3.5,
            "max_wire_distance": 9,
        },
    ]
    items = {row.get("item", row["name"]) for row in entity_rows} | {"coal"}
    return PrototypeCatalog.from_dict(
        {
            "items": [
                {
                    "name": name,
                    "stack_size": 100 if name in {"rail", "coal"} else 50,
                }
                for name in sorted(items)
            ],
            "entities": entity_rows,
            "resources": [
                {
                    "name": item,
                    "mining_time": 1,
                    "products": [{"name": item, "amount": 1}],
                }
                for item in ("iron-ore", "copper-ore")
            ],
        }
    )


def _samples(center_x: int) -> list[dict]:
    return [
        {
            "amount": 100_000,
            "position": {"x": x, "y": y},
        }
        for y in range(-150, -99)
        for x in range(center_x - 28, center_x + 29)
    ]


def _snapshot() -> WorldSnapshot:
    return WorldSnapshot(
        10,
        [
            PlayerSnapshot(
                1,
                "foreman",
                "player",
                "nauvis",
                Position(0, 0),
            )
        ],
        surfaces=["nauvis"],
        site_context={
            "center": {"x": 0, "y": 0},
            "blockers": [],
            "power_poles": [
                {
                    "name": "medium-electric-pole",
                    "position": {"x": 0.5, "y": 50.5},
                    "electric_network_id": 1,
                    "bounding_box": {
                        "left_top": {"x": 0.35, "y": 50.35},
                        "right_bottom": {"x": 0.65, "y": 50.65},
                    },
                }
            ],
            "resource_patches": [
                {
                    "name": "iron-ore",
                    "center": {"x": -42, "y": -125},
                    "minimum_x": -70,
                    "maximum_x": -14,
                    "minimum_y": -150,
                    "maximum_y": -100,
                },
                {
                    "name": "copper-ore",
                    "center": {"x": 42, "y": -125},
                    "minimum_x": 14,
                    "maximum_x": 70,
                    "minimum_y": -150,
                    "maximum_y": -100,
                },
            ],
            "resource_samples_by_name": {
                "iron-ore": _samples(-42),
                "copper-ore": _samples(42),
            },
            "water_rows": [],
            "water_coverage_complete": True,
            "rail_infrastructure": {
                "rails": [],
                "signals": [],
                "stops": [],
                "rolling_stock": [],
            },
        },
    )


def _mission() -> tuple[MissionState, MissionStage]:
    spec = MissionSpec(
        "rail-mission",
        "Build dedicated iron and copper rail outposts north of the depot.",
        "North ore rail outpost",
        1,
        "player",
    )
    envelope = MissionEnvelope(
        spec.id,
        1,
        "player",
        ("nauvis",),
        (
            {
                "id": "north",
                "surface": "nauvis",
                "left_top_x": -256,
                "left_top_y": -320,
                "right_bottom_x": 256,
                "right_bottom_y": 128,
            },
        ),
        material_budget={
            "rail": 4000,
            "train-stop": 8,
            "locomotive": 8,
            "cargo-wagon": 8,
            "electric-mining-drill": 160,
            "transport-belt": 5000,
            "underground-belt": 500,
            "fast-inserter": 500,
            "steel-chest": 200,
            "medium-electric-pole": 1000,
            "coal": 1000,
        },
        power_budget_kw=25_000,
        area_budget_tiles=300_000,
    )
    stage = MissionStage(
        "rail-stage",
        spec.id,
        20,
        "construction",
        "Mine and deliver iron and copper by dedicated rail.",
        verification={
            "domain": "rail-deliveries",
            "output_rates": {
                "iron-ore": 900.0,
                "copper-ore": 900.0,
            },
        },
    )
    return MissionState(spec, envelope, stages=(stage,)), stage


def _capabilities(catalog: PrototypeCatalog) -> CapabilitySnapshot:
    return CapabilitySnapshot.create(
        "player",
        10,
        entities=tuple(catalog.entities),
        surfaces=("nauvis",),
        technologies=("railway", "fast-inserter"),
    )


def _sketch(
    mission: MissionState,
    stage: MissionStage,
    capabilities: CapabilitySnapshot,
) -> PlanSketch:
    return PlanSketch(
        "rail-sketch",
        mission.spec.id,
        stage.id,
        stage.objective,
        ("nauvis",),
        zones=({"id": "north"},),
        blocks=tuple(
            {
                "id": f"{item}-service",
                "capability": RailOutpostCapabilityPlanner.id,
                "objective": f"Deliver {item}.",
                "target_item": item,
                "target_rate_per_minute": 900,
                "zone_id": "north",
            }
            for item in ("iron-ore", "copper-ore")
        ),
        logistics_modes=("dedicated-rail", "belt", "managed-chest"),
        strategy_preferences={"domain": "rail-deliveries"},
        capability_fingerprint=capabilities.fingerprint,
        sketch_schema=2,
    )


def test_belt_network_routing_never_enters_against_output_direction():
    network = {(0, 0): int(Direction.EAST)}

    route = bounded_path_to_belt_network(
        Position(2, 0),
        network,
        set(network),
        32,
    )

    assert route
    assert (math.floor(route[-1].x), math.floor(route[-1].y)) == (0, 0)
    assert (math.floor(route[-2].x), math.floor(route[-2].y)) != (1, 0)


def test_underground_clearance_rejects_opposing_auto_pair_ranges():
    actions = tuple(
        PlanAction(
            id=f"belt-{index}",
            type="build",
            description="test underground endpoint",
            payload={
                "entity": "underground-belt",
                "position": {"x": 0.5, "y": y},
                "direction": direction,
                "belt_to_ground_type": endpoint_type,
            },
        )
        for index, (y, direction, endpoint_type) in enumerate(
            (
                (-5.5, Direction.NORTH, "output"),
                (-0.5, Direction.NORTH, "input"),
                (1.5, Direction.SOUTH, "input"),
                (5.5, Direction.SOUTH, "output"),
            )
        )
    )

    with unittest.TestCase().assertRaisesRegex(
        RailPlanningError,
        "auto-pairing clearance conflict",
    ):
        validate_underground_endpoint_clearance(actions, max_span=5)


def test_rail_outpost_compiles_two_dedicated_services_deterministically():
    catalog = _catalog()
    mission, stage = _mission()
    capabilities = _capabilities(catalog)
    sketch = _sketch(mission, stage, capabilities)
    left = RailOutpostCapabilityPlanner(
        mission,
        stage,
        _snapshot(),
        catalog,
    ).compile(sketch, capabilities)
    right = RailOutpostCapabilityPlanner(
        mission,
        stage,
        _snapshot(),
        catalog,
    ).compile(sketch, capabilities)

    canonical = json.dumps(
        left.to_dict(),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    assert len(left.actions) == 2585
    assert (
        left.revision_hash
        == "6bbbe79b855695120bb5fc26af26352a236d2917768e42f6ac611699ae73fbb2"
    )
    assert (
        hashlib.sha256(canonical).hexdigest()
        == "f3d41d40b544b8816050b8062bfaca78dbec957a7f0587b4b152caed3c371a92"
    )
    assert left.revision_hash == right.revision_hash
    assert left.verification is not None
    assert left.verification.domain == "rail-deliveries"
    services = left.verification.contracts["services"]
    assert {service["item"] for service in services} == {
        "iron-ore",
        "copper-ore",
    }
    assert all(service["minimum_rate_per_minute"] == 720 for service in services)
    assert len(left.work_packages) == 2
    assert left.required_items["locomotive"] == 4
    assert left.required_items["cargo-wagon"] == 8
    assert left.required_items["coal"] == 200
    assert left.required_items["electric-mining-drill"] == 64
    assert left.required_items["fast-inserter"] == 224
    assert left.required_items["steel-chest"] == 144
    assert left.required_items["underground-belt"] >= 16
    assert len(
        [
            action
            for action in left.actions
            if action.payload.get("entity") == "underground-belt"
            and "loading-crossing" in action.description
        ]
    ) == 16
    build_entities_by_position: dict[tuple[float, float], list[str]] = {}
    for action in left.actions:
        if action.type != "build":
            continue
        position = action.payload["position"]
        build_entities_by_position.setdefault(
            (float(position["x"]), float(position["y"])),
            [],
        ).append(str(action.payload["entity"]))
    assert all(
        len(entities) == 1
        or set(entities).issubset(
            {"straight-rail", "locomotive", "cargo-wagon"}
        )
        for entities in build_entities_by_position.values()
    )
    action_by_id = {action.id: action for action in left.actions}
    rolling_stock = {"cargo-wagon", "fluid-wagon", "locomotive"}
    for block_id in {
        str(action.payload.get("block_id"))
        for action in left.actions
        if action.type == "build"
        and action.payload.get("entity") in rolling_stock
    }:
        train_actions = [
            action
            for action in left.actions
            if action.type == "build"
            and action.payload.get("block_id") == block_id
            and action.payload.get("entity") in rolling_stock
        ]
        static_actions = [
            action
            for action in left.actions
            if action.type == "build"
            and action.payload.get("block_id") == block_id
            and action.payload.get("entity") not in rolling_stock
        ]
        train_ids = {action.id for action in train_actions}
        static_ids = {action.id for action in static_actions}
        static_upstream = {
            dependency
            for action in static_actions
            for dependency in action.depends_on
            if dependency in static_ids
        }
        static_terminals = static_ids - static_upstream
        assert static_terminals
        assert all(
            static_terminals.issubset(action.depends_on)
            for action in train_actions
        )
        assert all(
            not (set(action.depends_on) & train_ids)
            for action in static_actions
        )
    drill_action_ids = {
        action.id
        for action in left.actions
        if action.payload.get("entity") == "electric-mining-drill"
    }
    mine_belts = [
        action
        for action in left.actions
        if action.payload.get("entity")
        in {"transport-belt", "underground-belt"}
        and "mine-to-loader" in action.description
    ]
    assert all(
        not (set(action.depends_on) & drill_action_ids)
        for action in mine_belts
    )
    assert any(
        any(
            action_by_id[dependency].payload.get("entity")
            in {"transport-belt", "underground-belt"}
            for dependency in action.depends_on
        )
        for action in left.actions
        if action.id in drill_action_ids
    )
    action_types = {action.type for action in left.actions}
    assert {
        "set_station_name",
        "fuel_train",
        "configure_train",
        "register_input",
    }.issubset(action_types)
    configure_actions = [
        action for action in left.actions if action.type == "configure_train"
    ]
    assert len(configure_actions) == 2
    assert {action.payload["item"] for action in configure_actions} == {
        "iron-ore",
        "copper-ore",
    }
    assert all(
        action.payload["expected_cargo_wagons"] == 4 for action in configure_actions
    )
    assert all(
        action.payload["loading_wait_condition"] == "item_count"
        and action.payload["loading_item_count"] == 1800
        and action.payload["unloading_wait_condition"] == "empty"
        and "inactivity_ticks" not in action.payload
        for action in configure_actions
    )
    assert all(
        service["loading_wait_condition"] == "item_count"
        and service["loading_item_count"] == 1800
        and service["unloading_wait_condition"] == "empty"
        for service in services
    )
    managed_outputs = [
        action for action in left.actions if action.type == "register_input"
    ]
    assert len(managed_outputs) == 64
    assert len(
        {action.payload["endpoint_id"] for action in managed_outputs}
    ) == len(managed_outputs)
    assert all(
        action.payload["rate_per_minute"] == 28.125 for action in managed_outputs
    )
    for configuration in configure_actions:
        block_id = configuration.payload["block_id"]
        cargo_positions = sorted(
            (
                Position.from_dict(action.payload["position"])
                for action in left.actions
                if action.type == "build"
                and action.payload.get("block_id") == block_id
                and action.payload.get("entity") == "cargo-wagon"
            ),
            key=lambda position: position.y,
        )
        loading_inserters = [
            action
            for action in left.actions
            if action.payload.get("block_id") == block_id
            and "loading-buffer-to-wagon" in action.description
        ]
        assert len(cargo_positions) == 4
        assert len(loading_inserters) == 40
        for cargo_position in cargo_positions:
            matches = [
                Position.from_dict(action.payload["position"])
                for action in loading_inserters
                if abs(float(action.payload["position"]["y"]) - cargo_position.y) <= 2.5
            ]
            assert len(matches) == 10
            assert {position.x for position in matches} == {
                cargo_position.x - 1.5,
                cargo_position.x + 1.5,
            }
            assert all(
                sum(position.x == side_x for position in matches) == 5
                for side_x in (
                    cargo_position.x - 1.5,
                    cargo_position.x + 1.5,
                )
            )
        approach_positions = [
            Position.from_dict(action.payload["position"])
            for action in left.actions
            if action.payload.get("block_id") == block_id
            and "loading-approach" in action.description
        ]
        approach_rows = sorted({position.y for position in approach_positions})
        assert approach_rows == sorted(
            row
            for cargo_position in cargo_positions
            for row in (
                cargo_position.y - 2.5,
                cargo_position.y + 3.5,
            )
        )
        source_is_west = all(
            position.x < cargo_positions[0].x
            for position in approach_positions
        )
        assert source_is_west or all(
            position.x > cargo_positions[0].x
            for position in approach_positions
        )
        outer_targets = tuple(
            (
                min(
                    (
                        candidate
                        for candidate in approach_positions
                        if candidate.y == row
                    ),
                    key=lambda candidate: candidate.x,
                )
                if source_is_west
                else max(
                    (
                        candidate
                        for candidate in approach_positions
                        if candidate.y == row
                    ),
                    key=lambda candidate: candidate.x,
                )
            )
            for row in approach_rows
        )
        expected_targets = (
            *sorted(
                (
                    target
                    for target in outer_targets
                    if target.x < cargo_positions[0].x
                ),
                key=lambda target: (-target.y, target.x),
            ),
            *sorted(
                (
                    target
                    for target in outer_targets
                    if target.x > cargo_positions[0].x
                ),
                key=lambda target: (target.y, target.x),
            ),
        )
        assert len(expected_targets) == 8
        direction_offsets = {
            0: (0, -1),
            4: (1, 0),
            8: (0, 1),
            12: (-1, 0),
        }
        service_id = configuration.payload["service_id"]
        route_actions_by_flow = {
            flow_id: [
                action
                for action in left.actions
                if action.payload.get("flow_id") == flow_id
            ]
            for flow_id in sorted(
                {
                    str(action.payload.get("flow_id"))
                    for action in left.actions
                    if str(action.payload.get("flow_id", "")).startswith(
                        f"{service_id}-feeder-"
                    )
                }
            )
        }
        assert len(route_actions_by_flow) == 8
        for target in expected_targets:
            route_actions = next(
                (
                    actions
                    for actions in route_actions_by_flow.values()
                    if any(
                        (
                            float(action.payload["position"]["x"])
                            + direction_offsets[action.payload["direction"]][0]
                            == target.x
                            and float(action.payload["position"]["y"])
                            + direction_offsets[action.payload["direction"]][1]
                            == target.y
                        )
                        for action in actions
                    )
                ),
                [],
            )
            assert route_actions
    for configuration in configure_actions:
        block_id = configuration.payload["block_id"]
        block_actions = [
            action
            for action in left.actions
            if action.id != configuration.id
            and action.payload.get("block_id") == block_id
        ]
        block_ids = {action.id for action in block_actions}
        upstream_ids = {
            dependency
            for action in block_actions
            for dependency in action.depends_on
            if dependency in block_ids
        }
        terminal_ids = {
            action.id for action in block_actions if action.id not in upstream_ids
        }
        assert terminal_ids.issubset(configuration.depends_on)
        assert any(
            action.type == "register_input" and action.id in configuration.depends_on
            for action in block_actions
        )
        assert any(
            action.type == "build"
            and action.payload.get("entity") == "medium-electric-pole"
            and action.id in configuration.depends_on
            for action in block_actions
        )
    stop_actions = [
        action
        for action in left.actions
        if action.type == "build" and action.payload.get("entity") == "train-stop"
    ]
    assert {action.payload["direction"] for action in stop_actions} == {0, 8}
    for action in stop_actions:
        line_x = float(
            next(
                candidate.payload["position"]["x"]
                for candidate in left.actions
                if candidate.type == "build"
                and candidate.payload.get("entity") == "straight-rail"
                and candidate.payload.get("block_id") == action.payload["block_id"]
            )
        )
        offset = float(action.payload["position"]["x"]) - line_x
        assert offset == (2 if action.payload["direction"] == 0 else -2)


def test_rail_outpost_uses_live_mining_productivity_for_drill_count():
    catalog = _catalog()
    mission, stage = _mission()
    base = _capabilities(catalog)
    productive = CapabilitySnapshot.create(
        base.force,
        base.tick,
        entities=base.entities,
        surfaces=base.surfaces,
        technologies=base.technologies,
        modifiers={"mining_drill_productivity_bonus": 0.5},
    )
    plan = RailOutpostCapabilityPlanner(
        mission,
        stage,
        _snapshot(),
        catalog,
    ).compile(_sketch(mission, stage, productive), productive)

    assert plan.required_items["electric-mining-drill"] == 44


def test_rail_outpost_selects_a_sufficient_remote_patch():
    catalog = _catalog()
    mission, stage = _mission()
    source = _snapshot()

    def bank(center_x: float, center_y: float) -> list[dict]:
        return [
            {
                "amount": 1_000_000,
                "position": {
                    "x": center_x - 14 + column * 4,
                    "y": center_y - 8 + row * 4,
                },
            }
            for row in range(5)
            for column in range(8)
        ]

    clusters = []
    samples_by_name = {}
    for item, center_x in (
        ("iron-ore", -42.0),
        ("copper-ore", 42.0),
    ):
        local = bank(center_x, -125)
        remote = bank(center_x, -425)
        samples_by_name[item] = [*local, *remote]
        for label, center_y in (("local", -125), ("remote", -425)):
            clusters.append(
                {
                    "id": f"{item}-{label}",
                    "name": item,
                    "center": {"x": center_x, "y": center_y},
                    "minimum_x": center_x - 14,
                    "maximum_x": center_x + 14,
                    "minimum_y": center_y - 8,
                    "maximum_y": center_y + 8,
                    "entity_count": 40,
                }
            )
    planner = RailOutpostCapabilityPlanner(
        mission,
        stage,
        replace(
            source,
            site_context={
                **source.site_context,
                "resource_patch_clusters": clusters,
                "resource_samples_by_name": samples_by_name,
            },
        ),
        catalog,
    )
    selected = planner.resources.select_patches(
        {"copper-ore": 900.0, "iron-ore": 900.0},
        Position(0, 0),
    )
    assert {item: patch["id"] for item, patch in selected.items()} == {
        "copper-ore": "copper-ore-remote",
        "iron-ore": "iron-ore-remote",
    }
    # The remote patches run to the edge of the surveyed zone: part of each is
    # unknown and a mine there would leave the zone, so the local ones win.
    zone = {
        "left_top_x": -256,
        "left_top_y": -430,
        "right_bottom_x": 256,
        "right_bottom_y": 256,
    }
    selected = planner.resources.select_patches(
        {"copper-ore": 900.0, "iron-ore": 900.0},
        Position(0, 0),
        zone,
    )
    assert {item: patch["id"] for item, patch in selected.items()} == {
        "copper-ore": "copper-ore-local",
        "iron-ore": "iron-ore-local",
    }


def test_rail_corridor_search_expands_beyond_preferred_offsets():
    catalog = _catalog()
    mission, stage = _mission()
    planner = RailOutpostCapabilityPlanner(
        mission,
        stage,
        _snapshot(),
        catalog,
    )
    patches = {
        str(value["name"]): value
        for value in _snapshot().site_context["resource_patches"]
    }
    copper_x = float(patches["copper-ore"]["center"]["x"])
    preferred = {
        _odd
        for offset in (
            0,
            -4,
            4,
            -8,
            8,
            -12,
            12,
            -16,
            16,
            -24,
            24,
            -32,
            32,
        )
        for _odd in [int(round(copper_x + offset)) | 1]
    }
    blocked = {(value, -80) for value in preferred}

    services = planner.geometry.service_geometries(
        {"copper-ore": 900.0, "iron-ore": 900.0},
        patches,
        Position(0, 0),
        mission.envelope.expansion_zones[0],
        blocked,
    )

    copper = next(value for value in services if value.item == "copper-ore")
    assert copper.line_x not in preferred


def test_rail_corridor_prefers_source_side_before_earlier_station_row():
    catalog = _catalog()
    mission, stage = _mission()
    planner = RailOutpostCapabilityPlanner(
        mission,
        stage,
        _snapshot(),
        catalog,
    )
    patches = {
        str(value["name"]): value
        for value in _snapshot().site_context["resource_patches"]
    }
    copper_patch = patches["copper-ore"]
    preferred_x = float(copper_patch["maximum_x"]) + 26
    preferred_line = planner.geometry.line_candidates(
        float(copper_patch["center"]["x"]),
        mission.envelope.expansion_zones[0],
        preferred_x=preferred_x,
        secondary_x=float(copper_patch["minimum_x"]) - 26,
    )[0]
    first_loading_row = math.ceil(
        float(copper_patch["maximum_y"]) + 15
    )
    if first_loading_row % 2 == 0:
        first_loading_row += 1

    services = planner.geometry.service_geometries(
        {"copper-ore": 900.0, "iron-ore": 900.0},
        patches,
        Position(0, 0),
        mission.envelope.expansion_zones[0],
        {(preferred_line + 10, first_loading_row + 10)},
    )

    copper = next(value for value in services if value.item == "copper-ore")
    assert copper.line_x == preferred_line
    assert copper.loading_stop_y != first_loading_row


def test_rail_rates_above_one_unload_bank_compile_parallel_services():
    catalog = _catalog()
    mission, stage = _mission()
    planner = RailOutpostCapabilityPlanner(
        mission,
        stage,
        _snapshot(),
        catalog,
    )
    patches = {
        str(value["name"]): value
        for value in _snapshot().site_context["resource_patches"]
    }

    services = planner.geometry.service_geometries(
        {"copper-ore": 900.0, "iron-ore": 5000.0},
        patches,
        Position(0, 0),
        mission.envelope.expansion_zones[0],
        set(),
    )

    iron = [service for service in services if service.item == "iron-ore"]
    copper = [service for service in services if service.item == "copper-ore"]
    assert len(iron) == 2
    assert len(copper) == 1
    assert sum(service.target_rate for service in iron) == 5000
    assert all(service.target_rate == 2500 for service in iron)
    assert len({service.line_x for service in services}) == 3
    assert all(
        abs(left.line_x - right.line_x)
        >= planner.minimum_parallel_line_spacing
        for index, left in enumerate(services)
        for right in services[index + 1 :]
    )
    assert all(
        service.target_rate / planner.output_endpoints_per_service
        <= planner.maximum_endpoint_rate
        for service in services
    )
    routed = planner.geometry.services_for_routing(services, patches)
    routed_iron = [
        service for service in routed if service.item == "iron-ore"
    ]
    iron_center = Position.from_dict(patches["iron-ore"]["center"]).x
    assert [abs(service.line_x - iron_center) for service in routed_iron] == sorted(
        (abs(service.line_x - iron_center) for service in routed_iron),
        reverse=True,
    )
    assert [service.item for service in routed] == [
        "copper-ore",
        "iron-ore",
        "iron-ore",
    ]


def test_sparse_resource_bank_routes_without_power_pole_collisions():
    catalog = _catalog()
    mission, stage = _mission()
    capabilities = _capabilities(catalog)
    source = _snapshot()
    context = {
        **source.site_context,
        "resource_samples_by_name": {
            item: [
                {
                    "amount": 1_000_000,
                    "position": {
                        "x": minimum_x + column * 4,
                        "y": -146.5 + row * 4,
                    },
                }
                for row in range(8)
                for column in range(16)
            ]
            for item, minimum_x in (
                ("iron-ore", -74.5),
                ("copper-ore", 14.5),
            )
        },
        "resource_patches": [
            {
                "name": item,
                "center": {"x": center_x, "y": -132.5},
                "minimum_x": minimum_x,
                "maximum_x": minimum_x + 60,
                "minimum_y": -146.5,
                "maximum_y": -118.5,
            }
            for item, minimum_x, center_x in (
                ("iron-ore", -74.5, -44.5),
                ("copper-ore", 14.5, 44.5),
            )
        ],
    }
    plan = RailOutpostCapabilityPlanner(
        mission,
        stage,
        replace(source, site_context=context),
        catalog,
    ).compile(_sketch(mission, stage, capabilities), capabilities)

    def action_tile(action) -> tuple[int, int]:
        position = action.payload["position"]
        return (
            math.floor(float(position["x"])),
            math.floor(float(position["y"])),
        )

    belt_tiles = {
        action_tile(action)
        for action in plan.actions
        if action.type == "build" and action.payload.get("entity") == "transport-belt"
    }
    pole_tiles = {
        action_tile(action)
        for action in plan.actions
        if action.type == "build"
        and action.payload.get("entity") == "medium-electric-pole"
    }
    assert belt_tiles.isdisjoint(pole_tiles)
    pole_positions = [
        Position.from_dict(action.payload["position"])
        for action in plan.actions
        if action.type == "build"
        and action.payload.get("entity") == "medium-electric-pole"
    ]
    pole_tiles = {
        (
            math.floor(position.x),
            math.floor(position.y),
        )
        for position in pole_positions
    }
    for action in plan.actions:
        if (
            action.type != "build"
            or action.payload.get("entity") != "electric-mining-drill"
        ):
            continue
        position = Position.from_dict(action.payload["position"])
        direction = int(action.payload["direction"])
        offset = {
            Direction.NORTH: (0, -2),
            Direction.EAST: (2, 0),
            Direction.SOUTH: (0, 2),
            Direction.WEST: (-2, 0),
        }[direction]
        assert (
            math.floor(position.x + offset[0]),
            math.floor(position.y + offset[1]),
        ) not in pole_tiles
    for action in plan.actions:
        if action.type != "build" or action.payload.get("entity") != "fast-inserter":
            continue
        position = Position.from_dict(action.payload["position"])
        assert any(
            abs(position.x - pole.x) <= 3.5 and abs(position.y - pole.y) <= 3.5
            for pole in pole_positions
        ), f"{action.id} is outside live electric-pole supply coverage"


def test_foreign_belt_outputs_and_underground_pair_ranges_are_reserved():
    context = {
        "blockers": [
            {
                "type": "transport-belt",
                "position": {"x": 3.5, "y": 4.5},
                "direction": Direction.SOUTH,
            },
            {
                "type": "underground-belt",
                "position": {"x": 10.5, "y": 20.5},
                "direction": Direction.EAST,
                "belt_to_ground_type": "input",
            },
        ]
    }

    assert (3, 5) in foreign_belt_egress_tiles(context)
    interference = existing_underground_interference(
        context,
        max_span=5,
    )
    assert {(x, 20, 0) for x in range(5, 16)}.issubset(interference)
    assert (10, 15, 1) not in interference


def test_planned_underground_endpoints_reserve_auto_pair_clearance():
    first = (
        BeltRouteStep(
            Position(0.5, 0.5),
            "underground-belt",
            "input",
            Direction.EAST,
        ),
        BeltRouteStep(
            Position(5.5, 0.5),
            "underground-belt",
            "output",
            Direction.EAST,
        ),
    )
    second = (
        BeltRouteStep(
            Position(7.5, 0.5),
            "underground-belt",
            "input",
            Direction.EAST,
        ),
        BeltRouteStep(
            Position(12.5, 0.5),
            "underground-belt",
            "output",
            Direction.EAST,
        ),
    )

    assert rail_underground_occupancy(first) & rail_underground_occupancy(
        second
    )


def test_rail_outpost_quotes_a_small_patch_at_what_it_can_hold():
    catalog = _catalog()
    mission, stage = _mission()
    capabilities = _capabilities(catalog)
    source = _snapshot()
    # Only the northern edge of the copper patch can take a drill, as on a
    # generated map where trees and ponds cover the rest.
    copper = [
        {
            **sample,
            "placeable_entities": {
                "electric-mining-drill": sample["position"]["y"] <= -146
            },
        }
        for sample in _samples(42)
    ]
    context = {
        **source.site_context,
        "resource_samples_by_name": {
            **source.site_context["resource_samples_by_name"],
            "copper-ore": copper,
        },
    }
    snapshot = WorldSnapshot(
        source.tick,
        source.players,
        surfaces=source.surfaces,
        site_context=context,
    )
    planner = RailOutpostCapabilityPlanner(mission, stage, snapshot, catalog)
    plan = planner.compile(_sketch(mission, stage, capabilities), capabilities)

    copper_rate = plan.expected_metrics["copper-ore-delivery-per-minute"]
    assert 120 <= copper_rate < 900
    assert plan.expected_metrics["iron-ore-delivery-per-minute"] == 900
    assert "copper-ore patch only has room" in plan.summary


def test_rail_outpost_on_a_narrow_patch_never_side_loads_a_tunnel():
    catalog = _catalog()
    mission, stage = _mission()
    capabilities = _capabilities(catalog)
    source = _snapshot()
    # Only a strip along one edge takes drills. The lane out of the collection
    # then wants to start with a tunnel across the trunk, and a tunnel
    # entrance only takes a belt from straight behind.
    for usable in (lambda x: x >= 62, lambda x: x <= 22):
        copper = [
            {
                **sample,
                "placeable_entities": {
                    "electric-mining-drill": usable(sample["position"]["x"])
                },
            }
            for sample in _samples(42)
        ]
        context = {
            **source.site_context,
            "resource_samples_by_name": {
                **source.site_context["resource_samples_by_name"],
                "copper-ore": copper,
            },
        }
        snapshot = WorldSnapshot(
            source.tick,
            source.players,
            surfaces=source.surfaces,
            site_context=context,
        )
        planner = RailOutpostCapabilityPlanner(mission, stage, snapshot, catalog)
        plan = planner.compile(_sketch(mission, stage, capabilities), capabilities)

        assert plan.expected_metrics["copper-ore-delivery-per-minute"] == 660


def load_tests(_loader, _tests, _pattern):
    return unittest.TestSuite(
        unittest.FunctionTestCase(test)
        for test in (
            test_rail_outpost_compiles_two_dedicated_services_deterministically,
            test_rail_outpost_uses_live_mining_productivity_for_drill_count,
            test_rail_outpost_quotes_a_small_patch_at_what_it_can_hold,
            test_rail_outpost_on_a_narrow_patch_never_side_loads_a_tunnel,
            test_rail_corridor_prefers_source_side_before_earlier_station_row,
            test_rail_rates_above_one_unload_bank_compile_parallel_services,
            test_sparse_resource_bank_routes_without_power_pole_collisions,
            test_foreign_belt_outputs_and_underground_pair_ranges_are_reserved,
            test_planned_underground_endpoints_reserve_auto_pair_clearance,
        )
    )
