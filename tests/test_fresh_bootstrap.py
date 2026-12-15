from __future__ import annotations

import unittest
from types import SimpleNamespace

from factorio_companion.blueprint_ir import BlueprintEntity, BlueprintIR
from factorio_companion.bootstrap.blueprints import trim_route_endpoint_overlaps
from factorio_companion.bootstrap.environment import (
    guaranteed_natural_output,
    hard_blocked_tiles,
    natural_obstacles_for_plan,
)
from factorio_companion.bootstrap.geometry import entity_intersects_tiles
from factorio_companion.bootstrap.inventory import (
    resource_patch_contract,
    temporary_smelting_fuel,
)
from factorio_companion.bootstrap.power import (
    compile_power_layout,
    fuel_buffer_geometry,
)
from factorio_companion.bootstrap.power_geometry import (
    starter_power_fluid_guard_tiles,
    validate_starter_power_fluid_networks,
)
from factorio_companion.copilot_models import (
    GoalSpec,
    InputEndpoint,
    PlanAction,
    PlanRevision,
)
from factorio_companion.fresh_bootstrap import (
    BOOTSTRAP_RADIUS,
    FRESH_BOOTSTRAP_PLANNER_VERSION,
    STEAM_FUEL_RESERVE,
    BootstrapSite,
    bootstrap_mission,
    bootstrap_worker_supply_targets,
    compile_power_direction_repair,
    compile_power_fuel_delivery,
    inventory_preparation_plan,
    project_hand_crafting,
    select_bootstrap_site,
    site_reaches_water,
    survey_plan,
    survey_requirements_met,
    survey_sector_centers,
)
from factorio_companion.fresh_foreman import (
    FOREMAN_MINING_RATES,
    FOREMAN_PLATE_RATES,
    automation_science_foreman_mission,
)
from factorio_companion.models import Position
from factorio_companion.procedural_planner import PrototypeCatalog
from factorio_companion.world_state import ResourcePatch, SurveySector


def craft_catalog() -> PrototypeCatalog:
    return PrototypeCatalog.from_dict(
        {
            "items": [
                {"name": name, "stack_size": 100}
                for name in (
                    "iron-plate",
                    "iron-gear-wheel",
                    "iron-ore",
                    "transport-belt",
                    "copper-ore",
                    "copper-plate",
                    "automation-science-pack",
                )
            ],
            "recipes": [
                {
                    "name": "iron-gear-wheel",
                    "category": "crafting",
                    "enabled": True,
                    "ingredients": [
                        {"name": "iron-plate", "amount": 2}
                    ],
                    "products": [
                        {"name": "iron-gear-wheel", "amount": 1}
                    ],
                },
                {
                    "name": "transport-belt",
                    "category": "crafting",
                    "enabled": True,
                    "ingredients": [
                        {"name": "iron-plate", "amount": 1},
                        {"name": "iron-gear-wheel", "amount": 1},
                    ],
                    "products": [
                        {"name": "transport-belt", "amount": 2}
                    ],
                },
                {
                    "name": "automation-science-pack",
                    "category": "crafting",
                    "enabled": True,
                    "ingredients": [
                        {"name": "copper-plate", "amount": 1},
                        {"name": "iron-gear-wheel", "amount": 1},
                    ],
                    "products": [
                        {
                            "name": "automation-science-pack",
                            "amount": 1,
                        }
                    ],
                },
            ],
        }
    )


def power_catalog() -> PrototypeCatalog:
    entity_types = {
        "boiler": "boiler",
        "burner-inserter": "inserter",
        "lab": "lab",
        "pipe": "pipe",
        "small-electric-pole": "electric-pole",
        "steam-engine": "generator",
        "transport-belt": "transport-belt",
        "wooden-chest": "container",
    }
    entities = [
        {
            "name": name,
            "item": name,
            "type": entity_type,
            "available": True,
        }
        for name, entity_type in entity_types.items()
    ]
    entities.append(
        {
            "name": "offshore-pump",
            "item": "offshore-pump",
            "type": "offshore-pump",
            "available": True,
            "fluidboxes": [
                {
                    "index": 1,
                    "production_type": "output",
                    "pipe_connections": [
                        {
                            "direction": 8,
                            "flow_direction": "output",
                            "positions": [
                                {"x": 0, "y": 0},
                                {"x": 0, "y": 0},
                                {"x": 0, "y": 0},
                                {"x": 0, "y": 0},
                            ],
                        }
                    ],
                }
            ],
        }
    )
    names = (*entity_types, "offshore-pump")
    return PrototypeCatalog.from_dict(
        {
            "items": [
                {"name": name, "stack_size": 100, "available": True}
                for name in names
            ],
            "entities": entities,
        }
    )


