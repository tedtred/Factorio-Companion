import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from factorio_companion.adapters.mission_coordinator import (
    MissionCoordinator as MissionEngine,
)
from factorio_companion.adapters.mission_services import PlanCatalogBatch
from factorio_companion.copilot_models import (
    CapabilitySnapshot,
    FactoryArchitecture,
    FluidEndpoint,
    InputEndpoint,
    TechnologySpec,
)
from factorio_companion.domain.execution import (
    ExecutionPhase,
    ExecutionState,
    PackageProgress,
    PackageStatus,
)
from factorio_companion.legacy_catalog import LegacyCatalog
from factorio_companion.mission_blueprint import MissionBlueprintCompiler
from factorio_companion.models import (
    BridgeEvent,
    PlayerSnapshot,
    Position,
    WorldSnapshot,
)
from factorio_companion.procedural_planner import PrototypeCatalog
from factorio_companion.reasoners import ReasonerDecision
from scripts.run_headless_legacy_campaign import (
    STARTER_STOCK,
    WORK_PACKAGE_BURST,
    advance_campaign_execution,
    campaign_resource_patches,
    committed_package_actions,
    execution_progress_label,
    factorio_client_command,
    progress_key,
    steam_library_paths_from_vdf,
)


def runtime_fixture():
    legacy = LegacyCatalog.load()
    items = {
        entry.current_name: {
            "name": entry.current_name,
            "stack_size": entry.stack_size,
        }
        for entry in legacy.profile.entries
    }
    items["coal"] = {
        "name": "coal",
        "stack_size": 50,
    }
    recipes = {
        entry.recipe: {
            "name": entry.recipe,
            "enabled": True,
            "ingredients": [],
            "products": [
                {
                    "name": entry.current_name,
                    "type": "item",
                    "amount": entry.product_amount,
                    "probability": 1,
                }
            ],
        }
        for entry in legacy.profile.entries
    }
    mapping_by_legacy = {
        mapping.legacy_name: mapping.current_name
        for mapping in legacy.profile.technology_mappings
    }
    military_by_legacy = {
        technology.name: technology.military
        for technology in legacy.profile.legacy_technologies
    }
    technologies = tuple(
        TechnologySpec(
            current,
            False,
            True,
            military=military_by_legacy.get(legacy_name, False),
        )
        for legacy_name, current in sorted(mapping_by_legacy.items())
    )
    catalog = {
        "items": list(items.values()),
        "recipes": list(recipes.values()),
        "machines": [],
        "entities": [],
    }
    capabilities = CapabilitySnapshot.create(
        "player",
        1,
        recipes=recipes,
        machines=(),
        entities=(),
        surfaces=("nauvis",),
        technologies=(technology.name for technology in technologies),
    )
    return capabilities, technologies, catalog


