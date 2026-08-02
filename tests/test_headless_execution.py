from __future__ import annotations

import unittest

from factorio_companion.headless.execution import reload_action_checkpoint


class HeadlessExecutionTests(unittest.TestCase):
    def test_reload_checkpoint_uses_configured_progress_for_large_package(self) -> None:
        self.assertEqual(reload_action_checkpoint(100, 35), 35)

    def test_reload_checkpoint_uses_midpoint_for_compact_package(self) -> None:
        self.assertEqual(reload_action_checkpoint(26, 35), 13)

    def test_reload_checkpoint_remains_reachable_for_single_action(self) -> None:
        self.assertEqual(reload_action_checkpoint(1, 35), 1)

    def test_reload_checkpoint_rejects_invalid_counts(self) -> None:
        with self.assertRaisesRegex(ValueError, "at least one action"):
            reload_action_checkpoint(0, 35)
        with self.assertRaisesRegex(ValueError, "must be positive"):
            reload_action_checkpoint(10, 0)


if __name__ == "__main__":
    unittest.main()