def patches() -> tuple[ResourcePatch, ...]:
    return tuple(
        ResourcePatch(
            f"patch-{name}",
            name,
            "nauvis",
            "player",
            position,
            {
                "left_top_x": position.x - 8,
                "left_top_y": position.y - 8,
                "right_bottom_x": position.x + 8,
                "right_bottom_y": position.y + 8,
            },
            100000,
            100,
            1,
            1,
        )
        for name, position in (
            ("coal", Position(-120, 0)),
            ("copper-ore", Position(120, 0)),
            ("iron-ore", Position(0, -120)),
            ("stone", Position(0, 120)),
        )
    )


class FreshBootstrapTests(unittest.TestCase):
    def test_foreman_followup_binds_sources_labs_and_research(self):
        mission = automation_science_foreman_mission(
            "unit",
            "capability-hash",
            (
                {
                    "id": "fresh-zone",
                    "surface": "nauvis",
                    "left_top_x": -384,
                    "left_top_y": -384,
                    "right_bottom_x": 384,
                    "right_bottom_y": 384,
                },
            ),
            planning_center=Position(16, -32),
        )

        self.assertEqual(
            mission.spec.constraints["source_contracts"],
            FOREMAN_PLATE_RATES,
        )
        self.assertEqual(
            FOREMAN_MINING_RATES["iron-ore"],
            FOREMAN_PLATE_RATES["iron-plate"],
        )
        self.assertEqual(
            [stage.verification["domain"] for stage in mission.stages],
            [
                "physical-research-batch",
                "research",
                "solid-assembly",
            ],
        )
        self.assertEqual(
            mission.stages[0].verification["target_count"],
            20,
        )
        self.assertEqual(
            mission.stages[1].required_capabilities,
            ("logistics",),
        )
        self.assertEqual(
            mission.stages[2].dependencies,
            ("stage-020-logistics-research",),
        )
        self.assertEqual(
            mission.stages[2].id,
            "stage-030-red-science-production",
        )
        self.assertEqual(
            mission.stages[2].verification["production_strategy"],
            "single-compact-60-spm",
        )
        self.assertEqual(
            sum(
                stage.verification.get("target_rate_per_minute", 0)
                for stage in mission.stages
            ),
            60,
        )
        self.assertIn(
            "hand-crafting",
            mission.envelope.allowed_actions,
        )
        self.assertIn(
            "gathering",
            mission.envelope.allowed_actions,
        )
        self.assertEqual(
            mission.spec.constraints["planning_center"],
            {"x": 16, "y": -32},
        )

        post_research = automation_science_foreman_mission(
            "fresh-run",
            "capability-hash",
            mission.envelope.expansion_zones,
            research_complete=True,
        )
        self.assertEqual(
            [stage.id for stage in post_research.stages],
            ["stage-030-red-science-production"],
        )
        self.assertEqual(post_research.stages[0].dependencies, ())
        self.assertTrue(
            post_research.spec.constraints[
                "research_complete_at_creation"
            ]
        )

    def test_extended_bootstrap_quotes_four_engine_power(self):
        mission = bootstrap_mission(
            "extended",
            "capability-hash",
            steam_blocks=2,
        )

        self.assertEqual(mission.spec.constraints["steam_blocks"], 2)
        self.assertEqual(mission.envelope.power_budget_kw, 3600)
        self.assertEqual(
            mission.envelope.material_budget["steam-engine"],
            4,
        )
        self.assertEqual(
            mission.envelope.material_budget["boiler"],
            2,
        )
        self.assertEqual(
            mission.envelope.material_budget["transport-belt"],
            800,
        )

    def test_compact_power_layout_compiles_deterministically(self):
        mission = bootstrap_mission(
            "power-benchmark",
            "capability-hash",
            steam_blocks=2,
        )
        site = BootstrapSite(
            Position(-16, 48),
            {"left": -64, "top": 0, "right": 32, "bottom": 96},
            {
                "name": "offshore-pump",
                "position": {"x": -47.5, "y": -15.5},
                "direction": 0,
                "water_tile": "water",
            },
            (),
            (0.0, 0, 0.0, 0.0, 0.0),
        )
        plans = tuple(
            compile_power_layout(
                mission,
                "bootstrap-benchmark",
                site,
                {},
                power_catalog(),
                world_profile_fingerprint="world-profile",
                seed=424242,
                depot_stock={},
                include_lab=True,
                clear_wrecks=True,
                steam_blocks=2,
            )
            for _ in range(2)
        )

        self.assertEqual(plans[0].revision_hash, plans[1].revision_hash)
        self.assertEqual(
            plans[0].revision_hash,
            "e6ac4d01c73f930471199bbdb75ab9fb75b278a4698a3a2439e2b1e3b6c8648e",
        )
        self.assertEqual(len(plans[0].actions), 106)
        self.assertEqual(
            plans[0].layout_contract.bounds,
            {"left": -61.0, "top": -16.0, "right": -47.0, "bottom": 17.0},
        )

    def test_hard_blocked_tiles_use_nested_factorio_collision_box(self):
        context = {
            "blockers": [
                {
                    "name": "crash-site-spaceship-wreck-small-6",
                    "type": "simple-entity-with-owner",
                    "position": {"x": -47.50390625, "y": 11.32421875},
                    "bounding_box": {
                        "left_top": {
                            "x": -47.90234375,
                            "y": 11.125,
                        },
                        "right_bottom": {
                            "x": -46.00390625,
                            "y": 12.12109375,
                        },
                    },
                }
            ]
        }

        self.assertEqual(
            hard_blocked_tiles(context),
            {
                (-48, 11),
                (-47, 11),
                (-48, 12),
                (-47, 12),
            },
        )

    def test_entity_footprint_detects_blocker_beyond_center_tile(self):
        engine = BlueprintEntity(
            "steam-engine",
            "steam-engine",
            Position(-46.5, 13.5),
            entity_type="generator",
            width=3,
            height=5,
        )
        wreck_tiles = {
            (-48, 11),
            (-47, 11),
            (-48, 12),
            (-47, 12),
        }

        self.assertNotIn((-47, 13), wreck_tiles)
        self.assertTrue(entity_intersects_tiles(engine, wreck_tiles))

    def test_wrecks_are_optional_hard_blockers(self):
        context = {
            "blockers": [
                {
                    "name": "crash-site-spaceship-wreck-small-6",
                    "type": "simple-entity-with-owner",
                    "force": "neutral",
                    "position": {"x": -47.50390625, "y": 11.32421875},
                    "bounding_box": {
                        "left_top": {
                            "x": -47.90234375,
                            "y": 11.125,
                        },
                        "right_bottom": {
                            "x": -46.00390625,
                            "y": 12.12109375,
                        },
                    },
                }
            ]
        }

        self.assertTrue(hard_blocked_tiles(context))
        self.assertEqual(
            hard_blocked_tiles(
                context,
                allow_neutral_wrecks=True,
            ),
            set(),
        )

    def test_natural_output_uses_guaranteed_mineable_products(self):
        dead_tree = {
            "mineable_products": [
                {
                    "type": "item",
                    "name": "wood",
                    "amount": 2,
                    "probability": 1,
                }
            ]
        }
        uncertain_tree = {
            "mineable_products": [
                {
                    "type": "item",
                    "name": "wood",
                    "amount": 4,
                    "probability": 0.5,
                }
            ]
        }

        self.assertEqual(
            guaranteed_natural_output(dead_tree, "wood"),
            2,
        )
        self.assertEqual(
            guaranteed_natural_output(uncertain_tree, "wood"),
            0,
        )
        self.assertEqual(
            guaranteed_natural_output({}, "wood"),
            1,
        )

    def test_replenishment_sums_actual_dead_tree_wood_yields(self):
        mission = bootstrap_mission("dead-tree-yields", "capability-hash")
        site = BootstrapSite(
            Position(0, 0),
            {
                "left": -48,
                "top": -48,
                "right": 48,
                "bottom": 48,
            },
            {},
            (),
            (0.0, 0, 0.0, 0.0, 0.0),
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [
                    {"name": "wood", "stack_size": 100},
                    {"name": "wooden-chest", "stack_size": 50},
                ],
                "recipes": [
                    {
                        "name": "wooden-chest",
                        "category": "crafting",
                        "enabled": True,
                        "ingredients": [
                            {"name": "wood", "amount": 2}
                        ],
                        "products": [
                            {"name": "wooden-chest", "amount": 1}
                        ],
                    }
                ],
            }
        )
        blockers = [
            {
                "name": f"dead-tree-{index}",
                "type": "tree",
                "position": {"x": index, "y": index},
                "mineable_products": [
                    {
                        "type": "item",
                        "name": "wood",
                        "amount": 2,
                        "probability": 1,
                    }
                ],
            }
            for index in range(1, 6)
        ]

        plan, projection = inventory_preparation_plan(
            mission,
            "bootstrap-1",
            {"wood": 2},
            site,
            {"resource_samples_by_name": {}, "blockers": blockers},
            catalog,
            stage_suffix="plates",
            plan_suffix="dead-tree-replenishment",
            targets={"wooden-chest": 5},
            clear_plan=SimpleNamespace(entity_previews=()),
            world_profile_fingerprint="world",
            seed=424242,
        )

        self.assertEqual(len(plan.actions), 5)
        self.assertEqual(
            plan.revision_hash,
            "6cfc485a76ddbaaf6847654dabdf659fcb46a5b9011d5824dba152a5f34e8849",
        )
        clear_actions = [
            action
            for action in plan.actions
            if "clear-natural" in action.id
        ]
        self.assertEqual(projection.boundary_items["wood"], 8)
        self.assertEqual(len(clear_actions), 4)
        self.assertEqual(
            [action.payload["amount"] for action in clear_actions],
            [2, 2, 2, 2],
        )

    def test_natural_clearance_includes_registered_output_runways(self):
        register = PlanAction(
            "register-output",
            "register_input",
            "Register the managed output.",
            {
                "entity": "iron-chest",
                "item": "automation-science-pack",
                "position": {"x": 0.5, "y": 0.5},
                "egress_direction": 4,
                "egress_inserter_position": {"x": 1.5, "y": 0.5},
                "egress_belt_position": {"x": 2.5, "y": 0.5},
            },
        )
        plan = PlanRevision(
            "managed-output-plan",
            1,
            GoalSpec(
                "managed-output-goal",
                "Build science.",
                "Science",
                1,
                "player",
                "nauvis",
            ),
            "Managed output",
            "Register a composable science output.",
            (register,),
        )
        tree = {
            "name": "tree-01",
            "type": "tree",
            "force": "neutral",
            "position": {"x": 4.5, "y": 0.5},
            "bounding_box": {
                "left_top": {"x": 4.1, "y": 0.1},
                "right_bottom": {"x": 4.9, "y": 0.9},
            },
        }

        obstacles = natural_obstacles_for_plan(
            plan,
            {"blockers": [tree]},
            PrototypeCatalog(),
        )

        self.assertEqual(obstacles, (tree,))

    def test_mission_binds_physical_bootstrap_permissions_and_stages(self):
        mission = bootstrap_mission("unit", "capability-hash")

        self.assertEqual(
            mission.envelope.allowed_actions,
            (
                "construction",
                "configuration",
                "gathering",
                "hand-crafting",
                "research",
            ),
        )
        self.assertEqual(
            [stage.id for stage in mission.stages],
            [
                "stage-010-survey",
                "stage-020-starter",
                "stage-030-power",
                "stage-035-research",
                "stage-037-supply",
                "stage-040-plates",
            ],
        )
        self.assertEqual(
            mission.spec.constraints["allowed_technologies"],
            ("automation", "electric-mining-drill"),
        )
        self.assertEqual(mission.envelope.tolerance, 0.15)

    def test_survey_spiral_is_unique_bounded_and_deterministic(self):
        first = survey_sector_centers()
        second = survey_sector_centers()

        self.assertEqual(first, second)
        self.assertEqual(first[0], Position(0, 0))
        self.assertEqual(len(first), len(set(first)))
        self.assertTrue(
            all(
                max(abs(value.x), abs(value.y)) <= BOOTSTRAP_RADIUS
                for value in first
            )
        )

    def test_survey_completion_requires_all_resources_and_water(self):
        sectors = (
            SurveySector(
                "sector-1",
                "nauvis",
                "player",
                Position(0, 0),
                96,
                {},
                (),
                100,
                "worker-1",
                water_found=True,
            ),
        )

        self.assertTrue(survey_requirements_met(sectors, patches()))
        self.assertFalse(survey_requirements_met(sectors, patches()[:-1]))

    def test_site_selection_is_stable_and_avoids_resource_core(self):
        context = {
            "center": {"x": 0, "y": 0},
            "radius": 384,
            "offshore_pump_placements": [
                {
                    "name": "offshore-pump",
                    "position": {"x": -180.5, "y": -0.5},
                    "direction": 4,
                }
            ],
            "resource_samples_by_name": {
                value.resource: [
                    {"position": value.center.to_dict(), "amount": 1000}
                ]
                for value in patches()
            },
            "water_rows": [
                {"y": y, "start_x": -200, "end_x": -181}
                for y in range(-30, 31)
            ],
            "blockers": [],
        }

        first = select_bootstrap_site(context, patches())
        second = select_bootstrap_site(context, patches())

        self.assertEqual(first, second)
        self.assertEqual(first.resource_patch_ids, second.resource_patch_ids)
        self.assertLessEqual(
            first.bounds["right"] - first.bounds["left"],
            96,
        )

    def test_site_selection_prefers_a_district_the_pump_can_feed(self):
        # Water lies west of x=-181. A pump facing west (toward the water) has
        # its outlet on the east side, so the district must start just east of
        # it. The pump list also holds a nearer placement on a pond that faces
        # the wrong way for every district.
        context = {
            "center": {"x": 0, "y": 0},
            "radius": 384,
            "offshore_pump_placements": [
                {
                    "name": "offshore-pump",
                    "position": {"x": 0.5, "y": 200.5},
                    "direction": 8,
                },
                {
                    "name": "offshore-pump",
                    "position": {"x": -180.5, "y": -60.5},
                    "direction": 12,
                },
            ],
            "resource_samples_by_name": {
                value.resource: [
                    {"position": value.center.to_dict(), "amount": 1000}
                ]
                for value in patches()
            },
            "water_rows": [
                {"y": y, "start_x": -200, "end_x": -181}
                for y in range(-90, -29)
            ]
            + [{"y": y, "start_x": -4, "end_x": 4} for y in range(192, 200)],
            "blockers": [],
        }

        site = select_bootstrap_site(context, patches())

        self.assertTrue(site_reaches_water(site))
        self.assertEqual(site.offshore_pump["direction"], 12)
        self.assertLessEqual(site.bounds["left"] - -180.5, 10)

    def test_hand_craft_projection_aggregates_shared_intermediates(self):
        projection = project_hand_crafting(
            craft_catalog(),
            {"transport-belt": 5},
            initial_inventory={"iron-plate": 1},
        )

        self.assertEqual(projection.boundary_items, {"iron-plate": 8})
        self.assertEqual(
            [
                (step.item, step.craft_count, step.output_amount)
                for step in projection.steps
            ],
            [
                ("iron-gear-wheel", 3, 3),
                ("transport-belt", 3, 6),
            ],
        )
        self.assertEqual(
            projection.projected_inventory,
            {"transport-belt": 1},
        )

    def test_survey_plan_is_schema_six_and_bootstrap_supplied(self):
        mission = bootstrap_mission("plan", "capability-hash")
        plan = survey_plan(
            mission,
            "bootstrap-1",
            (Position(0, 0), Position(96, 0)),
            world_profile_fingerprint="world",
            seed=424242,
        )

        self.assertEqual(len(plan.actions), 2)
        self.assertEqual(
            plan.revision_hash,
            "69432d8d4e849b223ed634412d9a13004b5fc5247382dcfa7f518ccd2ee6e7eb",
        )
        self.assertEqual(plan.revision_schema, 6)
        self.assertEqual(
            plan.planner_version,
            FRESH_BOOTSTRAP_PLANNER_VERSION,
        )
        self.assertEqual(plan.work_packages[0].supply_mode, "bootstrap")
        self.assertEqual(plan.mission_envelope_hash, mission.envelope.envelope_hash)
        self.assertIsNotNone(plan.layout_contract)

    def test_route_trimming_keeps_adjacent_fluid_connection_tile(self):
        pump = BlueprintEntity(
            "pump",
            "offshore-pump",
            Position(0.5, 0.5),
            width=3,
            height=2,
        )
        duplicate = BlueprintEntity(
            "duplicate",
            "pipe",
            Position(0.5, 0.5),
        )
        connection = BlueprintEntity(
            "connection",
            "pipe",
            Position(0.5, 1.5),
        )
        route = BlueprintIR(
            "water",
            entities=(duplicate, connection),
        )

        trimmed = trim_route_endpoint_overlaps(route, (pump,))

        self.assertEqual(
            [entity.id for entity in trimmed.entities],
            ["connection"],
        )

    def test_starter_power_rejects_touching_water_and_steam_pipes(self):
        water = BlueprintEntity(
            "water",
            "pipe",
            Position(-47.5, 4.5),
            entity_type="pipe",
            metadata={
                "material_name": "water",
                "template_role": "inter-port-route",
            },
        )
        steam = BlueprintEntity(
            "steam",
            "pipe",
            Position(-48.5, 4.5),
            entity_type="pipe",
            metadata={"template_role": "steam"},
        )

        with self.assertRaisesRegex(
            ValueError,
            "water route touches the steam manifold",
        ):
            validate_starter_power_fluid_networks(
                BlueprintIR("mixed", entities=(water, steam))
            )

    def test_starter_power_fluid_guard_blocks_steam_adjacency(self):
        steam = BlueprintEntity(
            "steam",
            "pipe",
            Position(3.5, 4.5),
            entity_type="pipe",
            metadata={"template_role": "steam"},
        )

        self.assertEqual(
            starter_power_fluid_guard_tiles((steam,)),
            {
                (3, 4),
                (3, 3),
                (4, 4),
                (3, 5),
                (2, 4),
            },
        )

    def test_starter_power_accepts_separate_connected_fluid_networks(
        self,
    ):
        entities = tuple(
            BlueprintEntity(
                f"water-{index}",
                "pipe",
                Position(x + 0.5, 0.5),
                entity_type="pipe",
                metadata=(
                    {"template_role": "water-input"}
                    if index == 2
                    else {
                        "material_name": "water",
                        "template_role": "inter-port-route",
                    }
                ),
            )
            for index, x in enumerate((0, 1, 2))
        ) + tuple(
            BlueprintEntity(
                f"steam-{index}",
                "pipe",
                Position(x + 0.5, 3.5),
                entity_type="pipe",
                metadata={"template_role": "steam"},
            )
            for index, x in enumerate((0, 1, 2))
        )

        validate_starter_power_fluid_networks(
            BlueprintIR("separate", entities=entities)
        )

    def test_smelting_fuel_matches_stack_batched_transfer_actions(self):
        self.assertEqual(
            temporary_smelting_fuel(
                craft_catalog(),
                iron_plates=103,
                copper_plates=6,
            ),
            12,
        )

    def test_stored_power_fuel_lane_derives_rotated_buffer_geometry(self):
        previews = tuple(
            {
                "name": "transport-belt",
                "position": {"x": -40.5, "y": y},
                "direction": 8,
                "role": "fuel-belt",
            }
            for y in (4.5, 5.5, 6.5, 7.5, 8.5, 9.5)
        )

        self.assertEqual(
            fuel_buffer_geometry(previews),
            (
                Position(-40.5, 2.5),
                Position(-40.5, 3.5),
                0,
            ),
        )

    def test_bootstrap_supply_targets_include_physical_transfers(self):
        plan = SimpleNamespace(
            required_items={
                "burner-inserter": 1,
                "wooden-chest": 1,
            },
            actions=(
                PlanAction(
                    "fill",
                    "transfer_inventory",
                    "Fill fuel.",
                    {
                        "source_kind": "worker",
                        "items": {"coal": STEAM_FUEL_RESERVE},
                    },
                ),
                PlanAction(
                    "ignore",
                    "transfer_inventory",
                    "Unrelated depot transfer.",
                    {
                        "source_kind": "entity",
                        "items": {"coal": 10},
                    },
                ),
            ),
        )

        self.assertEqual(
            bootstrap_worker_supply_targets(plan),
            {
                "burner-inserter": 1,
                "coal": STEAM_FUEL_RESERVE,
                "wooden-chest": 1,
            },
        )

    def test_direction_repair_corrects_both_persisted_inserters(self):
        mission = bootstrap_mission("repair", "capability-hash")
        power = PlanRevision(
            "power-plan",
            1,
            GoalSpec(
                "power-goal",
                "Build power.",
                "Power",
                player_index=1,
                force="player",
                surface="nauvis",
            ),
            "Power",
            "Stored power plan.",
            (),
            entity_previews=(
                *(
                    {
                        "name": "transport-belt",
                        "position": {"x": -40.5, "y": y},
                        "direction": 8,
                        "role": "fuel-belt",
                    }
                    for y in (
                        4.5,
                        5.5,
                        6.5,
                        7.5,
                        8.5,
                        9.5,
                    )
                ),
                {
                    "name": "burner-inserter",
                    "position": {"x": -41.5, "y": 7.5},
                    "direction": 12,
                    "role": "fuel-inserter",
                },
                {
                    "name": "boiler",
                    "position": {"x": -43.5, "y": 8},
                    "direction": 8,
                    "role": "boiler",
                },
            ),
        )
        site = BootstrapSite(
            Position(-16, 48),
            {
                "left": -64,
                "top": 0,
                "right": 32,
                "bottom": 96,
            },
            {},
            (),
            (0.0, 0, 0.0, 0.0, 0.0),
        )

        repair = compile_power_direction_repair(
            mission,
            "bootstrap-1",
            power,
            site,
            {},
            craft_catalog(),
            world_profile_fingerprint="world",
            seed=424242,
        )

        self.assertEqual(len(repair.actions), 3)
        self.assertEqual(
            repair.revision_hash,
            "1697699c5acd9fc01fd9c3f659de056c9c15137b6ebacaafaf96729330b2147d",
        )
        by_id = {action.id: action for action in repair.actions}
        self.assertEqual(
            by_id[
                "bootstrap-correct-power-buffer-loader"
            ].payload["direction"],
            0,
        )
        self.assertEqual(
            by_id[
                "bootstrap-correct-power-fuel-inserter"
            ].payload["direction"],
            4,
        )
        self.assertEqual(
            by_id["bootstrap-prime-power-boiler"].payload[
                "source_position"
            ],
            {"x": -40.5, "y": 2.5},
        )

    def test_power_fuel_delivery_tops_up_from_registered_mining(self):
        mission = bootstrap_mission("fuel-delivery", "capability-hash")
        power = PlanRevision(
            "power-plan",
            1,
            GoalSpec(
                "power",
                "power",
                "power",
                1,
                "player",
                "nauvis",
            ),
            "Power",
            "Power",
            (),
            entity_previews=(
                {
                    "name": "wooden-chest",
                    "position": {"x": -40.5, "y": 2.5},
                    "role": "fuel-buffer",
                },
            ),
        )
        endpoint = InputEndpoint(
            "coal-buffer",
            "coal",
            30,
            123,
            Position(40.5, -20.5),
            0,
            "player",
            "nauvis",
            1,
            source_mode="local_output_buffer",
        )
        site = BootstrapSite(
            Position(0, 0),
            {
                "left": -48,
                "top": -48,
                "right": 48,
                "bottom": 48,
            },
            {},
            (),
            (0.0, 0, 0.0, 0.0, 0.0),
        )

        plan = compile_power_fuel_delivery(
            mission,
            "bootstrap-1",
            power,
            endpoint,
            site,
            {},
            craft_catalog(),
            world_profile_fingerprint="world",
            seed=42,
        )

        self.assertEqual(plan.required_items, {})
        # Six early 100-coal loads keep the boilers lit, then one top-up
        # brings the buffer to the 700 operating target.
        self.assertEqual(len(plan.actions), 14)
        self.assertEqual(
            plan.revision_hash,
            "86698d6891e936b0e3e292cc7b836ca8fac92b0458718d1507032b16b8fe15bd",
        )
        early = plan.actions[:12]
        self.assertTrue(
            all(value.payload["items"] == {"coal": 100} for value in early)
        )
        self.assertTrue(
            all(
                "destination_target_counts" not in value.payload
                for value in early
            )
        )
        self.assertTrue(
            all(value.payload["wait_for_items"] for value in early[0::2])
        )
        for previous, current in zip(
            plan.actions, plan.actions[1:], strict=False
        ):
            self.assertEqual(current.depends_on, (previous.id,))
        withdraw, deliver = plan.actions[12:]
        self.assertEqual(withdraw.payload["items"], {"coal": 700})
        self.assertEqual(withdraw.payload["source_unit_number"], 123)
        self.assertEqual(
            withdraw.payload["source_endpoint_id"],
            "coal-buffer",
        )
        self.assertTrue(withdraw.payload["destination_target_counts"])
        self.assertTrue(withdraw.payload["wait_for_items"])
        self.assertEqual(deliver.depends_on, (withdraw.id,))
        self.assertTrue(deliver.payload["destination_target_counts"])
        self.assertEqual(deliver.payload["destination_position"], {
            "x": -40.5,
            "y": 2.5,
        })

    def test_temporary_furnaces_load_a_cycle_before_unloading(self):
        mission = bootstrap_mission("batches", "capability-hash")
        site = BootstrapSite(
            Position(0, 0),
            {
                "left": -48,
                "top": -48,
                "right": 48,
                "bottom": 48,
            },
            {},
            (),
            (0.0, 0, 0.0, 0.0, 0.0),
        )

        plan, _ = inventory_preparation_plan(
            mission,
            "bootstrap-1",
            {},
            site,
            {
                "resource_samples_by_name": {
                    "coal": [{"position": {"x": 20, "y": 20}}],
                    "iron-ore": [
                        {"position": {"x": 10, "y": 10}}
                    ],
                },
                "blockers": [],
            },
            craft_catalog(),
            stage_suffix="plates",
            plan_suffix="batch-order",
            targets={"transport-belt": 268},
            furnace_positions=(
                Position(-2, 0),
                Position(2, 0),
            ),
            world_profile_fingerprint="world",
            seed=424242,
        )

        self.assertEqual(len(plan.actions), 19)
        self.assertEqual(
            plan.revision_hash,
            "2810d5605acae6fa2a5f81ad0a6fa9261c4ef1ece8cc0541b4a626cc80a499c9",
        )
        action_ids = [action.id for action in plan.actions]
        load_second = (
            "bootstrap-batch-order-load-iron-ore-01-02"
        )
        unload_first = (
            "bootstrap-batch-order-unload-iron-ore-01-01"
        )
        self.assertLess(
            action_ids.index(load_second),
            action_ids.index(unload_first),
        )
        second_cycle_load = next(
            action
            for action in plan.actions
            if action.id
            == "bootstrap-batch-order-load-iron-ore-02-01"
        )
        self.assertIn(
            "bootstrap-batch-order-unload-iron-ore-01-01",
            second_cycle_load.depends_on,
        )

    def test_registered_extraction_replaces_repeat_hand_mining(self):
        mission = bootstrap_mission("registered-ore", "capability-hash")
        site = BootstrapSite(
            Position(0, 0),
            {
                "left": -48,
                "top": -48,
                "right": 48,
                "bottom": 48,
            },
            {},
            (),
            (0.0, 0, 0.0, 0.0, 0.0),
        )

        plan, _ = inventory_preparation_plan(
            mission,
            "bootstrap-1",
            {},
            site,
            {
                "resource_samples_by_name": {
                    "coal": [{"position": {"x": 20, "y": 20}}],
                    "iron-ore": [{"position": {"x": 10, "y": 10}}],
                },
                "blockers": [],
            },
            craft_catalog(),
            stage_suffix="plates",
            plan_suffix="registered-source",
            targets={"transport-belt": 100},
            furnace_positions=(Position(-2, 0), Position(2, 0)),
            material_sources=(
                {
                    "id": "mission-iron-1",
                    "item": "iron-ore",
                    "entity": "wooden-chest",
                    "position": {"x": 10.5, "y": 12.5},
                    "rate_per_minute": 30,
                },
            ),
            world_profile_fingerprint="world",
            seed=424242,
        )

        self.assertEqual(len(plan.actions), 10)
        self.assertEqual(
            plan.revision_hash,
            "6121e8b7fdf532257a798e9d0eed1d5ff4ddee9277ced7174cf530c199440533",
        )
        iron_actions = [
            action
            for action in plan.actions
            if action.payload.get("item") == "iron-ore"
            or "iron-ore" in action.payload.get("items", {})
        ]
        self.assertTrue(iron_actions)
        self.assertTrue(
            all(action.type != "mine_entity" for action in iron_actions)
        )
        withdrawal = next(
            action
            for action in iron_actions
            if action.type == "transfer_inventory"
        )
        self.assertEqual(
            withdrawal.payload["source_endpoint_id"],
            "mission-iron-1",
        )
        self.assertTrue(withdrawal.payload["wait_for_items"])

    def test_registered_plates_feed_a_physical_research_batch(self):
        mission = automation_science_foreman_mission(
            "registered-plates",
            "capability-hash",
            (
                {
                    "id": "fresh-zone",
                    "surface": "nauvis",
                    "left_top_x": -384,
                    "left_top_y": -384,
                    "right_bottom_x": 384,
                    "right_bottom_y": 384,
                },
            ),
        )
        site = BootstrapSite(
            Position(0, 0),
            {
                "left": -48,
                "top": -48,
                "right": 48,
                "bottom": 48,
            },
            {},
            (),
            (0.0, 0, 0.0, 0.0, 0.0),
        )

        plan, projection = inventory_preparation_plan(
            mission,
            "bootstrap-1",
            {},
            site,
            {"resource_samples_by_name": {}, "blockers": []},
            craft_catalog(),
            stage_suffix="research-batch",
            plan_suffix="registered-plate-research",
            targets={"automation-science-pack": 20},
            material_sources=(
                {
                    "id": "iron-plates",
                    "item": "iron-plate",
                    "entity": "wooden-chest",
                    "position": {"x": 10.5, "y": 12.5},
                    "rate_per_minute": 120,
                },
                {
                    "id": "copper-plates",
                    "item": "copper-plate",
                    "entity": "wooden-chest",
                    "position": {"x": 14.5, "y": 12.5},
                    "rate_per_minute": 60,
                },
            ),
            terminal_transfers=(
                {
                    "destination_entity": "lab",
                    "destination_position": {"x": 2.5, "y": 2.5},
                    "destination_inventory": "lab-input",
                    "items": {"automation-science-pack": 20},
                },
            ),
            world_profile_fingerprint="world",
            seed=424242,
        )

        self.assertEqual(len(plan.actions), 5)
        self.assertEqual(
            plan.revision_hash,
            "ac2acd3ffe91204089bda5bcd86e39776c070786f0a820b0d7f462d50849b041",
        )
        self.assertEqual(
            projection.boundary_items,
            {"copper-plate": 20, "iron-plate": 40},
        )
        self.assertFalse(
            any(action.type == "mine_entity" for action in plan.actions)
        )
        self.assertFalse(
            any(
                action.payload.get("destination_inventory")
                == "furnace-source"
                for action in plan.actions
            )
        )
        withdrawals = [
            action
            for action in plan.actions
            if action.type == "transfer_inventory"
            and action.payload.get("source_endpoint_id")
        ]
        self.assertEqual(
            {
                item
                for action in withdrawals
                for item in action.payload.get("items", {})
            },
            {"iron-plate", "copper-plate"},
        )
        self.assertEqual(
            plan.actions[-1].payload["destination_inventory"],
            "lab-input",
        )

    def test_mining_contract_binds_the_surveyed_resource_patch(self):
        context = {
            "resource_patches_by_name": {
                "iron-ore": [
                    {
                        "id": "patch-b",
                        "bounding_box": {
                            "left_top_x": 20.5,
                            "left_top_y": 10.5,
                            "right_bottom_x": 40.5,
                            "right_bottom_y": 30.5,
                        },
                    },
                    {
                        "id": "patch-a",
                        "bounding_box": {
                            "left": 20.5,
                            "top": 10.5,
                            "right": 40.5,
                            "bottom": 30.5,
                        },
                    },
                ]
            }
        }

        self.assertEqual(
            resource_patch_contract(
                context,
                "iron-ore",
                Position(25.5, 20.5),
            ),
            {
                "resource_patch_id": "patch-a",
                "resource_patch_bounds": {
                    "left": 20.5,
                    "top": 10.5,
                    "right": 40.5,
                    "bottom": 30.5,
                },
            },
        )


if __name__ == "__main__":
    unittest.main()
