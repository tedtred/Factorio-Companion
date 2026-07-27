from __future__ import annotations

import math
import unittest
from dataclasses import replace

from factorio_companion.copilot_models import (
    CapabilitySnapshot,
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
    PlanSketch,
)
from factorio_companion.models import PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.procedural_planner import PrototypeCatalog
from factorio_companion.rail_planner import RailOutpostCapabilityPlanner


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
        {"name": "fast-inserter", "type": "inserter"},
        {"name": "steel-chest", "type": "container"},
        {
            "name": "medium-electric-pole",
            "type": "electric-pole",
            "supply_area_distance": 3.5,
            "max_wire_distance": 9,
        },
    ]
    items = {
        row.get("item", row["name"]) for row in entity_rows
    } | {"coal"}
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
            "cargo-wagon": 4,
            "electric-mining-drill": 160,
            "transport-belt": 5000,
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
    assert left.required_items["cargo-wagon"] == 4
    assert left.required_items["coal"] == 200
    assert left.required_items["electric-mining-drill"] == 64
    assert left.required_items["fast-inserter"] == 128
    assert left.required_items["steel-chest"] == 80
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
    assert {
        action.payload["item"] for action in configure_actions
    } == {"iron-ore", "copper-ore"}
    assert all(
        action.payload["expected_cargo_wagons"] == 2
        for action in configure_actions
    )
    assert all(
        action.payload["inactivity_ticks"] == 60
        for action in configure_actions
    )
    managed_outputs = [
        action
        for action in left.actions
        if action.type == "register_input"
    ]
    assert len(managed_outputs) == 32
    assert all(
        action.payload["rate_per_minute"] == 56.25
        for action in managed_outputs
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
        assert len(cargo_positions) == 2
        assert len(loading_inserters) == 24
        for cargo_position in cargo_positions:
            matches = [
                Position.from_dict(action.payload["position"])
                for action in loading_inserters
                if abs(
                    float(action.payload["position"]["y"])
                    - cargo_position.y
                )
                <= 2.5
            ]
            assert len(matches) == 12
            assert {position.x for position in matches} == {
                cargo_position.x - 1.5,
                cargo_position.x + 1.5,
            }
            assert all(
                sum(position.x == side_x for position in matches) == 6
                for side_x in (
                    cargo_position.x - 1.5,
                    cargo_position.x + 1.5,
                )
            )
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
            action.id
            for action in block_actions
            if action.id not in upstream_ids
        }
        assert terminal_ids.issubset(configuration.depends_on)
        assert any(
            action.type == "register_input"
            and action.id in configuration.depends_on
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
        if action.type == "build"
        and action.payload.get("entity") == "train-stop"
    ]
    assert {
        action.payload["direction"] for action in stop_actions
    } == {0, 8}
    for action in stop_actions:
        line_x = float(
            next(
                candidate.payload["position"]["x"]
                for candidate in left.actions
                if candidate.type == "build"
                and candidate.payload.get("entity") == "straight-rail"
                and candidate.payload.get("block_id")
                == action.payload["block_id"]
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
        if action.type == "build"
        and action.payload.get("entity") == "transport-belt"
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
    for action in plan.actions:
        if (
            action.type != "build"
            or action.payload.get("entity") != "fast-inserter"
        ):
            continue
        position = Position.from_dict(action.payload["position"])
        assert any(
            abs(position.x - pole.x) <= 3.5
            and abs(position.y - pole.y) <= 3.5
            for pole in pole_positions
        ), f"{action.id} is outside live electric-pole supply coverage"


def load_tests(_loader, _tests, _pattern):
    return unittest.TestSuite(
        unittest.FunctionTestCase(test)
        for test in (
            test_rail_outpost_compiles_two_dedicated_services_deterministically,
            test_rail_outpost_uses_live_mining_productivity_for_drill_count,
            test_sparse_resource_bank_routes_without_power_pole_collisions,
        )
    )
