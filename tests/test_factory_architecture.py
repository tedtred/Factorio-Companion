import unittest

from factorio_companion.copilot_models import (
    FactoryArchitecture,
    TopologyBlock,
    TopologyFlow,
)
from factorio_companion.factory_architecture import (
    CELL_SIZE,
    FactoryArchitecturePlanner,
    default_module_templates,
)


ZONE = {
    "id": "campaign",
    "left_top_x": -1024,
    "left_top_y": -2048,
    "right_bottom_x": 1024,
    "right_bottom_y": 1024,
}


class FactoryArchitectureTests(unittest.TestCase):
    def test_templates_are_versioned_32_tile_cells(self):
        templates = default_module_templates()
        self.assertEqual(len(templates), 8)
        self.assertTrue(
            all(
                template.width == CELL_SIZE
                and template.height == CELL_SIZE
                and template.version == 1
                for template in templates
            )
        )
        self.assertEqual(
            set(FactoryArchitecturePlanner().template_versions),
            {template.id for template in templates},
        )

    def test_auto_rejects_over_capacity_bus_and_selects_hybrid(self):
        blocks = tuple(
            TopologyBlock(
                f"block-{index:02d}",
                "generic-production",
                f"Produce material {index}",
                zone_id="campaign",
            )
            for index in range(16)
        )
        flows = tuple(
            TopologyFlow(
                f"flow-{index:02d}",
                "item",
                f"item-{index:02d}",
                blocks[index].id,
                blocks[(index + 1) % len(blocks)].id,
                60,
            )
            for index in range(13)
        )
        selection = FactoryArchitecturePlanner().select(
            FactoryArchitecture.AUTO,
            blocks,
            flows,
            ZONE,
        )
        self.assertEqual(
            selection.selected,
            FactoryArchitecture.HYBRID_RAIL,
        )
        main_bus = next(
            quote
            for quote in selection.quotes
            if quote.architecture == FactoryArchitecture.MAIN_BUS
        )
        self.assertFalse(main_bus.feasible)

    def test_slot_offsets_keep_stage_modules_distinct(self):
        planner = FactoryArchitecturePlanner()
        block = TopologyBlock(
            "batch",
            "batch-mall",
            "Manufacture one catalog batch",
            zone_id="campaign",
        )
        first = planner.place_modules(
            "mission",
            "stage-a",
            FactoryArchitecture.HYBRID_RAIL,
            (block,),
            ZONE,
        )
        second = planner.place_modules(
            "mission",
            "stage-b",
            FactoryArchitecture.HYBRID_RAIL,
            (block,),
            ZONE,
            slot_offset=1,
        )
        self.assertNotEqual(first[0].position, second[0].position)
        self.assertEqual(first[0].template_version, 1)
        self.assertEqual(second[0].template_version, 1)


if __name__ == "__main__":
    unittest.main()
