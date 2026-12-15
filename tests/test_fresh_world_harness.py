import json
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from factorio_companion.capabilities.mining_policy import select_mining_chest
from factorio_companion.domain.json_values import freeze_json_object
from factorio_companion.headless import FRESH_TEST_MARKER_MOD, HeadlessScenario
from factorio_companion.models import Position
from scripts.run_headless_fresh_campaign import (
    assert_power_gate,
    final_result,
    fresh_scenario,
    parse_args,
    refresh_resume_mods,
    resolve_artifact_dir,
    resume_working_copy,
    supply_deficits,
    write_json,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
HELPER_CONTROL = (
    ROOT
    / "mods"
    / "factorio-companion-test-helper_2.0.0"
    / "control.lua"
).read_text(encoding="utf-8")
HELPER_MUTATIONS = (
    ROOT
    / "mods"
    / "factorio-companion-test-helper_2.0.0"
    / "mutations.lua"
).read_text(encoding="utf-8")
PRODUCTION_MOD_ROOT = ROOT / "mods" / "factorio-companion_2.0.0"
CONTROL_ROOT = (PRODUCTION_MOD_ROOT / "control.lua").read_text(encoding="utf-8")
CONTROL = CONTROL_ROOT + "\n" + "\n".join(
    (
        PRODUCTION_MOD_ROOT
        / (module.replace(".", "/") + ".lua")
    ).read_text(encoding="utf-8")
    for module in re.findall(r'require\("([^"]+)"\)', CONTROL_ROOT)
)
CONTROL += "\n" + (
    PRODUCTION_MOD_ROOT / "fc" / "state_repository.lua"
).read_text(encoding="utf-8")


class FreshWorldHarnessTests(unittest.TestCase):
    def test_fixture_sources_are_registered_through_protocol_v2(self):
        class Bridge:
            registrations = []

            def register_sources(self, registration):
                self.registrations.append(registration)
                return {
                    "ok": True,
                    "input_endpoints": [{"id": "iron-source"}],
                }

        bridge = Bridge()
        result = {
            "endpoint": {"endpoint_id": "iron-source"},
            "source_registration": {
                "inputs": [{"endpoint_id": "iron-source"}],
            },
        }

        HeadlessScenario._register_source_contract(result, bridge)

        self.assertEqual(len(bridge.registrations), 1)
        self.assertEqual(result["endpoint"], {"id": "iron-source"})

    def test_fresh_profile_is_base_only_and_disables_enemy_bases(self):
        mod_list = json.loads(
            (FIXTURES / "mod-list-fresh-base.json").read_text(
                encoding="utf-8"
            )
        )
        enabled = {
            value["name"]
            for value in mod_list["mods"]
            if value.get("enabled")
        }
        self.assertEqual(
            enabled,
            {
                "base",
                "factorio-companion",
                "factorio-companion-test-helper",
                "factorio-companion-fresh-test-marker",
            },
        )
        map_gen = json.loads(
            (FIXTURES / "map-gen-settings-fresh.json").read_text(
                encoding="utf-8"
            )
        )
        enemy = map_gen["autoplace_controls"]["enemy-base"]
        self.assertEqual(
            enemy,
            {
                "frequency": "none",
                "size": "none",
                "richness": "none",
            },
        )

    def test_fresh_marker_suppresses_and_guards_fixture_mutation(self):
        self.assertTrue(FRESH_TEST_MARKER_MOD.is_dir())
        self.assertIn(
            '"factorio-companion-fresh-test-marker"',
            HELPER_CONTROL,
        )
        self.assertIn(
            "if not fresh_world_mode() then\n    fixture.on_init()",
            HELPER_CONTROL,
        )
        self.assertIn(
            "if not fresh_world_mode() then\n    fixture.on_tick(event)",
            HELPER_CONTROL,
        )
        self.assertIn(
            "fixture mutation is disabled in fresh-world mode",
            HELPER_MUTATIONS,
        )

    def test_scenario_selects_fresh_configs_and_fixed_seed(self):
        args = parse_args(
            [
                "--artifact-dir",
                "artifacts/test-fresh-config",
                "--image",
                "factorio:test",
                "--seed",
                "8675309",
            ]
        )
        scenario = fresh_scenario(
            args,
            ROOT / "artifacts" / "test-fresh-config" / "run-1",
            "run-1",
        )

        self.assertEqual(
            scenario.mod_list_name,
            "mod-list-fresh-base.json",
        )
        self.assertEqual(
            scenario.map_gen_settings_name,
            "map-gen-settings-fresh.json",
        )
        self.assertEqual(scenario.map_settings_name, "")
        self.assertEqual(scenario.map_gen_seed, 8675309)

    def test_normal_runs_always_receive_unique_artifact_directories(self):
        args = parse_args(
            [
                "--artifact-dir",
                "artifacts/test-fresh-unique",
                "--seed",
                "8675310",
            ]
        )

        first, first_id, first_resume = resolve_artifact_dir(args)
        second, second_id, second_resume = resolve_artifact_dir(args)

        self.assertNotEqual(first, second)
        self.assertNotEqual(first_id, second_id)
        self.assertFalse(first_resume)
        self.assertFalse(second_resume)
        self.assertEqual(
            first.parent,
            (ROOT / "artifacts" / "test-fresh-unique").resolve(),
        )

    def test_red_science_target_uses_the_foreman_acceptance_path(self):
        args = parse_args(
            [
                "--stop-after",
                "red-science",
                "--seed",
                "424242",
            ]
        )
        runner = (
            ROOT / "scripts" / "run_headless_fresh_campaign.py"
        ).read_text(encoding="utf-8")

        self.assertEqual(args.stop_after, "red-science")
        self.assertIn("automation_science_foreman_mission(", runner)
        self.assertIn("MissionCoordinator(", runner)
        self.assertIn('"stage-020-logistics-research"', runner)
        self.assertIn('"research-batch"', runner)
        self.assertIn('"logistics-unlocked"', runner)
        self.assertIn('"red-production-stock"', runner)
        self.assertIn('"red-production"', runner)
        self.assertIn(
            '"stage-030-red-science-production"',
            runner,
        )
        self.assertNotIn('"red-module-1-stock"', runner)

    def test_runner_has_no_caller_selected_starting_inventory(self):
        runner = (
            ROOT / "scripts" / "run_headless_fresh_campaign.py"
        ).read_text(encoding="utf-8")

        self.assertNotIn("STARTING_INVENTORY", runner)
        self.assertNotIn("begin_bootstrap(", runner)
        self.assertIn("bootstrap_start(", runner)
        self.assertIn("--stop-after", runner)
        self.assertIn("--planner-workers", runner)
        self.assertIn("--joined-audit", runner)
        self.assertIn("--clear-wrecks", runner)
        self.assertIn("--resume", runner)
        self.assertIn("replenishment-v3-", runner)
        self.assertIn('"construction_revision_hash"', runner)
        self.assertIn(
            "power.layout_contract.template_manifest_hash",
            runner,
        )
        self.assertIn(
            '"required_items": dict(power.required_items)',
            runner,
        )

    def test_resume_refreshes_mod_code_without_replacing_save_state(self):
        args = parse_args(["--seed", "424242"])
        with TemporaryDirectory() as temporary:
            artifact = Path(temporary) / "resume"
            scenario = fresh_scenario(args, artifact, "resume")
            scenario.saves.mkdir(parents=True)
            checkpoint = scenario.saves / "checkpoint.zip"
            checkpoint.write_bytes(b"authoritative-save")

            refresh_resume_mods(scenario)

            copied_mod = scenario.mods / "factorio-companion_2.0.0"
            for source in sorted(PRODUCTION_MOD_ROOT.rglob("*.lua")):
                copied = copied_mod / source.relative_to(PRODUCTION_MOD_ROOT)
                self.assertEqual(
                    copied.read_text(encoding="utf-8"),
                    source.read_text(encoding="utf-8"),
                )
            self.assertEqual(
                checkpoint.read_bytes(),
                b"authoritative-save",
            )

            working = resume_working_copy(
                scenario,
                checkpoint,
                "resume-test",
            )
            working.write_bytes(b"mutated-working-save")

            self.assertNotEqual(working, checkpoint)
            self.assertEqual(
                checkpoint.read_bytes(),
                b"authoritative-save",
            )

    def test_runner_fails_fast_for_a_legacy_companion_save(self):
        runner = Path("factorio_companion/headless/harness.py").read_text(
            encoding="utf-8"
        )

        self.assertIn('"requires a fresh save" in last_error.lower()', runner)

    def test_power_gate_requires_both_engines_on_one_powered_network(self):
        class Bridge:
            def site_context(self, *_args, **_kwargs):
                return {
                    "power_producers": [
                        {
                            "name": "steam-engine",
                            "electric_network_id": 9,
                        },
                        {
                            "name": "steam-engine",
                            "electric_network_id": 9,
                        },
                    ]
                }

            def observe(self, *_args, **_kwargs):
                return SimpleNamespace(
                    data={
                        "machine_status": {
                            "no_power": 0,
                            "low_power": 0,
                        },
                        "power": {
                            "satisfaction": 1,
                            "generated_watts": 900_000,
                        },
                    }
                )

        evidence = assert_power_gate(
            Bridge(),
            SimpleNamespace(center=Position(0, 0)),
        )

        self.assertEqual(evidence["steam_engine_count"], 2)
        self.assertEqual(evidence["electric_network_id"], 9)
        self.assertEqual(evidence["power"]["capacity_watts"], 1_800_000)
        self.assertEqual(evidence["power"]["reserve_ratio"], 0.5)

    def test_power_gate_evidence_from_a_real_observation_can_be_saved(self):
        # Live observations are frozen all the way down; the gate copies only
        # the top level, so the progress file has to cope with the rest.
        class Bridge:
            def site_context(self, *_args, **_kwargs):
                return {
                    "power_producers": [
                        {"name": "steam-engine", "electric_network_id": 9},
                        {"name": "steam-engine", "electric_network_id": 9},
                    ]
                }

            def observe(self, *_args, **_kwargs):
                return SimpleNamespace(
                    data=freeze_json_object(
                        {
                            "machine_status": {"no_power": 0, "low_power": 0},
                            "power": {
                                "generated_watts": 900_000,
                                "networks": [{"id": 9, "sources": {"steam": 2}}],
                            },
                        }
                    )
                )

        evidence = assert_power_gate(
            Bridge(),
            SimpleNamespace(center=Position(0, 0)),
        )
        json.dumps(evidence)  # results holding it are printed with plain json
        with TemporaryDirectory() as folder:
            path = Path(folder) / "progress.json"
            write_json(path, {"power_gate": evidence})
            saved = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(
            saved["power_gate"]["power"]["networks"],
            [{"id": 9, "sources": {"steam": 2}}],
        )

    def test_power_gate_waits_for_consumers_to_stabilize_after_fueling(self):
        class Bridge:
            observations = 0

            def site_context(self, *_args, **_kwargs):
                return {
                    "power_producers": [
                        {
                            "name": "steam-engine",
                            "electric_network_id": 9,
                        },
                        {
                            "name": "steam-engine",
                            "electric_network_id": 9,
                        },
                    ]
                }

            def observe(self, *_args, **_kwargs):
                self.observations += 1
                return SimpleNamespace(
                    data={
                        "machine_status": {
                            "no_power": 5 if self.observations == 1 else 0,
                            "low_power": 0,
                        },
                        "power": {
                            "satisfaction": 1,
                            "generated_watts": 0,
                        },
                    }
                )

        bridge = Bridge()
        evidence = assert_power_gate(
            bridge,
            SimpleNamespace(center=Position(0, 0)),
            settle_timeout_seconds=1,
            poll_interval_seconds=0,
        )

        self.assertEqual(bridge.observations, 2)
        self.assertEqual(evidence["machine_status"]["no_power"], 0)

    def test_domain_supply_deficits_use_the_live_aggregate_inventory(self):
        class Bridge:
            def snapshot(self):
                return SimpleNamespace(
                    supply_chests={
                        "player": [
                            {
                                "inventory": {
                                    "iron-chest": 2,
                                    "small-electric-pole": 8,
                                }
                            },
                            {
                                "inventory": {
                                    "iron-chest": 1,
                                    "small-electric-pole": 4,
                                }
                            },
                        ]
                    }
                )

        self.assertEqual(
            supply_deficits(
                Bridge(),
                SimpleNamespace(
                    required_items={
                        "iron-chest": 5,
                        "small-electric-pole": 9,
                        "transport-belt": 20,
                    }
                ),
            ),
            {
                "iron-chest": 2,
                "transport-belt": 20,
            },
        )

    def test_bootstrap_can_prefer_a_budgeted_live_chest(self):
        capabilities = SimpleNamespace(
            entities=frozenset({"iron-chest", "wooden-chest"})
        )

        self.assertEqual(
            select_mining_chest(capabilities),
            "iron-chest",
        )
        self.assertEqual(
            select_mining_chest(
                capabilities,
                "wooden-chest",
            ),
            "wooden-chest",
        )
        self.assertEqual(
            select_mining_chest(
                capabilities,
                "steel-chest",
            ),
            "",
        )

    def test_final_result_keeps_completed_package_worker_history(self):
        class Bridge:
            @staticmethod
            def bootstrap_status(*_args):
                return SimpleNamespace(
                    id="bootstrap-1",
                    status="complete",
                    initial_inventory={"wood": 1},
                    depot={"unit_number": 9},
                    worker_ids=("worker-1", "worker-2"),
                )

            @staticmethod
            def executions():
                return [
                    SimpleNamespace(
                        mission_id="mission-1",
                        measured_rates=(
                            ("iron-plate", 60),
                            ("copper-plate", 30),
                            ("coal", 30),
                            ("stone", 15),
                        ),
                        packages=[
                            SimpleNamespace(
                                assigned_worker="",
                                worker_history=("worker-1",),
                            ),
                            SimpleNamespace(
                                assigned_worker="",
                                worker_history=("worker-2",),
                            ),
                        ],
                    )
                ]

        result = final_result(
            Bridge(),
            {
                "run_id": "run-1",
                "seed": 424242,
                "speed": 64,
                "power_gate": {
                    "power": {"reserve_ratio": 0.5},
                },
            },
            SimpleNamespace(
                status="complete",
                spec=SimpleNamespace(id="mission-1"),
                envelope=SimpleNamespace(envelope_hash="grant-hash"),
            ),
            {"bounds": {}},
            {"service_restart": True, "save_reload": True},
            "plates",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["bootstrap_status"], "complete")
        self.assertEqual(result["mission_status"], "complete")
        self.assertEqual(
            result["contributing_workers"],
            ["worker-1", "worker-2"],
        )

        class RegressedBridge(Bridge):
            @staticmethod
            def bootstrap_status(*_args):
                return SimpleNamespace(
                    id="bootstrap-1",
                    status="working",
                    initial_inventory={"wood": 1},
                    depot={"unit_number": 9},
                    worker_ids=("worker-1", "worker-2"),
                )

        regressed = final_result(
            RegressedBridge(),
            {
                "run_id": "run-1",
                "seed": 424242,
                "speed": 64,
                "power_gate": {
                    "power": {"reserve_ratio": 0.5},
                },
            },
            SimpleNamespace(
                status="complete",
                spec=SimpleNamespace(id="mission-1"),
                envelope=SimpleNamespace(envelope_hash="grant-hash"),
            ),
            {"bounds": {}},
            {"service_restart": True, "save_reload": True},
            "plates",
        )

        self.assertFalse(regressed["ok"])
        self.assertEqual(regressed["bootstrap_status"], "working")


if __name__ == "__main__":
    unittest.main()
