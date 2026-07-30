from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.bridge import FactorioBridge
from factorio_companion.state_store import CompanionStateStore
from scripts.run_headless_60spm import (
    FRESH_TEST_MARKER_MOD,
    HeadlessScenario,
)
from scripts.run_headless_legacy_campaign import open_factorio_client


GAME_PORT = 34197
STARTING_INVENTORY = {
    "burner-mining-drill": 1,
    "firearm-magazine": 10,
    "iron-plate": 8,
    "pistol": 1,
    "stone-furnace": 1,
    "wood": 1,
}
STARTING_RESOURCES = {
    "coal",
    "copper-ore",
    "iron-ore",
    "stone",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Create and certify an unmodified Base 2.0 fresh-world "
            "Factorio Companion bootstrap."
        )
    )
    parser.add_argument(
        "--image",
        default="factoriotools/factorio:2.0.77",
    )
    parser.add_argument("--seed", type=int, default=424242)
    parser.add_argument("--rcon-port", type=int, default=27042)
    parser.add_argument(
        "--artifact-dir",
        type=Path,
        default=Path("artifacts/headless-fresh-campaign"),
    )
    parser.add_argument(
        "--speed",
        type=int,
        choices=(1, 4, 10, 64),
        default=4,
    )
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--open-client", action="store_true")
    parser.add_argument("--keep-container", action="store_true")
    parser.add_argument(
        "--default-map-settings",
        action="store_true",
        help=(
            "Use Factorio's default map generation, including normal enemy "
            "bases, instead of the enemy-free fresh-world CI preset."
        ),
    )
    return parser.parse_args()


def fresh_scenario(args: argparse.Namespace) -> HeadlessScenario:
    artifact_dir = args.artifact_dir
    if not artifact_dir.is_absolute():
        artifact_dir = ROOT / artifact_dir
    watch = bool(args.watch or args.open_client)
    return HeadlessScenario(
        args.image,
        args.rcon_port,
        artifact_dir.resolve(),
        args.keep_container,
        game_port=GAME_PORT if watch else None,
        mod_list_name="mod-list-fresh-base.json",
        server_settings_name=(
            "server-settings-watch.json"
            if watch
            else "server-settings.json"
        ),
        container_label="fresh-campaign",
        extra_mods=(FRESH_TEST_MARKER_MOD,),
        map_gen_settings_name=(
            ""
            if getattr(args, "default_map_settings", False)
            else "map-gen-settings-fresh.json"
        ),
        map_gen_seed=args.seed,
    )


def assert_pristine_world(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    seed: int,
    *,
    enemy_bases_expected: bool = False,
) -> dict[str, Any]:
    profile = bridge.world_profile("nauvis", "player")
    if profile.seed != seed:
        raise AssertionError(
            f"fresh-world seed mismatch: expected {seed}, got {profile.seed}"
        )
    if profile.enemy_bases_enabled != enemy_bases_expected:
        raise AssertionError(
            "fresh-world enemy-base setting does not match the requested "
            f"default-map mode: expected {enemy_bases_expected}, "
            f"got {profile.enemy_bases_enabled}"
        )
    active_mods = set(profile.active_mods)
    required_mods = {
        "base",
        "factorio-companion",
        "factorio-companion-test-helper",
        "factorio-companion-fresh-test-marker",
    }
    if not required_mods.issubset(active_mods):
        raise AssertionError(
            "fresh-world mod set is incomplete: "
            f"{sorted(required_mods - active_mods)}"
        )
    forbidden_mods = {"space-age", "quality", "elevated-rails"}
    if active_mods.intersection(forbidden_mods):
        raise AssertionError(
            "fresh Base-only run loaded expansion mods: "
            f"{sorted(active_mods.intersection(forbidden_mods))}"
        )

    helper_status = scenario.remote(
        "factorio_companion_test_helper",
        "fresh_status",
        "status",
    )
    if not helper_status.get("marker_enabled"):
        raise AssertionError("fresh-world marker is not active")
    if helper_status.get("fixture_initialized"):
        raise AssertionError("legacy fixture initialization ran")
    if int(helper_status.get("refined_concrete_near_spawn", 0)) != 0:
        raise AssertionError("legacy fixture concrete was found near spawn")
    if helper_status.get("researched_technologies"):
        raise AssertionError(
            "fresh force contains pre-researched technologies: "
            f"{helper_status['researched_technologies']}"
        )

    snapshot = bridge.snapshot()
    if snapshot.tasks or snapshot.workers or snapshot.supply_chests:
        raise AssertionError(
            "fresh save already contains companion tasks, workers, or depots"
        )
    if bridge.inputs("player", "nauvis"):
        raise AssertionError("fresh save already contains item endpoints")
    if bridge.fluid_inputs("player", "nauvis"):
        raise AssertionError("fresh save already contains fluid endpoints")

    mutation = scenario.remote(
        "factorio_companion_test_helper",
        "mutate",
        {
            "action": "prepare_campaign_area",
            "surface": "nauvis",
            "force": "player",
            "left_top": {"x": -4, "y": -4},
            "right_bottom": {"x": 4, "y": 4},
        },
    )
    if mutation.get("ok") or "fresh-world mode" not in str(
        mutation.get("error", "")
    ):
        raise AssertionError(
            "fresh-world fixture mutation guard did not reject mutation"
        )
    return {
        "profile": profile,
        "helper_status": helper_status,
        "mutation_guard": mutation,
    }