class LegacyCampaignTests(unittest.TestCase):
    def test_factorio_client_uses_fixture_mod_directory(self):
        command = factorio_client_command(
            Path("factorio.exe"),
            Path("fixture-mods"),
        )

        self.assertEqual(command[0], "factorio.exe")
        self.assertEqual(command[1], "--mod-directory")
        self.assertTrue(command[2].endswith("fixture-mods"))
        self.assertEqual(
            command[-2:],
            ["--mp-connect", "127.0.0.1:34197"],
        )

    def test_steam_library_parser_finds_nondefault_install_drives(self):
        paths = steam_library_paths_from_vdf(
            r'''
            "libraryfolders"
            {
                "0" { "path" "C:\\Program Files (x86)\\Steam" }
                "1" { "path" "D:\\SteamLibrary" }
            }
            '''
        )

        self.assertEqual(
            tuple(str(path) for path in paths),
            (
                r"C:\Program Files (x86)\Steam",
                r"D:\SteamLibrary",
            ),
        )

    def test_fixture_stocks_capacity_mining_expansion_drills(self):
        self.assertEqual(STARTER_STOCK["electric-mining-drill"], 240)

    def test_fixture_reserves_remote_ore_outside_the_local_mining_survey(self):
        patches = campaign_resource_patches()
        remote_iron = [
            value for value in patches["iron-ore"] if value["y"] < -896
        ]
        remote_copper = [
            value for value in patches["copper-ore"] if value["y"] < -896
        ]

        self.assertEqual(len(remote_iron), 300)
        self.assertEqual(len(remote_copper), 224)
        self.assertGreaterEqual(min(value["y"] for value in remote_iron), -1152)
        self.assertGreaterEqual(min(value["y"] for value in remote_copper), -1152)

    def test_runner_exposes_fixture_only_capacity_stage_rollback(self):
        source = (
            Path(__file__).parents[1]
            / "scripts"
            / "run_headless_legacy_campaign.py"
        ).read_text(encoding="utf-8")
        self.assertIn('"--rollback-capacity-stage"', source)
        self.assertIn('"action": "rollback_started_fixture_stage"', source)
        self.assertIn(
            '"stage_id": "stage-052-capacity-mining"',
            source,
        )

    def test_runner_exposes_fixture_only_science_lab_stage_rollback(self):
        source = (
            Path(__file__).parents[1]
            / "scripts"
            / "run_headless_legacy_campaign.py"
        ).read_text(encoding="utf-8")
        self.assertIn('"--rollback-science-lab-stage"', source)
        self.assertIn(
            '"action": "rewind_unproductive_fixture_research"',
            source,
        )
        self.assertIn(
            '"stage_id": "stage-065-logistic-science-pack-labs"',
            source,
        )
        self.assertIn('"--repair-stale-research-cache"', source)
        self.assertIn('"action": "clear_fixture_research_cache"', source)
        self.assertIn('"--rollback-rail-stage"', source)
        self.assertIn(
            '"stage_id": "stage-067-remote-resource-rail"',
            source,
        )
        self.assertIn('"--repair-orphan-rail-rollback"', source)
        self.assertIn('"action": "remove_orphan_fixture_rails"', source)

    def test_campaign_worker_bursts_contiguous_authoritative_actions(self):
        calls = []

        class Bridge:
            def work_package_step(
                self,
                task_id,
                package_id,
                *,
                compact=False,
                max_actions=1,
            ):
                calls.append((task_id, package_id, compact, max_actions))
                completed = len(calls)
                return {
                    "execution": {"phase": "execute_packages"},
                    "package": {
                        "status": "working",
                        "completed_action_count": completed,
                    },
                    "worker": {"last_progress_tick": completed},
                }

        execution = ExecutionState(
            id="execution-1",
            plan_id="plan-1",
            revision_hash="hash-1",
            owner_player=1,
            force="player",
            surface="nauvis",
            phase=ExecutionPhase.EXECUTE_PACKAGES,
            packages=(
                PackageProgress(
                    id="package-1",
                    action_ids=tuple(f"action-{value}" for value in range(16)),
                    status=PackageStatus.WORKING,
                ),
            ),
        )

        progress_tick = advance_campaign_execution(Bridge(), execution)

        self.assertEqual(len(calls), WORK_PACKAGE_BURST)
        self.assertTrue(all(call[2] for call in calls))
        self.assertTrue(all(call[3] == 16 for call in calls))
        self.assertEqual(progress_tick, WORK_PACKAGE_BURST)

    def test_catalog_batch_rate_ignores_an_existing_target_endpoint(self):
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "widget",
                        "energy": 1,
                        "ingredients": [
                            {"name": "iron-plate", "amount": 2},
                        ],
                        "products": [
                            {"name": "widget", "amount": 1},
                        ],
                    },
                ],
                "machines": [
                    {
                        "name": "assembling-machine-2",
                        "categories": ["crafting"],
                    },
                ],
            }
        )
        endpoints = (
            InputEndpoint(
                "old-widget-output",
                "widget",
                120,
                1,
                Position(0, 0),
                0,
                "player",
                "nauvis",
                1,
            ),
            InputEndpoint(
                "plate-source",
                "iron-plate",
                4,
                2,
                Position(0, 4),
                0,
                "player",
                "nauvis",
                1,
            ),
        )

        rate, _ = PlanCatalogBatch.batch_throughput(
            catalog,
            "widget",
            10,
            20,
            endpoints,
            (),
        )

        self.assertEqual(rate, 2)

    def test_catalog_barrel_batch_caps_rate_and_extends_window(self):
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "heavy-oil-barrel",
                        "energy": 1,
                        "categories": ["crafting-with-fluid"],
                        "ingredients": [
                            {
                                "name": "empty-barrel",
                                "amount": 1,
                                "catalyst_amount": 1,
                            },
                            {
                                "name": "heavy-oil",
                                "amount": 50,
                                "type": "fluid",
                            },
                        ],
                        "products": [
                            {
                                "name": "heavy-oil-barrel",
                                "amount": 1,
                            },
                        ],
                    },
                ],
                "machines": [
                    {
                        "name": "assembling-machine-2",
                        "categories": ["crafting-with-fluid"],
                    },
                ],
            }
        )
        items = (
            InputEndpoint(
                "barrel-source",
                "empty-barrel",
                120,
                1,
                Position(0, 0),
                0,
                "player",
                "nauvis",
                1,
            ),
        )
        fluids = (
            FluidEndpoint(
                "heavy-source",
                "heavy-oil",
                390,
                2,
                Position(0, 4),
                0,
                "player",
                "nauvis",
                1,
            ),
        )

        rate, window_ticks = PlanCatalogBatch.batch_throughput(
            catalog,
            "heavy-oil-barrel",
            10,
            20,
            items,
            fluids,
        )

        self.assertEqual(rate, 7.8)
        self.assertGreater(window_ticks, 7200)

    def test_large_catalog_recipe_rate_fits_one_radial_cell(self):
        recipe = {
            "ingredients": [
                {"name": "low-density-structure", "amount": 150},
                {"name": "processing-unit", "amount": 16},
                {"name": "efficiency-module-3", "amount": 2},
                {"name": "rocket-launcher", "amount": 4},
                {"name": "fission-reactor-equipment", "amount": 2},
                {"name": "exoskeleton-equipment", "amount": 4},
                {"name": "radar", "amount": 2},
                {"name": "raw-fish", "amount": 1},
            ]
        }

        rate = PlanCatalogBatch.desired_rate(1, recipe)

        self.assertEqual(rate, 0.8)

    def test_replaced_catalog_behavior_stocks_the_real_recipe_product(self):
        capabilities, technologies, catalog = runtime_fixture()
        for recipe in catalog["recipes"]:
            if recipe["name"] == "satellite":
                recipe["products"] = [
                    {
                        "name": "satellite",
                        "type": "item",
                        "amount": 1,
                        "probability": 1,
                    }
                ]
                recipe["enabled"] = True
                break
        catalog["items"].append({"name": "satellite", "stack_size": 1})
        snapshot = WorldSnapshot(
            1,
            [
                PlayerSnapshot(
                    1,
                    "fixture",
                    "player",
                    "nauvis",
                    Position(0, 0),
                )
            ],
            surfaces=["nauvis"],
        )
        event = BridgeEvent(
            100,
            "user_order",
            1,
            {"player_index": 1},
        )
        decision = ReasonerDecision(
            "create_mission",
            "",
            "",
            "Legacy campaign",
            mission_kind="legacy_catalog_campaign",
            mission_objective="Stock the legacy catalog.",
        )
        mission = MissionBlueprintCompiler().compile(
            decision,
            event,
            snapshot,
            capabilities,
            technologies,
            catalog,
        )
        ledger = replace(
            mission.catalog_ledger,
            completed_items=tuple(
                target.catalog_id
                for target in mission.catalog_ledger.targets
                if target.catalog_id != "satellite"
            ),
        )
        mission = replace(mission, catalog_ledger=ledger)
        stage = next(
            value
            for value in mission.stages
            if value.id == "stage-210-catalog-production"
        )
        engine = MissionEngine(
            bridge=SimpleNamespace(
                prototype_catalog=lambda _force: catalog,
            )
        )

        sketch = PlanCatalogBatch(engine.bridge).execute(
            mission,
            stage,
            capabilities,
            technologies,
        )

        self.assertEqual(
            sketch.strategy_preferences["catalog_item"],
            "satellite",
        )
        self.assertEqual(
            sketch.strategy_preferences["catalog_behavior_item"],
            "rocket-silo",
        )
        self.assertEqual(
            sketch.topology_blocks[0].target_item,
            "satellite",
        )

    def test_science_demands_aggregate_shared_inputs_with_single_headroom(self):
        recipes = [
            {
                "name": item,
                "ingredients": [{"name": "shared-part", "amount": 1}],
                "products": [{"name": item, "amount": 1}],
            }
            for item in (
                "automation-science-pack",
                "logistic-science-pack",
                "chemical-science-pack",
                "production-science-pack",
                "utility-science-pack",
            )
        ]
        recipes.append(
            {
                "name": "shared-part",
                "ingredients": [{"name": "iron-ore", "amount": 2}],
                "products": [{"name": "shared-part", "amount": 1}],
            }
        )

        demands = MissionBlueprintCompiler._legacy_science_demands(
            {"recipes": recipes}
        )

        self.assertEqual(demands["automation-science-pack"], 60)
        self.assertEqual(demands["utility-science-pack"], 60)
        self.assertEqual(demands["shared-part"], 375)
        self.assertEqual(demands["iron-ore"], 750)

    def test_campaign_stage_rates_cover_sixty_spm_recipe_contracts(self):
        recipes = [
            {
                "name": "automation-science-pack",
                "ingredients": [{"name": "iron-gear-wheel", "amount": 1}],
                "products": [{"name": "automation-science-pack", "amount": 1}],
            },
            {
                "name": "logistic-science-pack",
                "ingredients": [
                    {"name": "transport-belt", "amount": 1},
                    {"name": "inserter", "amount": 1},
                ],
                "products": [{"name": "logistic-science-pack", "amount": 1}],
            },
            {
                "name": "chemical-science-pack",
                "ingredients": [
                    {"name": "advanced-circuit", "amount": 3},
                    {"name": "engine-unit", "amount": 2},
                    {"name": "sulfur", "amount": 1},
                ],
                "products": [{"name": "chemical-science-pack", "amount": 2}],
            },
            {
                "name": "production-science-pack",
                "ingredients": [
                    {"name": "rail", "amount": 30},
                    {"name": "electric-furnace", "amount": 1},
                    {"name": "productivity-module", "amount": 1},
                ],
                "products": [{"name": "production-science-pack", "amount": 3}],
            },
            {
                "name": "utility-science-pack",
                "ingredients": [
                    {"name": "processing-unit", "amount": 2},
                    {"name": "flying-robot-frame", "amount": 1},
                    {"name": "low-density-structure", "amount": 3},
                ],
                "products": [{"name": "utility-science-pack", "amount": 3}],
            },
            {
                "name": "spidertron",
                "ingredients": [
                    {"name": "raw-fish", "amount": 1},
                ],
                "products": [{"name": "spidertron", "amount": 1}],
            },
        ]
        technologies = tuple(
            TechnologySpec(name, False, True)
            for name in (
                "logistic-science-pack",
                "chemical-science-pack",
                "production-science-pack",
                "utility-science-pack",
                "uranium-processing",
            )
        )
        stages = MissionBlueprintCompiler()._legacy_campaign_stages(
            "mission",
            "military",
            technologies,
            (),
            1,
            "profile",
            {"recipes": recipes},
        )
        by_id = {stage.id: stage for stage in stages}

        expected_targets = {
            "stage-036-transport-belt-supply": 75,
            "stage-037-inserter-supply": 75,
            "stage-085-engine-unit": 75,
            "stage-087-advanced-circuit": 112.5,
            "stage-096-rail": 750,
            "stage-097-electric-furnace": 25,
            "stage-098-productivity-module": 25,
            "stage-113-low-density-structure": 75,
            "stage-114-flying-robot-frame": 25,
        }
        for stage_id, expected in expected_targets.items():
            self.assertEqual(
                by_id[stage_id].verification["target_rate_per_minute"],
                expected,
                stage_id,
            )
        self.assertEqual(
            by_id["stage-036-transport-belt-supply"].verification[
                "minimum_supply_count"
            ],
            4000,
        )
        self.assertEqual(
            by_id["stage-039-stone-furnace-supply"].verification[
                "minimum_supply_count"
            ],
            220,
        )
        self.assertEqual(
            by_id["stage-051-electric-mining-drill-supply"].verification[
                "minimum_supply_count"
            ],
            700,
        )
        self.assertEqual(
            by_id["stage-058-steel-chest-rail-supply"].verification[
                "minimum_supply_count"
            ],
            500,
        )
        self.assertEqual(
            by_id["stage-059-fast-inserter-rail-supply"].verification[
                "minimum_supply_count"
            ],
            600,
        )
        self.assertFalse(
            by_id["stage-036-transport-belt-supply"].verification.get(
                "batch_production",
                False,
            )
        )
        self.assertFalse(
            by_id["stage-037-inserter-supply"].verification.get(
                "batch_production",
                False,
            )
        )
        self.assertEqual(
            by_id["stage-055-transport-belt-resupply"].verification[
                "minimum_supply_count"
            ],
            7000,
        )
        self.assertEqual(
            by_id["stage-055-transport-belt-resupply"].verification[
                "target_rate_per_minute"
            ],
            300,
        )
        self.assertEqual(
            by_id["stage-086-chemical-precursors"].verification[
                "output_rates"
            ]["sulfur"],
            37.5,
        )
        self.assertEqual(
            by_id["stage-111-sulfuric-electronics"].verification[
                "output_rates"
            ]["processing-unit"],
            50,
        )
        self.assertEqual(
            by_id["stage-111-sulfuric-electronics"].verification[
                "fluid_output_rates"
            ],
            {"sulfuric-acid": 4500.0},
        )
        stage_ids = [stage.id for stage in stages]
        self.assertLess(
            stage_ids.index("stage-076-campaign-plate-capacity"),
            stage_ids.index("stage-075-chemical-smelting"),
        )
        uranium_stage_ids = [
            "stage-126-research-uranium-processing",
            "stage-127-bulk-inserter-supply",
            "stage-127-centrifuge-supply",
            "stage-128-uranium-mining",
            "stage-129-uranium-processing",
        ]
        self.assertEqual(
            [
                stage_id
                for stage_id in stage_ids
                if stage_id in uranium_stage_ids
            ],
            uranium_stage_ids,
        )
        self.assertEqual(
            by_id[
                "stage-126-research-uranium-processing"
            ].required_capabilities,
            (
                "uranium-processing",
                "mining-productivity-3",
                "bulk-inserter",
            ),
        )
        self.assertLess(
            stage_ids.index("stage-199-raw-fish-gathering"),
            stage_ids.index("stage-200-research-finite-catalog"),
        )
        self.assertEqual(
            by_id["stage-200-research-finite-catalog"].dependencies,
            ("stage-199-raw-fish-gathering",),
        )
        self.assertTrue(
            by_id[
                "stage-127-bulk-inserter-supply"
            ].verification["register_supply"]
        )
        self.assertEqual(
            by_id["stage-128-uranium-mining"].verification["output_rates"],
            {"uranium-ore": 450.0},
        )
        self.assertEqual(
            by_id["stage-129-uranium-processing"].verification["stock_targets"],
            {"uranium-235": 200, "uranium-238": 200},
        )

    def test_campaign_driver_advances_each_physical_work_package(self):
        calls = []

        class Bridge:
            def work_package_step(
                self,
                task_id,
                package_id,
                *,
                compact=False,
                max_actions=1,
            ):
                calls.append(
                    ("package", task_id, package_id, compact, max_actions)
                )
                return {
                    "worker": {
                        "last_progress_tick": (
                            10 if package_id == "package-1" else 20
                        ),
                    },
                }

        execution = ExecutionState(
            id="execution-1",
            plan_id="plan-1",
            revision_hash="hash-1",
            owner_player=1,
            force="player",
            surface="nauvis",
            phase=ExecutionPhase.EXECUTE_PACKAGES,
            packages=(
                PackageProgress(
                    "package-1", ("action-1",), status=PackageStatus.WORKING
                ),
                PackageProgress(
                    "package-2", ("action-2",), status=PackageStatus.PENDING
                ),
                PackageProgress(
                    "package-3",
                    ("action-3",),
                    completed_action_ids=("action-3",),
                    status=PackageStatus.COMPLETE,
                ),
            ),
        )
        latest_progress_tick = advance_campaign_execution(Bridge(), execution)
        self.assertEqual(
            calls,
            [
                ("package", "execution-1", "package-1", True, 16),
                ("package", "execution-1", "package-2", True, 16),
            ],
        )
        self.assertEqual(latest_progress_tick, 20)

    def test_execution_progress_label_reports_package_action_counts(self):
        execution = ExecutionState(
            id="execution-1",
            plan_id="plan-1",
            revision_hash="hash-1",
            owner_player=1,
            force="player",
            surface="nauvis",
            phase=ExecutionPhase.EXECUTE_PACKAGES,
            mission_id="mission-1",
            mission_stage_id="stage-035-smelting",
            packages=(
                PackageProgress(
                    "package-1",
                    tuple(str(value) for value in range(20)),
                    tuple(str(value) for value in range(12)),
                    PackageStatus.WORKING,
                    current_batch=1,
                    current_action=2,
                ),
                PackageProgress(
                    "package-2",
                    tuple(str(value) for value in range(20, 30)),
                    tuple(str(value) for value in range(20, 28)),
                    PackageStatus.WORKING,
                    current_action=8,
                ),
            ),
        )

        self.assertEqual(
            execution_progress_label([execution], ("mission-1",)),
            "stage-035-smelting:12/20+8/10",
        )
        self.assertEqual(
            committed_package_actions([execution], ("mission-1",)),
            20,
        )

    def test_progress_key_reuses_supplied_bounded_snapshots(self):
        mission = SimpleNamespace(
            spec=SimpleNamespace(id="mission-1"),
            status=SimpleNamespace(value="active"),
            current_stage_id="stage-035-smelting",
            catalog_ledger=None,
        )
        execution = ExecutionState(
            id="execution-1",
            plan_id="plan-1",
            revision_hash="hash-1",
            owner_player=1,
            force="player",
            surface="nauvis",
            phase=ExecutionPhase.EXECUTE_PACKAGES,
            mission_id="mission-1",
            packages=(
                PackageProgress(
                    "package-1",
                    ("action-1", "action-2"),
                    status=PackageStatus.WORKING,
                    current_batch=1,
                    current_action=2,
                ),
            ),
        )

        state = progress_key(
            None,
            ("mission-1",),
            missions=[mission],
            executions=[execution],
        )

        self.assertIn('"stage": "stage-035-smelting"', state)
        self.assertIn('"action": 2', state)

    def test_campaign_compiles_two_hashed_grants_and_all_domain_stages(self):
        capabilities, technologies, catalog = runtime_fixture()
        snapshot = WorldSnapshot(
            1,
            [
                PlayerSnapshot(
                    1,
                    "fixture",
                    "player",
                    "nauvis",
                    Position(100, 200),
                )
            ],
            surfaces=["nauvis"],
        )
        event = BridgeEvent(
            99,
            "user_order",
            1,
            {
                "player_index": 1,
                "text": "Build every Factorio 1.0 craftable item.",
            },
        )
        decision = ReasonerDecision(
            "create_mission",
            "",
            "",
            "Legacy campaign",
            mission_kind="legacy_catalog_campaign",
            mission_objective="Build every Factorio 1.0 craftable item.",
            mission_architecture="auto",
        )
        compiler = MissionBlueprintCompiler()
        civilian = compiler.compile(
            decision,
            event,
            snapshot,
            capabilities,
            technologies,
            catalog,
        )
        military = compiler.compile_linked_military(
            civilian,
            capabilities,
            technologies,
            catalog,
        )
        self.assertEqual(civilian.envelope.envelope_schema, 2)
        self.assertEqual(
            civilian.spec.architecture,
            FactoryArchitecture.HYBRID_RAIL,
        )
        self.assertEqual(len(civilian.catalog_ledger.targets), 151)
        self.assertEqual(len(military.catalog_ledger.targets), 39)
        self.assertFalse(civilian.envelope.allow_military)
        self.assertTrue(military.envelope.allow_military)
        self.assertGreaterEqual(
            civilian.envelope.material_budget.get("coal", 0),
            200,
        )
        self.assertEqual(
            civilian.spec.linked_military_mission_id,
            military.spec.id,
        )
        self.assertEqual(
            civilian.spec.catalog_profile_hash,
            civilian.envelope.catalog_profile_hash,
        )
        self.assertEqual(
            civilian.spec.constraints["planning_center"],
            {"x": 100, "y": 200},
        )
        domains = {
            str(stage.verification.get("domain", stage.kind))
            for stage in civilian.stages
        }
        self.assertTrue(
            {
                "resource-discovery",
                "power",
                "mining",
                "smelting",
                "solid-assembly",
                "rail-deliveries",
                "science-labs",
                "rocket-construction",
                "rocket-launch",
                "catalog-production",
                "linked_mission",
            }
            <= domains
        )
        stage_ids = [
            stage.id
            for stage in civilian.stages
        ]
        railway_research = stage_ids.index(
            "stage-066-research-railway"
        )
        self.assertEqual(
            civilian.stages[
                railway_research
            ].required_capabilities,
            ("automated-rail-transportation",),
        )
        railway_build = stage_ids.index(
            "stage-067-remote-resource-rail"
        )
        logistic_labs = next(
            index
            for index, stage in enumerate(civilian.stages)
            if (
                stage.verification.get("domain") == "science-labs"
                and "logistic-science-pack"
                in stage.verification.get("science_items", ())
            )
        )
        self.assertLess(logistic_labs, railway_research)
        self.assertEqual(railway_build, railway_research + 1)
        distribution_research = stage_ids.index(
            "stage-068-research-electric-distribution"
        )
        self.assertEqual(distribution_research, railway_build + 1)
        self.assertEqual(
            civilian.stages[distribution_research].dependencies,
            ("stage-067-remote-resource-rail",),
        )
        self.assertEqual(len(stage_ids), len(set(stage_ids)))
        by_id = {stage.id: stage for stage in civilian.stages}
        for stage_id in (
            "stage-039-stone-furnace-supply",
            "stage-044-lab-supply",
            "stage-053-underground-belt-supply",
            "stage-054-long-handed-inserter-supply",
            "stage-055-transport-belt-resupply",
            "stage-057-assembling-machine-1-supply",
            "stage-072-pumpjack-supply",
            "stage-074-assembling-machine-2-supply",
            "stage-078-medium-electric-pole-supply",
            "stage-079-steel-chest-supply",
            "stage-081-oil-refinery-supply",
            "stage-082-chemical-plant-supply",
            "stage-083-pipe-supply",
            "stage-091-offshore-pump-supply",
            "stage-092-pipe-to-ground-supply",
        ):
            self.assertTrue(
                by_id[stage_id].verification["register_supply"],
                stage_id,
            )
            self.assertTrue(
                by_id[stage_id].verification["batch_production"],
                stage_id,
            )
        registered_supply_stages = [
            stage
            for stage in civilian.stages
            if stage.verification.get("register_supply")
        ]
        self.assertTrue(registered_supply_stages)
        self.assertEqual(
            {
                stage.id
                for stage in registered_supply_stages
                if not stage.verification.get("batch_production")
            },
            {
                "stage-036-transport-belt-supply",
                "stage-037-inserter-supply",
            },
        )
        science_stages = [
            stage
            for stage in civilian.stages
            if str(stage.verification.get("target_item", "")).endswith(
                "science-pack"
            )
        ]
        self.assertTrue(science_stages)
        self.assertTrue(
            all(
                stage.verification["target_rate_per_minute"] == 60
                for stage in science_stages
            )
        )


if __name__ == "__main__":
    unittest.main()
