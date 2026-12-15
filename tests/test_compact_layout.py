from __future__ import annotations

import unittest

from factorio_companion.compact_layout import (
    CompactLayoutError,
    CompactLayoutSearch,
    PackBlock,
    PackFlow,
    PackPort,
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


class LayoutDeadlineTests(unittest.TestCase):
    def test_budget_defaults_and_reads_the_environment(self):
        from unittest import mock

        from factorio_companion.compact_layout import layout_deadline_seconds

        with mock.patch.dict("os.environ", {}, clear=False) as env:
            env.pop("FC_LAYOUT_DEADLINE_SECONDS", None)
            self.assertEqual(layout_deadline_seconds(), 120.0)
            env["FC_LAYOUT_DEADLINE_SECONDS"] = "30"
            self.assertEqual(layout_deadline_seconds(), 30.0)
            env["FC_LAYOUT_DEADLINE_SECONDS"] = "nonsense"
            self.assertEqual(layout_deadline_seconds(), 120.0)
            env["FC_LAYOUT_DEADLINE_SECONDS"] = "-1"
            self.assertEqual(layout_deadline_seconds(), 120.0)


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

    def test_shape_candidate_budget_covers_strategy_families(self):
        shaped = tuple(
            PackBlock(
                block.id,
                block.depth,
                block.width,
                block.height,
                rotations=(0, 1, 2, 3),
                occupied_tiles=tuple(
                    (x, y)
                    for x in range(block.width)
                    for y in range(block.height)
                ),
            )
            for block in logistic_blocks()
        )
        result = CompactLayoutSearch().search(
            shaped,
            logistic_flows(),
            width=64,
            height=64,
            seed=424242,
            planner_workers=1,
        )

        candidates = [value for value, _ in result.ranked_candidates]
        self.assertEqual({value.gap for value in candidates}, {0, 1, 2, 3})
        self.assertGreater(len({value.strategy for value in candidates}), 4)
        self.assertGreater(
            len(
                {
                    tuple(item.rotation for item in value.placements)
                    for value in candidates
                }
            ),
            4,
        )

    def test_port_geometry_rejects_a_boxed_connection(self):
        source = PackBlock(
            "source",
            0,
            3,
            3,
            rotations=(0,),
            occupied_tiles=tuple(
                (x, y) for x in range(3) for y in range(3)
            ),
            ports=(PackPort("out", 1, 1, 4, material_name="gear"),),
        )
        target = PackBlock(
            "target",
            1,
            3,
            3,
            rotations=(0,),
            occupied_tiles=tuple(
                (x, y) for x in range(3) for y in range(3)
            ),
            ports=(PackPort("in", 1, 1, 12, material_name="gear"),),
        )

        with self.assertRaisesRegex(
            CompactLayoutError,
            "port cannot escape",
        ):
            CompactLayoutSearch(maximum_candidates=8).search(
                (source, target),
                (PackFlow("flow", "source", "target", 60, "out", "in"),),
                width=12,
                height=12,
                seed=1,
                planner_workers=1,
            )

    def test_port_geometry_requires_clearance_in_its_facing_direction(self):
        target = PackBlock(
            "target",
            1,
            3,
            3,
            rotations=(0,),
            occupied_tiles=((0, 1), (1, 1), (2, 1), (1, 0)),
            ports=(PackPort("in", 1, 1, 0, material_name="gear"),),
        )

        with self.assertRaisesRegex(
            CompactLayoutError,
            "target port cannot escape",
        ):
            CompactLayoutSearch(maximum_candidates=8).search(
                (target,),
                (PackFlow("flow", "", "target", 60, "", "in"),),
                width=8,
                height=8,
                seed=1,
                planner_workers=1,
            )

    def test_reserved_route_tile_is_not_treated_as_a_port_obstruction(self):
        target = PackBlock(
            "target",
            1,
            3,
            3,
            rotations=(0,),
            occupied_tiles=((0, 1), (1, 1), (2, 1), (1, 0)),
            ports=(PackPort("in", 1, 1, 0, material_name="gear"),),
            route_tiles=((1, 0),),
        )

        result = CompactLayoutSearch(maximum_candidates=8).search(
            (target,),
            (PackFlow("flow", "", "target", 60, "", "in"),),
            width=8,
            height=8,
            seed=1,
            planner_workers=1,
        )

        self.assertTrue(result.evaluation.valid)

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
