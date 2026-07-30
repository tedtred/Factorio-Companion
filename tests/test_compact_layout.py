from __future__ import annotations

import unittest

from factorio_companion.compact_layout import (
    CompactLayoutError,
    CompactLayoutSearch,
    PackBlock,
    PackFlow,
)


def logistic_blocks() -> tuple[PackBlock, ...]:
    return (
        PackBlock("gear", 0, 10, 8),
        PackBlock("cable", 0, 10, 8),
        PackBlock("circuits", 1, 10, 9),
        PackBlock("belts", 1, 10, 9),
        PackBlock("inserter", 2, 10, 9),
        PackBlock("science", 3, 32, 20),
    )


def logistic_flows() -> tuple[PackFlow, ...]:
    return (
        PackFlow("gear-to-belts", "gear", "belts", 90),
        PackFlow("cable-to-circuits", "cable", "circuits", 180),
        PackFlow("gear-to-inserter", "gear", "inserter", 30),
        PackFlow(
            "circuits-to-inserter",
            "circuits",
            "inserter",
            60,
        ),
        PackFlow("belts-to-science", "belts", "science", 60),
        PackFlow(
            "inserter-to-science",
            "inserter",
            "science",
            60,
        ),
    )


class CompactLayoutSearchTests(unittest.TestCase):
    def test_red_slice_fits_one_32_tile_cell(self):
        result = CompactLayoutSearch().search(
            (
                PackBlock("gear", 0, 10, 8),
                PackBlock("science", 1, 32, 20),
            ),
            (PackFlow("gear-flow", "gear", "science", 60),),
            width=32,
            height=32,
            seed=424242,
            planner_workers=1,
        )

        self.assertLessEqual(result.evaluation.width, 32)
        self.assertLessEqual(result.evaluation.height, 32)
        self.assertLessEqual(result.evaluated_candidates, 256)

    def test_logistic_slice_fits_one_64_tile_district(self):
        result = CompactLayoutSearch().search(
            logistic_blocks(),
            logistic_flows(),
            width=64,
            height=64,
            seed=424242,
            planner_workers=1,
        )

        self.assertLessEqual(result.evaluation.width, 64)
        self.assertLessEqual(result.evaluation.height, 64)
        self.assertLess(result.elapsed_seconds, 10)

    def test_serial_and_four_process_search_are_byte_identical(self):
        serial = CompactLayoutSearch().search(
            logistic_blocks(),
            logistic_flows(),
            width=64,
            height=64,
            seed=8675309,
            planner_workers=1,
        )
        parallel = CompactLayoutSearch().search(
            logistic_blocks(),
            logistic_flows(),
            width=64,
            height=64,
            seed=8675309,
            planner_workers=4,
        )

        self.assertEqual(
            serial.candidate.fingerprint,
            parallel.candidate.fingerprint,
        )
        self.assertEqual(
            serial.evaluation.ordering_key,
            parallel.evaluation.ordering_key,
        )
        self.assertEqual(
            serial.candidate.placements,
            parallel.candidate.placements,
        )

    def test_unknown_flow_block_and_impossible_bounds_are_rejected(self):
        with self.assertRaisesRegex(
            CompactLayoutError,
            "unknown blocks",
        ):
            CompactLayoutSearch().search(
                (PackBlock("one", 0, 4, 4),),
                (PackFlow("bad", "one", "missing", 1),),
                width=32,
                height=32,
                seed=1,
                planner_workers=1,
            )
        with self.assertRaisesRegex(
            CompactLayoutError,
            "no compact packing",
        ):
            CompactLayoutSearch().search(
                (PackBlock("large", 0, 40, 40),),
                (),
                width=32,
                height=32,
                seed=1,
                planner_workers=1,
            )


if __name__ == "__main__":
    unittest.main()
