import unittest
from dataclasses import replace

from factorio_companion.application import CompanionRuntime
from factorio_companion.domain.events import DurableEvent, EventPage
from factorio_companion.domain.execution import (
    ExecutionPhase,
    ExecutionState,
    PackageProgress,
    PackageStatus,
)
from factorio_companion.service import CompanionService


def execution(execution_id="execution-1"):
    return ExecutionState(
        id=execution_id,
        plan_id="plan-1",
        revision_hash="hash-1",
        owner_player=1,
        force="player",
        surface="nauvis",
        phase=ExecutionPhase.EXECUTE_PACKAGES,
        packages=(PackageProgress("package-1", ("action-1",)),),
    )


class FakeEvents:
    def __init__(self, events=()):
        self.events = tuple(events)
        self.polls = []
        self.acknowledged = []
        self.acknowledgement_calls = []

    def poll(self, *, after, limit):
        self.polls.append((after, limit))
        values = self.events
        self.events = ()
        return EventPage(values, len(values))

    def acknowledge(self, event_ids):
        self.acknowledgement_calls.append(tuple(event_ids))
        self.acknowledged.extend(event_ids)


class FakeJournal:
    def __init__(self, processed=()):
        self.values = set(processed)

    def processed(self, event_id):
        return event_id in self.values

    def mark_processed(self, event_ids):
        self.values.update(event_ids)


class FakeOrders:
    def __init__(self):
        self.orders = []

    def execute(self, order):
        self.orders.append(order)


class FakeExecutions:
    def __init__(self, active=()):
        self.values = {value.id: value for value in active}
        self.active_calls = []
        self.load_calls = []
        self.step_calls = []

    def active(self, cursor="", limit=100):
        self.active_calls.append((cursor, limit))
        return tuple(self.values.values())

    def load(self, execution_id):
        self.load_calls.append(execution_id)
        return self.values.get(execution_id)

    def step_package(self, execution_id, package_id, maximum_actions=1):
        self.step_calls.append((execution_id, package_id, maximum_actions))
        current = self.values[execution_id]
        package = current.packages[0]
        completed = PackageProgress(
            package.id,
            package.action_ids,
            package.action_ids,
            PackageStatus.COMPLETE,
            "worker-1",
        )
        updated = current.package_updated(completed)
        self.values[execution_id] = updated
        return updated, completed

    def cancel(self, execution_id, player_index):
        raise AssertionError("cancel is not used by the runtime")


class FakeTelemetry:
    def __init__(self):
        self.values = []

    def increment(self, name, amount=1, labels=()):
        self.values.append(("increment", name, amount, labels))

    def observe(self, name, value, labels=()):
        self.values.append(("observe", name, value, labels))

    def snapshot(self):
        return ()


class FakeMissionLifecycle:
    def __init__(self):
        self.events = []
        self.reconciliations = []

    def on_event(self, event):
        self.events.append(event)

    def reconcile(self, limit=100):
        self.reconciliations.append(limit)
        return 2

    def tick(self):
        return None


