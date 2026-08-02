import unittest

from factorio_companion.contracts import decode_mission, encode_mission
from factorio_companion.domain.mission import (
    Mission,
    MissionEnvelope,
    MissionSpec,
    MissionStage,
)


def mission_with_envelope(*, mission_id: str, power: float, area: float) -> Mission:
    spec = MissionSpec(
        mission_id,
        "Build a northern rail outpost",
        "Northern rail outpost",
        1,
        "player",
        constraints={
            "mission_kind": "rail_outpost",
            "completion_target": "iron-ore",
            "completion_amount": 900,
        },
    )
    envelope = MissionEnvelope(
        mission_id,
        1,
        "player",
        ("nauvis",),
        (
            {
                "id": "north",
                "surface": "nauvis",
                "area": {
                    "left_top_x": -64,
                    "left_top_y": -256,
                    "right_bottom_x": 64,
                    "right_bottom_y": -64,
                },
            },
        ),
        material_budget={"rail": 200},
        power_budget_kw=power,
        area_budget_tiles=area,
    )
    return Mission(
        spec,
        envelope,
        (
            MissionStage(
                "stage-1",
                mission_id,
                1,
                "rail_outpost",
                "Build the northern rail outpost",
            ),
        ),
    )


class MissionContractTests(unittest.TestCase):
    def test_schema_one_strategy_and_zone_round_trip(self):
        mission = mission_with_envelope(
            mission_id="mission-7",
            power=0,
            area=24_576,
        )

        wire = encode_mission(mission)
        decoded = decode_mission(wire)

        self.assertNotIn("envelope_schema", wire["envelope"])
        self.assertEqual(decoded, mission)

    def test_authoritative_consumption_expands_missing_projection_budget(self):
        mission = mission_with_envelope(mission_id="mission-8", power=5, area=5)
        wire = encode_mission(mission)
        wire["consumed_power_kw"] = 10
        wire["consumed_area_tiles"] = 20

        decoded = decode_mission(wire)

        self.assertEqual(decoded.power_budget_kw, 10)
        self.assertEqual(decoded.area_budget_tiles, 20)


if __name__ == "__main__":
    unittest.main()
