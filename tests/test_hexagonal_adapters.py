import tempfile
import unittest
from pathlib import Path

from factorio_companion.adapters import (
    InMemoryTelemetryAdapter,
    RconCatalogSource,
    RconEventAdapter,
    RconExecutionAdapter,
    RconMessageAdapter,
    RconPlanAdapter,
    RconWorldAdapter,
    SQLiteCatalogAdapter,
    SQLiteEventJournalAdapter,
)
from factorio_companion.application import StagePlan
from factorio_companion.capabilities import (
    CapabilityPlanningService,
    CapabilityRegistry,
)
from factorio_companion.domain.capability import (
    CapabilityQuote,
    CapabilityRequest,
    VerificationResult,
)
from factorio_companion.state_store import CompanionStateStore
from tests.test_domain_planning import make_plan


class FakeBridge:
    def __init__(self):
        self.calls = []
        self.catalog_reads = 0
        self.execution = None

    def request(self, operation, payload=None, *, idempotency_key=""):
        payload = dict(payload or {})
        self.calls.append((operation, payload, idempotency_key))
        if operation == "capabilities":
            return {
                "ok": True,
                "capabilities": {
                    "force": "player",
                    "fingerprint": "cap-1",
                    "surfaces": ["nauvis"],
                },
            }
        if operation == "world_profile":
            return {
                "ok": True,
                "world_profile": {
                    "game_version": "2.0.77",
                    "active_mods": {"base": "2.0.77"},
                },
            }
        if operation == "observe":
            return {
                "ok": True,
                "observation": {
                    "tick": 100,
                    "force": "player",
                    "surface": "nauvis",
                    "data": {"power": {"reserve": 0.25}},
                },
            }
        if operation == "poll":
            return {
                "ok": True,
                "queued": 1,
                "events": [
                    {
                        "id": 7,
                        "type": "plan_approved",
                        "tick": 123,
                        "task_id": "execution-7",
                        "plan_id": "plan-7",
                        "position": {"x": 4.5, "y": -2},
                    }
                ],
            }
        if operation in {"ack", "say"}:
            return {"ok": True}
        if operation == "validate_plan":
            return {"ok": True, "status": "valid", "errors": []}
        if operation == "stage_plan":
            self.execution = payload["execution"]
            return {"ok": True, "execution": self.execution}
        if operation == "work_queue":
            return {
                "ok": True,
                "work": [self.execution] if self.execution else [],
            }
        if operation == "work_package_step":
            package = self.execution["work_packages"][0]
            package["status"] = "complete"
            package["completed_action_ids"] = list(package["action_ids"])
            self.execution["phase"] = "verify"
            return {
                "ok": True,
                "execution": self.execution,
                "package": package,
            }
        raise AssertionError(f"unexpected operation: {operation}")

    def prototype_catalog(self, force="player", page_size=100):
        self.catalog_reads += 1
        return {
            "recipes": [{"name": "iron-gear-wheel"}],
            "machines": [{"name": "assembling-machine-1"}],
            "items": [{"name": "iron-plate"}],
            "entities": [],
            "resources": [],
        }


class FakeCapability:
    capability_id = "test-production"

    def supports(self, request, catalog):
        return request.capability == self.capability_id

    def quote(self, request, catalog, observation):
        return CapabilityQuote(self.capability_id, True)

    def compile(self, request, catalog, observation):
        return make_plan()

    def verify(self, plan, observation):
        return VerificationResult(True)