class ServiceTests(unittest.TestCase):
    def make_runtime(self, events, executions, clock):
        orders = FakeOrders()
        runtime = CompanionRuntime(
            events,
            FakeJournal(),
            orders,
            executions,
            FakeTelemetry(),
            clock=lambda: clock[0],
        )
        return runtime, orders

    def test_idle_cycle_only_polls_durable_events(self):
        clock = [0.0]
        events = FakeEvents()
        executions = FakeExecutions()
        runtime, _ = self.make_runtime(events, executions, clock)

        report = runtime.run_once()

        self.assertEqual(events.polls, [(0, 50)])
        self.assertEqual(executions.active_calls, [])
        self.assertEqual(report.executions_reconciled, 0)

    def test_user_order_is_processed_and_acknowledged(self):
        clock = [0.0]
        events = FakeEvents(
            (
                DurableEvent(
                    1,
                    "user_order",
                    10,
                    player_index=1,
                    player_name="tedtred",
                    text="Build green science",
                ),
            )
        )
        runtime, orders = self.make_runtime(events, FakeExecutions(), clock)

        report = runtime.run_once()

        self.assertEqual(report.events_processed, 1)
        self.assertEqual(orders.orders[0].text, "Build green science")
        self.assertEqual(events.acknowledged, [1])

    def test_event_acknowledgements_are_batched_per_cycle(self):
        clock = [0.0]
        events = FakeEvents(
            (
                DurableEvent(1, "paused", 10),
                DurableEvent(2, "resumed", 11),
            )
        )
        runtime, _ = self.make_runtime(events, FakeExecutions(), clock)

        report = runtime.run_once()

        self.assertEqual(report.events_processed, 2)
        self.assertEqual(events.acknowledgement_calls, [(1, 2)])

    def test_approval_event_loads_and_advances_only_named_execution(self):
        clock = [0.0]
        current = execution()
        executions = FakeExecutions((current,))
        events = FakeEvents(
            (
                DurableEvent(
                    2,
                    "plan_approved",
                    20,
                    execution_id=current.id,
                    plan_id=current.plan_id,
                ),
            )
        )
        runtime, _ = self.make_runtime(events, executions, clock)

        report = runtime.run_once()

        self.assertEqual(executions.load_calls, [current.id])
        self.assertEqual(
            executions.step_calls,
            [(current.id, "package-1", 8)],
        )
        self.assertEqual(report.executions_advanced, 1)
        self.assertEqual(executions.active_calls, [])

    def test_every_unfinished_package_is_stepped_each_cycle(self):
        class WaitingExecutions(FakeExecutions):
            def step_package(self, execution_id, package_id, maximum_actions=1):
                self.step_calls.append((execution_id, package_id, maximum_actions))
                current = self.values[execution_id]
                return current, current.packages[0]

        clock = [0.0]
        current = replace(
            execution(),
            packages=(
                PackageProgress("package-1", ("action-2",)),
                PackageProgress("package-2", ("action-1",)),
            ),
        )
        executions = WaitingExecutions((current,))
        events = FakeEvents(
            (DurableEvent(2, "plan_approved", 20, execution_id=current.id),)
        )
        runtime, _ = self.make_runtime(events, executions, clock)

        runtime.run_once()

        self.assertEqual(
            [call[1] for call in executions.step_calls],
            ["package-1", "package-2"],
        )

    def test_recovery_reconciliation_is_bounded_and_not_every_cycle(self):
        clock = [0.0]
        executions = FakeExecutions((execution(),))
        runtime, _ = self.make_runtime(FakeEvents(), executions, clock)

        runtime.run_once()
        clock[0] = 29.9
        runtime.run_once()
        clock[0] = 30.0
        report = runtime.run_once()

        self.assertEqual(executions.active_calls, [("", 100)])
        self.assertEqual(report.executions_reconciled, 1)

    def test_mission_supervision_is_event_driven_and_reconciled_on_the_bound(self):
        clock = [0.0]
        lifecycle = FakeMissionLifecycle()
        events = FakeEvents((DurableEvent(8, "mission_approved", 20),))
        runtime = CompanionRuntime(
            events,
            FakeJournal(),
            FakeOrders(),
            FakeExecutions(),
            FakeTelemetry(),
            lifecycle,
            clock=lambda: clock[0],
        )

        runtime.run_once()
        clock[0] = 30.0
        report = runtime.run_once()

        self.assertEqual([event.id for event in lifecycle.events], [8])
        self.assertEqual(lifecycle.reconciliations, [100])
        self.assertEqual(report.missions_reconciled, 2)

    def test_service_shell_delegates_and_closes_resources(self):
        clock = [0.0]
        runtime, _ = self.make_runtime(FakeEvents(), FakeExecutions(), clock)
        closed = []
        service = CompanionService(runtime, close_callbacks=(lambda: closed.append(1),))

        service.run_once()
        service.close()

        self.assertEqual(closed, [1])


if __name__ == "__main__":
    unittest.main()
