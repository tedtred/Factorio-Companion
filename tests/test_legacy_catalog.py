import unittest
from dataclasses import replace

from factorio_companion.copilot_models import TechnologySpec
from factorio_companion.legacy_catalog import LegacyCatalog


class LegacyCatalogTests(unittest.TestCase):
    def setUp(self):
        self.catalog = LegacyCatalog.load()

    def test_checked_manifest_is_complete_and_self_hashing(self):
        profile = self.catalog.profile
        self.assertEqual(profile.declared_hash, profile.manifest_hash)
        self.assertEqual(len(profile.entries), 190)
        self.assertEqual(len(profile.finite_technologies), 183)
        self.assertEqual(len(profile.legacy_technologies), 183)
        self.assertEqual(
            len({entry.legacy_name for entry in profile.entries}),
            len(profile.entries),
        )

    def test_catalog_splits_military_into_a_separate_grant(self):
        civilian = self.catalog.targets(include_military=False)
        all_targets = self.catalog.targets(include_military=True)
        military = [
            target
            for target in all_targets
            if target.permission_class == "military"
        ]
        self.assertEqual(len(civilian), 151)
        self.assertEqual(len(military), 39)
        self.assertEqual(len(civilian) + len(military), 190)

    def test_pistol_is_an_explicit_runtime_replacement(self):
        entry = self.catalog.entries["pistol"]
        self.assertEqual(entry.current_name, "submachine-gun")
        self.assertEqual(entry.mapping_kind, "replaced")
        self.assertEqual(entry.behavior_check, "legacy-handgun-stock")

    def test_exact_legacy_science_bill_uses_1_0_costs(self):
        bill = self.catalog.legacy_science_bill(
            (),
            include_military=True,
        )
        self.assertEqual(bill["automation-science-pack"], 54_715)
        self.assertEqual(bill["logistic-science-pack"], 54_180)
        self.assertEqual(bill["military-science-pack"], 27_920)
        self.assertNotIn("space-science-pack", bill)
        self.assertEqual(
            self.catalog.required_legacy_launches(
                (),
                include_military=True,
            ),
            1,
        )

    def test_researched_runtime_mapping_removes_legacy_cost(self):
        source = self.catalog.profile.legacy_technologies[0]
        mapping = next(
            value
            for value in self.catalog.profile.technology_mappings
            if value.legacy_name == source.name
        )
        runtime = TechnologySpec(
            mapping.current_name,
            True,
            True,
        )
        full = self.catalog.legacy_science_bill(
            (),
            include_military=True,
        )
        reduced = self.catalog.legacy_science_bill(
            (runtime,),
            include_military=True,
        )
        for science, amount in source.science_ingredients.items():
            self.assertEqual(
                reduced.get(science, 0),
                full.get(science, 0) - source.unit_count * amount,
            )

    def test_batch_ids_bind_the_legacy_target_not_only_runtime_item(self):
        ledger = self.catalog.initialize_ledger(
            "catalog-mission",
            include_military=True,
        )
        pistol_target = next(
            target
            for target in ledger.targets
            if target.catalog_id == "pistol"
        )
        reduced = replace(
            ledger,
            completed_items=tuple(
                target.catalog_id or target.item
                for target in ledger.targets
                if target is not pistol_target
            ),
        )
        batch = self.catalog.pending_batches(reduced, limit=1)[0]
        self.assertEqual(batch.catalog_id, "pistol")
        self.assertEqual(batch.item, "submachine-gun")


if __name__ == "__main__":
    unittest.main()
