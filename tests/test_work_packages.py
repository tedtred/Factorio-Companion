import unittest
from types import SimpleNamespace

from factorio_companion.capabilities.site_support import (
    dependency_ordered_packages,
)
from factorio_companion.domain.planning import PlanAction, WorkPackage
from factorio_companion.planning.compact.fluid_geometry import pipe_route_chains


class FakeCatalog:
    entities = {
        "medium-electric-pole": SimpleNamespace(type="electric-pole"),
        "underground-belt": SimpleNamespace(type="underground-belt"),
        "transport-belt": SimpleNamespace(type="transport-belt"),
    }

    @staticmethod
    def stack_size(name: str) -> int:
        return 100


def build(action_id: str, entity: str, x: float, *depends_on: str) -> PlanAction:
    return PlanAction(
        action_id,
        "build",
        f"Build {entity}.",
        {"entity": entity, "item": entity, "position": {"x": x, "y": 0.5}},
        depends_on=depends_on,
    )


class WorkPackageOrderTests(unittest.TestCase):
    def test_linked_pair_across_the_cut_does_not_leave_a_cycle(self) -> None:
        # The east package waits on the west package's pole, and the west end
        # of an underground belt waits on its east end.
        actions = [
            build("pole", "medium-electric-pole", 0.5),
            build("belt-west", "transport-belt", 1.5, "pole"),
            build("exit", "underground-belt", 2.5, "pole", "entry"),
            build("entry", "underground-belt", 6.5, "pole", "feed"),
            build("feed", "transport-belt", 7.5, "pole"),
            build("belt-east", "transport-belt", 8.5, "pole", "entry"),
        ]
        packages = (
            WorkPackage("package-1", ("pole", "belt-west", "exit"), {}, ()),
            WorkPackage("package-2", ("entry", "feed", "belt-east"), {}, ()),
        )

        ordered = dependency_ordered_packages(packages, actions, FakeCatalog())

        owner = {
            action_id: package.id
            for package in ordered
            for action_id in package.action_ids
        }
        self.assertEqual(len(owner), len(actions))
        # The entry end and the belt it needs follow the exit end west.
        self.assertEqual(owner["entry"], "package-1")
        self.assertEqual(owner["feed"], "package-1")
        self.assertEqual(owner["belt-east"], "package-2")
        west = next(value for value in ordered if value.id == "package-1")
        self.assertLess(
            west.action_ids.index("entry"), west.action_ids.index("exit")
        )
        self.assertEqual(west.required_items["underground-belt"], 2)


def pipe(action_id: str, entity: str, x: float, y: float, direction: int = 0):
    return PlanAction(
        action_id,
        "build",
        f"Build {entity}.",
        {
            "entity": entity,
            "position": {"x": x, "y": y},
            "direction": direction,
            "fluid": "lubricant",
        },
    )


class PipeRouteChainTests(unittest.TestCase):
    def test_branch_becomes_its_own_run_from_the_trunk(self) -> None:
        # A trunk runs south to one machine. A second machine is fed by an
        # underground branch that leaves the trunk's second pipe eastwards.
        actions = [
            pipe("trunk-1", "pipe", 0.5, 0.5),
            pipe("trunk-2", "pipe", 0.5, 1.5),
            pipe("trunk-3", "pipe", 0.5, 2.5),
            pipe("branch-1", "pipe-to-ground", 1.5, 1.5, 12),
            pipe("branch-2", "pipe-to-ground", 6.5, 1.5, 4),
            pipe("branch-3", "pipe", 7.5, 1.5),
        ]
        by_id = {action.id: action for action in actions}

        chains = pipe_route_chains(tuple(by_id), by_id)

        self.assertEqual(
            chains,
            (
                ("trunk-1", "trunk-2", "trunk-3"),
                ("trunk-2", "branch-1", "branch-2", "branch-3"),
            ),
        )

    def test_straight_route_stays_one_run(self) -> None:
        actions = [pipe(f"pipe-{x}", "pipe", x + 0.5, 0.5) for x in range(4)]
        by_id = {action.id: action for action in actions}
        self.assertEqual(pipe_route_chains(tuple(by_id), by_id), (tuple(by_id),))


if __name__ == "__main__":
    unittest.main()