class HexagonalAdapterTests(unittest.TestCase):
    def test_event_and_message_adapters_use_protocol_v2_contracts(self):
        bridge = FakeBridge()
        events = RconEventAdapter(bridge)
        messages = RconMessageAdapter(bridge)

        page = events.poll(after=3, limit=500)
        events.acknowledge((7, 7))
        messages.send(1, "Ready", idempotency_key="reply:7")

        self.assertEqual(page.events[0].execution_id, "execution-7")
        self.assertEqual(page.events[0].position_x, 4.5)
        self.assertEqual(
            bridge.calls[-1],
            (
                "say",
                {"player_index": 1, "message": "Ready", "severity": "info"},
                "reply:7",
            ),
        )
        self.assertIn(
            ("ack", {"event_ids": [7]}, "ack:7"),
            bridge.calls,
        )

    def test_sqlite_event_journal_survives_adapter_recreation(self):
        with tempfile.TemporaryDirectory() as directory:
            store = CompanionStateStore(str(Path(directory) / "state.db"))
            journal = SQLiteEventJournalAdapter(store)
            journal.mark_processed((91,))

            recreated = SQLiteEventJournalAdapter(store)

            self.assertTrue(recreated.processed(91))
            self.assertFalse(recreated.processed(92))
            store.close()

    def test_catalog_cache_avoids_a_second_catalog_rcon_read(self):
        bridge = FakeBridge()
        world = RconWorldAdapter(bridge)
        telemetry = InMemoryTelemetryAdapter()
        clock_values = iter((10.0, 10.25, 20.0, 20.5))
        with tempfile.TemporaryDirectory() as directory:
            store = CompanionStateStore(str(Path(directory) / "state.db"))
            catalogs = SQLiteCatalogAdapter(store, RconCatalogSource(bridge))
            service = CapabilityPlanningService(
                world,
                catalogs,
                CapabilityRegistry((FakeCapability(),)),
                telemetry,
                clock=lambda: next(clock_values),
            )
            request = CapabilityRequest(
                "test-production",
                "Build a buffer",
                "player",
                "nauvis",
                "cap-1",
            )

            service.compile(request)
            service.compile(request)

            self.assertEqual(bridge.catalog_reads, 1)
            metrics = {
                (sample.name, sample.labels): sample.value
                for sample in telemetry.snapshot()
            }
            self.assertEqual(metrics[("catalog.cache.miss", ())], 1)
            self.assertEqual(metrics[("catalog.cache.hit", ())], 1)
            self.assertEqual(
                metrics[("planner.compilations", (("capability", "test-production"),))],
                2,
            )
            store.close()

    def test_phase_step_without_a_package_reports_the_requested_package(self):
        class PhaseBridge(FakeBridge):
            def request(self, operation, payload=None, **kwargs):
                if operation == "work_package_step":
                    self.execution["phase"] = "reserve"
                    return {"ok": True, "execution": self.execution}
                return super().request(operation, payload, **kwargs)

        bridge = PhaseBridge()
        staged = StagePlan(RconPlanAdapter(bridge)).execute(make_plan())

        advanced, package = RconExecutionAdapter(bridge).step_package(
            staged.execution.id,
            "package-1",
        )

        self.assertEqual(advanced.phase.value, "reserve")
        self.assertEqual(package.id, "package-1")

    def test_world_adapter_returns_typed_identity_and_metrics(self):
        bridge = FakeBridge()
        world = RconWorldAdapter(bridge)

        identity = world.capability_identity("player")
        observation = world.observe("player", "nauvis")

        self.assertEqual(identity.game_version, "2.0.77")
        self.assertEqual(identity.mod_versions, (("base", "2.0.77"),))
        self.assertEqual(observation.metrics[0].name, "power.reserve")

    def test_plan_and_execution_adapters_use_execution_contract(self):
        bridge = FakeBridge()
        plans = RconPlanAdapter(bridge)
        staged = StagePlan(plans).execute(make_plan())
        executions = RconExecutionAdapter(bridge)

        loaded = executions.load(staged.execution.id)
        advanced, package = executions.step_package(
            staged.execution.id,
            "package-1",
            4,
        )

        self.assertIsNotNone(loaded)
        self.assertEqual(advanced.phase.value, "verify")
        self.assertEqual(package.status.value, "complete")
        stage_payload = next(
            payload
            for operation, payload, _ in bridge.calls
            if operation == "stage_plan"
        )
        self.assertIn("execution", stage_payload)
        self.assertNotIn("task", stage_payload)
