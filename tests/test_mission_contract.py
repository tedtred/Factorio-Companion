import unittest

from factorio_companion.contracts import decode_mission, encode_mission
from factorio_companion.domain.actions import MaterialAmount
from factorio_companion.domain.mission import Mission, MissionStage, MissionZone


class MissionContractTests(unittest.TestCase):
    def test_schema_one_strategy_and_zone_round_trip(self):
        mission = Mission(
            id="mission-7",
            objective="Build a northern rail outpost",
            owner_player=1,
            force="player",
            envelope_hash="envelope-7",
            material_budget=(MaterialAmount("rail", 200),),
            stages=(MissionStage("stage-1", "rail_outpost"),),
            zones=(MissionZone("north", "nauvis", -64, -256, 64, -64),),
            area_budget_tiles=24_576,
            kind="rail_outpost",
            architecture="hybrid-rail",
            completion_target="iron-ore",
            completion_amount=900,
        )

        wire = encode_mission(mission)
        decoded = decode_mission(wire)

        self.assertEqual(wire["envelope"]["envelope_schema"], 1)
        self.assertEqual(decoded, mission)

    def test_authoritative_consumption_expands_missing_projection_budget(self):
        mission = Mission(
            id="mission-8",
            objective="Continue a recovered mission",
            owner_player=1,
            force="player",
            envelope_hash="envelope-8",
            material_budget=(),
            stages=(MissionStage("stage-1", "verify"),),
            power_budget_kw=5,
            area_budget_tiles=5,
        )
        wire = encode_mission(mission)
        wire["consumed_power_kw"] = 10
        wire["consumed_area_tiles"] = 20

        decoded = decode_mission(wire)

        self.assertEqual(decoded.power_budget_kw, 10)
        self.assertEqual(decoded.area_budget_tiles, 20)


if __name__ == "__main__":
    unittest.main()
