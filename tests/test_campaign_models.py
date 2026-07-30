import unittest
from dataclasses import replace

from factorio_companion.copilot_models import (
    FactoryArchitecture,
    MissionEnvelope,
    RiskLevel,
)


def envelope(schema: int) -> MissionEnvelope:
    return MissionEnvelope(
        "mission",
        1,
        "player",
        ("nauvis",),
        (
            {
                "id": "zone",
                "surface": "nauvis",
                "left_top_x": -32,
                "left_top_y": -32,
                "right_bottom_x": 32,
                "right_bottom_y": 32,
            },
        ),
        max_risk=RiskLevel.MEDIUM,
        material_budget={"rail": 100},
        power_budget_kw=1000,
        area_budget_tiles=4096,
        envelope_schema=schema,
        catalog_profile_hash="catalog-hash",
        architecture=FactoryArchitecture.HYBRID_RAIL,
        module_template_versions={"module-production-32-v1": 1},
        rail_standard="rhd-v1",
        research_closure_hash="research-hash",
        stock_targets_hash="stock-hash",
    )


class CampaignModelTests(unittest.TestCase):
    def test_schema_one_hash_remains_byte_compatible_with_new_defaults(self):
        original = envelope(1)
        changed_campaign_fields = replace(
            original,
            catalog_profile_hash="different",
            architecture=FactoryArchitecture.MAIN_BUS,
            module_template_versions={"different": 99},
            rail_standard="different",
            research_closure_hash="different",
            stock_targets_hash="different",
        )
        self.assertEqual(
            original.envelope_hash,
            changed_campaign_fields.envelope_hash,
        )
        self.assertNotIn(
            "catalog_profile_hash",
            original._canonical_dict(),
        )

    def test_schema_two_hash_binds_every_campaign_contract(self):
        original = envelope(2)
        mutations = (
            replace(original, catalog_profile_hash="different"),
            replace(original, architecture=FactoryArchitecture.MAIN_BUS),
            replace(
                original,
                module_template_versions={"module-production-32-v1": 2},
            ),
            replace(original, rail_standard="different"),
            replace(original, research_closure_hash="different"),
            replace(original, stock_targets_hash="different"),
        )
        self.assertTrue(
            all(
                value.envelope_hash != original.envelope_hash
                for value in mutations
            )
        )


if __name__ == "__main__":
    unittest.main()
