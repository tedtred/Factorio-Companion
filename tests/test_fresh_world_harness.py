import argparse
import json
import unittest
from pathlib import Path

from scripts.run_headless_60spm import FRESH_TEST_MARKER_MOD
from scripts.run_headless_fresh_campaign import (
    STARTING_INVENTORY,
    fresh_scenario,
)


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
HELPER_CONTROL = (
    ROOT
    / "mods"
    / "factorio-companion-test-helper_1.0.0"
    / "control.lua"
).read_text(encoding="utf-8")
CONTROL = (
    ROOT / "mods" / "factorio-companion_1.0.0" / "control.lua"
).read_text(encoding="utf-8")


class FreshWorldHarnessTests(unittest.TestCase):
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
            CONTROL,
        )

    def test_scenario_selects_fresh_configs_and_fixed_seed(self):
        args = argparse.Namespace(
            artifact_dir=Path("artifacts/test-fresh-config"),
            image="factorio:test",
            rcon_port=27042,
            keep_container=False,
            watch=False,
            open_client=False,
            seed=8675309,
        )
        scenario = fresh_scenario(args)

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

    def test_scenario_can_use_factorio_default_map_settings(self):
        args = argparse.Namespace(
            artifact_dir=Path("artifacts/test-fresh-default-map"),
            image="factorio:test",
            rcon_port=27042,
            keep_container=False,
            watch=True,
            open_client=False,
            seed=8675310,
            default_map_settings=True,
        )

        scenario = fresh_scenario(args)

        self.assertEqual(scenario.map_gen_settings_name, "")
        self.assertEqual(scenario.map_gen_seed, 8675310)
        self.assertEqual(scenario.extra_mods, (FRESH_TEST_MARKER_MOD,))
        self.assertEqual(
            STARTING_INVENTORY,
            {
                "burner-mining-drill": 1,
                "firearm-magazine": 10,
                "iron-plate": 8,
                "pistol": 1,
                "stone-furnace": 1,
                "wood": 1,
            },
        )


if __name__ == "__main__":
    unittest.main()
