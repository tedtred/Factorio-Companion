import unittest

from factorio_companion.capabilities.fluid_chemistry import shared_fluid_supply


class SharedFluidSupplyTests(unittest.TestCase):
    """Factorio 2.1 splits a scarce fluid in proportion to what consumers can pull."""

    def test_single_consumer_needs_only_its_demand(self) -> None:
        self.assertEqual(shared_fluid_supply([(1800, 2400)]), 1800)

    def test_oversized_consumer_raises_the_shared_supply(self) -> None:
        # Plastic needs 1800 of a 2400 pull; one sulfur plant needs 450 of 1800.
        # Plastic only gets its share once supply reaches 0.75 of the total pull.
        self.assertEqual(shared_fluid_supply([(1800, 2400), (450, 1800)]), 3150)

    def test_never_below_total_demand(self) -> None:
        self.assertEqual(shared_fluid_supply([(100, 100), (200, 200)]), 300)

    def test_idle_consumers_are_ignored(self) -> None:
        self.assertEqual(shared_fluid_supply([(0, 500), (120, 240)]), 120)
        self.assertEqual(shared_fluid_supply([]), 0)


if __name__ == "__main__":
    unittest.main()
