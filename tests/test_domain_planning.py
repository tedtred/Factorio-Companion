import unittest
from dataclasses import replace

from factorio_companion.domain.actions import BuildEntity, MaterialAmount, Point
from factorio_companion.domain.planning import (
    PlanRevision,
    VerificationContract,
    VerificationTarget,
    WorkPackageContract,
)


def make_plan(*, dependencies=()):
    actions = (
        BuildEntity(
            id="build-1",
            idempotency_key="plan-1:build-1",
            entity="transport-belt",
            item="transport-belt",
            position=Point(0.5, 0.5),
            direction=2,
        ),
        BuildEntity(
            id="build-2",
            idempotency_key="plan-1:build-2",
            depends_on=dependencies,
            entity="wooden-chest",
            item="wooden-chest",
            position=Point(1.5, 0.5),
            direction=0,
        ),
    )
    return PlanRevision(
        plan_id="plan-1",
        revision=1,
        title="Build a buffer",
        owner_player=1,
        force="player",
        surface="nauvis",
        capability_fingerprint="cap-1",
        actions=actions,
        packages=(
            WorkPackageContract(
                "package-1",
                tuple(action.id for action in actions),
                (MaterialAmount("transport-belt", 1),),
            ),
        ),
        material_manifest=(MaterialAmount("transport-belt", 1),),
        verification=VerificationContract((VerificationTarget("iron-plate", 60, 54),)),
        planner_version="test-v1",
    )


class PlanRevisionTests(unittest.TestCase):
    def test_hash_is_stable_and_covers_material_changes(self):
        first = make_plan(dependencies=("build-1",))
        second = make_plan(dependencies=("build-1",))

        self.assertEqual(first.revision_hash, second.revision_hash)
        changed = replace(
            first,
            material_manifest=(MaterialAmount("transport-belt", 2),),
            revision_hash="",
        )
        self.assertNotEqual(first.revision_hash, changed.revision_hash)

    def test_dependency_cycles_and_incomplete_packages_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "cycle"):
            plan = make_plan(dependencies=("build-1",))
            replace(
                plan,
                actions=(
                    replace(plan.actions[0], depends_on=("build-2",)),
                    plan.actions[1],
                ),
                revision_hash="",
            )

        plan = make_plan()
        with self.assertRaisesRegex(ValueError, "cover every"):
            replace(
                plan,
                packages=(WorkPackageContract("package-1", ("build-1",)),),
                revision_hash="",
            )
