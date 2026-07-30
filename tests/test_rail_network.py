import unittest

from factorio_companion.copilot_models import FactoryArchitecture
from factorio_companion.rail_network import (
    RailNetworkPlanner,
    RailServiceRequest,
)


class RailNetworkTests(unittest.TestCase):
    def test_distance_threshold_and_item_train_capacity(self):
        planner = RailNetworkPlanner()
        short = RailServiceRequest(
            "short",
            "item",
            "iron-ore",
            "mine",
            "factory",
            900,
            255,
            2,
            stack_size=50,
        )
        self.assertFalse(planner.quote(short).use_rail)
        long = RailServiceRequest(
            "long",
            "item",
            "iron-ore",
            "mine",
            "factory",
            10_000,
            600,
            2,
            stack_size=50,
        )
        quote = planner.quote(long)
        self.assertTrue(quote.use_rail)
        self.assertEqual(quote.train_count, 3)
        self.assertEqual(quote.materials["locomotive"], 3)
        self.assertEqual(quote.materials["cargo-wagon"], 12)

    def test_network_enforces_separate_1_4_and_1_2_services(self):
        planner = RailNetworkPlanner()
        network = planner.build_network(
            network_id="network",
            mission_id="mission",
            force="player",
            surface="nauvis",
            architecture=FactoryArchitecture.HYBRID_RAIL,
            requests=(
                RailServiceRequest(
                    "iron",
                    "item",
                    "iron-ore",
                    "iron-mine",
                    "iron-unload",
                    1800,
                    600,
                    2,
                    stack_size=50,
                    force_rail=True,
                ),
                RailServiceRequest(
                    "oil",
                    "fluid",
                    "crude-oil",
                    "oil-field",
                    "oil-unload",
                    12_000,
                    700,
                    3,
                    force_rail=True,
                ),
            ),
        )
        planner.validate_network(network)
        services = {service.material_name: service for service in network.services}
        self.assertEqual(services["iron-ore"].wagons, 4)
        self.assertEqual(services["crude-oil"].wagons, 2)
        self.assertEqual(
            services["iron-ore"].stops[0].cargo_filter,
            "iron-ore",
        )
        self.assertEqual(
            services["crude-oil"].stops[0].cargo_filter,
            "",
        )

    def test_uranium_support_adds_inbound_acid(self):
        requests = RailNetworkPlanner().uranium_support_requests(
            mission_id="mission",
            source_id="uranium-field",
            acid_source_id="acid-loading",
            target_id="uranium-processing",
            ore_rate_per_minute=300,
            acid_rate_per_minute=1200,
            distance_tiles=800,
            round_trip_minutes=3,
            ore_stack_size=50,
        )
        self.assertEqual(
            {(value.material_kind, value.material_name) for value in requests},
            {
                ("item", "uranium-ore"),
                ("fluid", "sulfuric-acid"),
            },
        )
        self.assertTrue(all(value.force_rail for value in requests))


if __name__ == "__main__":
    unittest.main()
