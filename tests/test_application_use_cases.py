import unittest

from factorio_companion.application import AdvanceExecution, HandleOrder, StagePlan
from factorio_companion.application.mission_supervision import (
    HandleMissionEvent,
    ReconcileMission,
)
from factorio_companion.domain.enums import MissionStatus
from factorio_companion.domain.events import DurableEvent
from factorio_companion.domain.execution import (
    ExecutionPhase,
    ExecutionState,
    PackageProgress,
    PackageStatus,
)
from factorio_companion.domain.world import WorldObservation
from factorio_companion.ports.supervisor import PlayerOrder, SupervisionResult
from tests.test_domain_mission import make_mission
from tests.test_domain_planning import make_plan


class FakeWorld:
    def observe(self, force, surface):
        return WorldObservation(10, force, surface)


class FakeSupervisor:
    def interpret(self, order, observation):
        return SupervisionResult(
            "I drafted that mission.",
            make_mission(mission_id="mission-1", objective=order.text),
        )


class FakeExternallyStagingSupervisor:
    def __init__(self):
        self.calls = 0

    def interpret(self, order, observation):
        self.calls += 1
        return SupervisionResult("The authoritative mission is staged.")


class FakeConversations:
    def __init__(self):
        self.turns = []

    def append(self, turn):
        self.turns.append(turn)


class FakeMessages:
    def __init__(self):
        self.values = []

    def send(self, player_index, message, **options):
        self.values.append((player_index, message, options))


class FakeMissions:
    def __init__(self):
        self.staged = None

    def stage(self, mission):
        self.staged = mission
        return mission


class FakeActiveMissions:
    def __init__(self, missions):
        self.missions = missions
        self.limit = 0

    def active(self, limit=100):
        self.limit = limit
        return self.missions[:limit]


class FakeMissionProgress:
    def __init__(self):
        self.events = []
        self.advanced = []

    def handle_event(self, event):
        self.events.append(event)

    def advance_mission(self, mission_id, *, reconsider=False):
        self.advanced.append((mission_id, reconsider))
        return make_mission(mission_id=mission_id, status=MissionStatus.ACTIVE)


class FakeTelemetry:
    def __init__(self):
        self.values = []

    def increment(self, name, amount=1):
        self.values.append((name, amount))


class FakePlans:
    def __init__(self):
        self.staged = None

    def validate(self, plan, execution):
        return ()

    def stage(self, plan, execution):
        self.staged = (plan, execution)
        return plan.plan_id, execution


class FakeExecutions:
    def __init__(self, execution):
        self.execution = execution

    def load(self, execution_id):
        return self.execution if execution_id == self.execution.id else None

    def step_package(self, execution_id, package_id, maximum_actions=1):
        package = self.execution.packages[0]
        completed = PackageProgress(
            package.id,
            package.action_ids,
            package.action_ids,
            PackageStatus.COMPLETE,
            "worker-1",
        )
        self.execution = self.execution.package_updated(completed)
        return self.execution, completed


class ApplicationUseCaseTests(unittest.TestCase):
    def test_mission_event_and_reconciliation_use_application_ports(self):
        progress = FakeMissionProgress()
        event = DurableEvent(7, "mission_stage_complete", 100)

        HandleMissionEvent(progress).execute(event)
        missions = FakeActiveMissions(
            (
                make_mission(
                    mission_id="active",
                    status=MissionStatus.ACTIVE,
                ),
                make_mission(mission_id="waiting"),
            )
        )
        telemetry = FakeTelemetry()
        reconciled = ReconcileMission(
            missions,
            progress,
            telemetry,
        ).execute(500)

        self.assertEqual(progress.events, [event])
        self.assertEqual(progress.advanced, [("active", False)])
        self.assertEqual(reconciled, 1)
        self.assertEqual(missions.limit, 100)
        self.assertEqual(telemetry.values, [("mission.reconciled", 1)])

    def test_handle_order_stages_supervisor_mission(self):
        missions = FakeMissions()
        conversations = FakeConversations()
        messages = FakeMessages()
        order = PlayerOrder("Build green science", 1, "player", "nauvis")

        result = HandleOrder(
            FakeWorld(),
            FakeSupervisor(),
            missions,
            conversations,
            messages,
        ).execute(order)

        self.assertIs(missions.staged, result.mission)
        self.assertEqual(result.mission.objective, order.text)
        self.assertEqual(
            [turn.role for turn in conversations.turns],
            ["user", "assistant"],
        )
        self.assertEqual(messages.values[0][0:2], (1, "I drafted that mission."))

    def test_stage_plan_creates_revision_bound_execution(self):
        plans = FakePlans()
        plan = make_plan()

        result = StagePlan(plans).execute(plan)

        self.assertEqual(result.execution.revision_hash, plan.revision_hash)
        self.assertEqual(
            tuple(package.id for package in result.execution.packages),
            ("package-1",),
        )

    def test_handle_order_does_not_stage_an_externally_staged_mission_twice(self):
        supervisor = FakeExternallyStagingSupervisor()
        missions = FakeMissions()

        result = HandleOrder(
            FakeWorld(),
            supervisor,
            missions,
            FakeConversations(),
            FakeMessages(),
        ).execute(PlayerOrder("Launch a rocket", 1, "player", "nauvis"))

        self.assertEqual(supervisor.calls, 1)
        self.assertIsNone(result.mission)
        self.assertIsNone(missions.staged)

    def test_advance_execution_uses_one_ready_package(self):
        plan = make_plan()
        execution = ExecutionState(
            id="execution-1",
            plan_id=plan.plan_id,
            revision_hash=plan.revision_hash,
            owner_player=1,
            force="player",
            surface="nauvis",
            phase=ExecutionPhase.EXECUTE_PACKAGES,
            packages=(
                PackageProgress(
                    "package-1",
                    tuple(action.id for action in plan.actions),
                ),
            ),
        )

        result = AdvanceExecution(FakeExecutions(execution)).execute(
            execution.id,
            maximum_actions=100,
        )

        self.assertEqual(result.phase, ExecutionPhase.VERIFY)
