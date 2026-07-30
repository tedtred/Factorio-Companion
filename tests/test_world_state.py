import unittest

from factorio_companion.copilot_models import (
    BootstrapActionProgress,
    BootstrapInventoryLedger,
)
from factorio_companion.models import Position
from factorio_companion.world_state import (
    BootstrapState,
    ResourcePatch,
    SurveySector,
    WorldProfile,
)


class WorldStateTests(unittest.TestCase):
    def test_profile_fingerprint_ignores_observation_tick(self):
        common = {
            "surface": "nauvis",
            "force": "player",
            "seed": 424242,
            "game_version": "2.0.77",
            "base_version": "2.0.77",
            "enemy_bases_enabled": False,
            "peaceful_mode": False,
            "autoplace_controls": {
                "iron-ore": {
                    "frequency": 1,
                    "size": 1,
                    "richness": 1,
                }
            },
            "active_mods": {"base": "2.0.77"},
        }
        early = WorldProfile.from_dict({**common, "tick": 10})
        late = WorldProfile.from_dict({**common, "tick": 500})

        self.assertEqual(
            early.profile_fingerprint,
            late.profile_fingerprint,
        )
        self.assertEqual(
            early.profile_fingerprint,
            early.computed_fingerprint,
        )

    def test_authoritative_world_objects_round_trip(self):
        patch = ResourcePatch(
            "patch-1",
            "iron-ore",
            "nauvis",
            "player",
            Position(20, -10),
            {
                "left_top_x": 10,
                "left_top_y": -20,
                "right_bottom_x": 30,
                "right_bottom_y": 0,
            },
            50000,
            64,
            100,
            200,
            ("sector-1",),
        )
        sector = SurveySector(
            "sector-1",
            "nauvis",
            "player",
            Position(0, 0),
            96,
            {
                "left_top_x": -96,
                "left_top_y": -96,
                "right_bottom_x": 96,
                "right_bottom_y": 96,
            },
            (patch.id,),
            200,
            "worker-1",
            water_found=True,
        )
        bootstrap = BootstrapState(
            "bootstrap-1",
            1,
            "player",
            "nauvis",
            Position(0, 0),
            "world-1",
            initial_inventory={"stone-furnace": 1},
            worker_ids=("worker-1",),
            clear_wrecks=True,
            mode="headless-marker",
            mission_id="mission-1",
            mission_envelope_hash="envelope-1",
            active_plan_id="plan-1",
            inventory_manifest_hash="inventory-1",
            inventory_ledger=BootstrapInventoryLedger(
                initial={"stone-furnace": 1},
                current={"iron-plate": 2},
                produced={"iron-plate": 2},
                consumed={"stone-furnace": 1},
                reserved={"iron-plate": 1},
            ),
            survey_queue=(
                {"id": "sector-2", "status": "pending"},
            ),
            phase_checkpoints={"survey": 200},
            action_progress=(
                BootstrapActionProgress(
                    "mine-1",
                    "mine_entity",
                    "working",
                    expected_amount=5,
                    completed_amount=2,
                    started_tick=210,
                    updated_tick=220,
                    details={"entity_unit_number": 99},
                ),
            ),
            measured_rates={"iron-plate": 54.0},
            checkpoint={
                "phase": "starter",
                "completed_action_count": 3,
            },
            worker_state={
                "id": "worker-1",
                "position": {"x": 1, "y": 2},
            },
            depot={"unit_number": 44, "registered": True},
            verification_state={"status": "warming"},
        )

        self.assertEqual(
            ResourcePatch.from_dict(patch.to_dict()),
            patch,
        )
        self.assertEqual(
            SurveySector.from_dict(sector.to_dict()),
            sector,
        )
        self.assertEqual(
            BootstrapState.from_dict(bootstrap.to_dict()),
            bootstrap,
        )


if __name__ == "__main__":
    unittest.main()
