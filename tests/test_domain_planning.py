import unittest
from dataclasses import replace

from factorio_companion.domain.gameplay import GoalSpec
from factorio_companion.domain.planning import (
    PlanAction,
    PlanRevision,
    VerificationSpec,
    VerificationTarget,
    WorkPackage,
)
from factorio_companion.models import Position


def make_plan(*, dependencies=()):
    actions = (
        PlanAction(
            "build-1",
            "build",
            "Build a transport belt.",
            {
                "entity": "transport-belt",
                "item": "transport-belt",
                "position": {"x": 0.5, "y": 0.5},
                "direction": 2,
            },
            idempotency_key="plan-1:build-1",
        ),
        PlanAction(
            "build-2",
            "build",
            "Build a wooden chest.",
            {
                "entity": "wooden-chest",
                "item": "wooden-chest",
                "position": {"x": 1.5, "y": 0.5},
                "direction": 0,
            },
            depends_on=dependencies,
            idempotency_key="plan-1:build-2",
        ),
    )
    return PlanRevision(
        plan_id="plan-1",
        revision=1,
        goal=GoalSpec(
            "goal-1",
            "Build a buffer",
            "Build a buffer",
            1,
            "player",
            "nauvis",
        ),
        title="Build a buffer",
        summary="Build a small belt-fed buffer.",
        actions=actions,
        work_packages=(
            WorkPackage(
                "package-1",
                tuple(action.id for action in actions),
                {"transport-belt": 1},
                (tuple(action.id for action in actions),),
            ),
        ),
        required_items={"transport-belt": 1},
        verification=VerificationSpec(
            "iron-plate",
            60,
            54,
            targets=(VerificationTarget("iron-plate", 60, 54, "final"),),
        ),
        planner_version="test-v1",
        mission_quote={"capability_fingerprint": "cap-1"},
    )


class PlanRevisionTests(unittest.TestCase):
    def test_action_caches_immutable_package_projection_without_wire_changes(self):
        payload = {
            "entity": "transport-belt",
            "item": "transport-belt",
            "position": [2.5, 3.5],
            "block_id": "block-1",
            "flow_id": "flow-1",
            "graph_depth": 4,
        }
        action = PlanAction("build", "build", "Build.", payload)

        self.assertEqual(action.physical_position, Position(2.5, 3.5))
        self.assertEqual(action.block_id, "block-1")
        self.assertEqual(action.cohesion_key, "flow-1")
        self.assertEqual(action.graph_depth, 4)
        self.assertEqual(action.manifest_item, "transport-belt")
        self.assertEqual(action.manifest_count, 1)
        self.assertEqual(action.to_dict()["payload"], payload)

    def test_hash_is_stable_and_covers_material_changes(self):
        first = make_plan(dependencies=("build-1",))
        second = make_plan(dependencies=("build-1",))

        self.assertEqual(first.revision_hash, second.revision_hash)
        changed = replace(first, required_items={"transport-belt": 2})
        self.assertNotEqual(first.revision_hash, changed.revision_hash)
        self.assertEqual(first.actions[0].operation.kind.value, "build")

    def test_dependency_cycles_and_incomplete_packages_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "cycle"):
            plan = make_plan(dependencies=("build-1",))
            replace(
                plan,
                actions=(
                    replace(plan.actions[0], depends_on=("build-2",)),
                    plan.actions[1],
                ),
            )

        plan = make_plan()
        with self.assertRaisesRegex(ValueError, "cover every"):
            replace(
                plan,
                work_packages=(
                    WorkPackage("package-1", ("build-1",), {}, (("build-1",),)),
                ),
            )