def record_bootstrap(
    bridge: FactorioBridge,
    store: CompanionStateStore,
) -> dict[str, Any]:
    profile = bridge.world_profile("nauvis", "player")
    bootstrap = bridge.begin_bootstrap(
        1,
        "nauvis",
        "player",
        origin={"x": 0, "y": 0},
        initial_inventory=STARTING_INVENTORY,
        synthetic_start=True,
    )
    sector, patches = bridge.record_world_survey(
        "nauvis",
        "player",
        {"x": 0, "y": 0},
        384,
        sector_id="spawn-384",
    )
    if sector.coverage_complete or sector.status != "provisional":
        raise AssertionError(
            "headless survey without a physical worker must stay provisional"
        )
    resources = {patch.resource for patch in patches}
    missing = STARTING_RESOURCES - resources
    if missing:
        raise AssertionError(
            "normal starting resource patches were not observed: "
            f"{sorted(missing)}"
        )

    store.save_world_profile(profile)
    store.save_bootstrap_state(bootstrap)
    store.save_survey_sector(sector, profile.profile_fingerprint)
    return {
        "profile": profile,
        "bootstrap": bootstrap,
        "sector": sector,
        "patches": patches,
    }


def verify_reload(
    bridge: FactorioBridge,
    before: dict[str, Any],
) -> None:
    profile = bridge.world_profile("nauvis", "player")
    if profile.profile_fingerprint != before[
        "profile"
    ].profile_fingerprint:
        raise AssertionError("world profile changed across save reload")
    bootstrap = bridge.bootstrap_state(1, "nauvis", "player")
    if bootstrap != before["bootstrap"]:
        raise AssertionError("bootstrap state changed across save reload")
    sectors = {
        sector.id: sector
        for sector in bridge.survey_sectors(
            surface="nauvis",
            force="player",
        )
    }
    if sectors.get(before["sector"].id) != before["sector"]:
        raise AssertionError("survey sector did not survive save reload")
    patch_ids = {
        patch.id
        for patch in bridge.resource_patches(
            surface="nauvis",
            force="player",
        )
    }
    expected_patch_ids = {patch.id for patch in before["patches"]}
    if not expected_patch_ids.issubset(patch_ids):
        raise AssertionError("resource patch state did not survive save reload")


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    args = parse_args()
    scenario = fresh_scenario(args)
    store: CompanionStateStore | None = None
    bridge: FactorioBridge | None = None
    try:
        scenario.prepare()
        save = scenario.create_save("fc-fresh-campaign")
        scenario.start(save)
        watch = scenario.remote(
            "factorio_companion_test_helper",
            "watch",
            {"speed": args.speed},
        )
        if not watch.get("ok"):
            raise RuntimeError(f"spectator setup failed: {watch}")

        bridge = scenario.bridge()
        pristine = assert_pristine_world(
            scenario,
            bridge,
            args.seed,
            enemy_bases_expected=args.default_map_settings,
        )
        store = CompanionStateStore(
            scenario.artifact_dir / "fresh-campaign.sqlite3"
        )
        bootstrap = record_bootstrap(bridge, store)
        write_json(
            scenario.artifact_dir / "world-profile.json",
            bootstrap["profile"].to_dict(),
        )
        write_json(
            scenario.artifact_dir / "spawn-survey.json",
            {
                "sector": bootstrap["sector"].to_dict(),
                "resource_patches": [
                    patch.to_dict() for patch in bootstrap["patches"]
                ],
            },
        )

        bridge.close()
        bridge = None
        scenario.save_and_reload("fc-fresh-campaign-reload")
        bridge = scenario.bridge()
        verify_reload(bridge, bootstrap)
        scenario.assert_clean_logs()

        result = {
            "ok": True,
            "acceptance_scope": "fresh-world-bootstrap-contract",
            "seed": args.seed,
            "base_version": bootstrap["profile"].base_version,
            "profile_fingerprint": (
                bootstrap["profile"].profile_fingerprint
            ),
            "enemy_bases_enabled": bootstrap[
                "profile"
            ].enemy_bases_enabled,
            "fixture_initialized": False,
            "fixture_mutation_rejected": not pristine[
                "mutation_guard"
            ].get("ok", False),
            "bootstrap_id": bootstrap["bootstrap"].id,
            "survey_status": bootstrap["sector"].status,
            "observed_resources": sorted(
                {patch.resource for patch in bootstrap["patches"]}
            ),
            "save_reload_verified": True,
            "sqlite_cache_verified": (
                store.load_bootstrap_state(
                    bootstrap["bootstrap"].id
                )
                == bootstrap["bootstrap"]
            ),
            "spectator": {
                "enabled": bool(args.watch or args.open_client),
                "address": "127.0.0.1:34197",
                "speed": args.speed,
            },
        }
        write_json(scenario.artifact_dir / "result.json", result)
        print(json.dumps(result, indent=2, sort_keys=True), flush=True)

        if args.watch or args.open_client:
            print(
                "Fresh-world spectator server ready at "
                "127.0.0.1:34197. Press Ctrl+C to stop.",
                flush=True,
            )
            if args.open_client:
                open_factorio_client(scenario.mods)
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
        return 0
    finally:
        if bridge is not None:
            bridge.close()
        if store is not None:
            store.close()
        scenario.close()


if __name__ == "__main__":
    raise SystemExit(main())
