import unittest

from factorio_companion.domain.execution import (
    ExecutionPhase,
    ExecutionState,
    PackageProgress,
    PackageStatus,
)


class ExecutionAggregateTests(unittest.TestCase):
    def execution(self):
        return ExecutionState(
            id="execution-1",
            plan_id="plan-1",
            revision_hash="abc123",
            owner_player=1,
            force="player",
            surface="nauvis",
            packages=(
                PackageProgress("package-1", ("action-1",)),
                PackageProgress("package-2", ("action-2",)),
            ),
        )

    def test_execution_follows_authoritative_lifecycle(self):
        inspected = self.execution().inspected()
        reserved = inspected.reserved("reservation-1")
        first = reserved.package_updated(
            PackageProgress(
                "package-1",
                ("action-1",),
                ("action-1",),
                PackageStatus.COMPLETE,
                "worker-1",
            )
        )
        second = first.package_updated(
            PackageProgress(
                "package-2",
                ("action-2",),
                ("action-2",),
                PackageStatus.COMPLETE,
                "worker-2",
            )
        )

        self.assertEqual(second.phase, ExecutionPhase.VERIFY)
        self.assertEqual(second.verified().phase, ExecutionPhase.COMPLETE)

    def test_package_progress_cannot_regress_or_change_actions(self):
        executing = self.execution().inspected().reserved("reservation-1")
        progressed = executing.package_updated(
            PackageProgress(
                "package-1",
                ("action-1",),
                ("action-1",),
                PackageStatus.COMPLETE,
            )
        )

        with self.assertRaisesRegex(ValueError, "cannot regress"):
            progressed.package_updated(
                PackageProgress("package-1", ("action-1",))
            )
        with self.assertRaisesRegex(ValueError, "immutable"):
            executing.package_updated(
                PackageProgress("package-1", ("different",))
            )

    def test_cancellation_marks_unfinished_packages(self):
        cancelled = self.execution().inspected().cancelled()

        self.assertEqual(cancelled.phase, ExecutionPhase.CANCELLED)
        self.assertTrue(
            all(
                package.status == PackageStatus.CANCELLED
                for package in cancelled.packages
            )
        )
