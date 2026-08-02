import unittest

from factorio_companion.contracts import ActionCodecError, decode_action, encode_action
from factorio_companion.domain.actions import (
    BuildEntity,
    ConfigureTrain,
    FuelTrain,
    GatherResource,
    HandCraft,
    LaunchRocket,
    MaterialAmount,
    MineEntity,
    MoveTo,
    Point,
    RegisterFluid,
    RegisterInput,
    RegisterSupply,
    SetDirection,
    SetRecipe,
    SetStationName,
    SurveySector,
    TransferInventory,
)


class TypedActionCodecTests(unittest.TestCase):
    def test_every_action_round_trips_through_protocol_v2(self):
        common = {"id": "action-1", "idempotency_key": "revision:action-1"}
        actions = (
            BuildEntity(
                **common,
                entity="assembling-machine-2",
                item="assembling-machine-2",
                position=Point(1.5, 2.5),
                direction=4,
                recipe="electronic-circuit",
                block_id="circuits",
            ),
            SetRecipe(
                **common,
                entity="assembling-machine-2",
                position=Point(1.5, 2.5),
                recipe="electronic-circuit",
            ),
            SetDirection(
                **common,
                entity="inserter",
                position=Point(2.5, 2.5),
                direction=2,
            ),
            MoveTo(**common, position=Point(10, 20)),
            SurveySector(
                **common,
                surface="nauvis",
                center=Point(0, 0),
                radius=96,
            ),
            GatherResource(
                **common,
                surface="nauvis",
                resource="iron-ore",
                position=Point(5, 5),
                amount=20,
            ),
            MineEntity(
                **common,
                surface="nauvis",
                entity="rock-huge",
                position=Point(6, 6),
            ),
            HandCraft(**common, recipe="burner-mining-drill", count=2),
            TransferInventory(
                **common,
                source="worker-1",
                destination="depot-1",
                items=(MaterialAmount("iron-plate", 10),),
            ),
            RegisterInput(
                **common,
                endpoint_id="input-1",
                item="iron-plate",
                rate_per_minute=120,
                entity_unit_number=42,
            ),
            RegisterFluid(
                **common,
                endpoint_id="fluid-1",
                fluid="lubricant",
                rate_per_minute=300,
                entity_unit_number=43,
                fluidbox_index=1,
            ),
            RegisterSupply(
                **common,
                depot_id="depot-1",
                entity_unit_number=44,
            ),
            SetStationName(
                **common,
                position=Point(30, 30),
                station_name="Iron Load",
            ),
            FuelTrain(
                **common,
                train_id="train-1",
                fuel=MaterialAmount("coal", 50),
            ),
            ConfigureTrain(
                **common,
                train_id="train-1",
                stations=("Iron Load", "Iron Unload"),
                cargo_item="iron-ore",
            ),
            LaunchRocket(**common, silo_position=Point(100, 100)),
        )

        for action in actions:
            with self.subTest(kind=action.kind.value):
                self.assertEqual(decode_action(encode_action(action)), action)

    def test_missing_required_payload_field_is_rejected(self):
        with self.assertRaisesRegex(ActionCodecError, "missing: direction"):
            decode_action(
                {
                    "id": "action-1",
                    "type": "build",
                    "idempotency_key": "revision:action-1",
                    "payload": {
                        "entity": "transport-belt",
                        "item": "transport-belt",
                        "position": {"x": 0, "y": 0},
                    },
                }
            )

    def test_action_cannot_depend_on_itself(self):
        with self.assertRaisesRegex(ValueError, "depend on itself"):
            MoveTo(
                id="action-1",
                idempotency_key="revision:action-1",
                depends_on=("action-1",),
                position=Point(0, 0),
            )
