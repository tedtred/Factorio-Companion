import unittest

from factorio_companion.domain.orders import choose_skill


class OrderRuleTests(unittest.TestCase):
    def test_choose_skill_maps_factory_goals(self):
        self.assertEqual(choose_skill("please fix power"), "fix_power")
        self.assertEqual(
            choose_skill("get green science running"),
            "start_green_science",
        )
        self.assertEqual(
            choose_skill("start blue science"),
            "progress_to_blue_science",
        )


if __name__ == "__main__":
    unittest.main()
