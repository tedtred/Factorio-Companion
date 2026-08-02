import tempfile
import unittest
from pathlib import Path

from factorio_companion.adapters import (
    CachedMissionBridge,
    EventDrivenMissionSupervisor,
    InMemoryTelemetryAdapter,
    ReasonerSupervisorAdapter,
)
from factorio_companion.copilot_models import CapabilitySnapshot
from factorio_companion.domain.events import DurableEvent
from factorio_companion.domain.mission import Mission, MissionStage, MissionStatus
from factorio_companion.domain.world import WorldObservation
from factorio_companion.ports.supervisor import PlayerOrder
from factorio_companion.reasoners import RuleBasedReasoner
from factorio_companion.state_store import CompanionStateStore
from factorio_companion.world_state import WorldProfile


def mission(status: MissionStatus) -> Mission:
    return Mission(
        id=f"mission-{status.value}",
        objective="Build science",
        owner_player=1,
        force="player",
        envelope_hash=f"hash-{status.value}",
        material_budget=(),
        stages=(MissionStage("stage-1", "construction"),),
        status=status,
    )


class FakeMissionEngine:
    def __init__(self):
        self.staged = []
        self.events = []
        self.advanced = []

    def stage_from_decision(self, event, snapshot, decision):
        self.staged.append((event, snapshot, decision))
        return object()

    def handle_event(self, event):
        self.events.append(event)

    def advance_mission(self, mission_id, *, reconsider=False):
        self.advanced.append((mission_id, reconsider))
        return object()


class FakeMissions:
    def __init__(self, values=()):
        self.values = tuple(values)
        self.calls = []

    def active(self, cursor="", limit=100):
        self.calls.append((cursor, limit))
        return self.values


class FakeCatalogBridge:
    def __init__(self):
        self.capability = CapabilitySnapshot.create(
            "player",
            1,
            recipes=("iron-gear-wheel",),
            surfaces=("nauvis",),
        )
        self.catalog_reads = 0
        self.profile_reads = 0

    def capabilities(self, force="player"):
        return self.capability

    def world_profile(self, surface="nauvis", force="player"):
        self.profile_reads += 1
        return WorldProfile(
            surface,
            force,
            42,
            "2.0.77",
            "2.0.77",
            False,
            True,
            active_mods={"base": "2.0.77"},
        )

    def prototype_catalog(self, force="player", page_size=100):
        self.catalog_reads += 1
        return {
            "recipes": [{"name": self.capability.recipes[0]}],
            "machines": [],
            "items": [],
            "entities": [],
            "resources": [],
        }


class CapturingStager:
    def __init__(self):
        self.values = []

    def stage_from_decision(self, event, snapshot, decision):
        self.values.append((event, snapshot, decision))
        return object()


class MissionSupervisorAdapterTests(unittest.TestCase):
    def test_mission_events_and_bounded_reconciliation_name_only_live_work(self):
        engine = FakeMissionEngine()
        missions = FakeMissions(
            (
                mission(MissionStatus.ACTIVE),
                mission(MissionStatus.PAUSED_STRATEGY),
                mission(MissionStatus.AWAITING_APPROVAL),
            )
        )
        with tempfile.TemporaryDirectory() as directory:
            store = CompanionStateStore(str(Path(directory) / "state.db"))
            supervisor = EventDrivenMissionSupervisor(
                object(),
                missions,
                store,
                engine=engine,
            )
            supervisor.on_event(
                DurableEvent(
                    7,
                    "mission_capabilities_changed",
                    100,
                    mission_id="mission-active",
                    attributes=(("reconsider_unstarted_stages", "true"),),
                )
            )

            count = supervisor.reconcile(500)

            self.assertEqual(
                engine.events[0].payload["reconsider_unstarted_stages"],
                True,
            )
            self.assertEqual(count, 2)
            self.assertEqual(missions.calls, [("", 100)])
            self.assertEqual(
                [value[0] for value in engine.advanced],
                ["mission-active", "mission-paused_strategy"],
            )
            store.close()

    def test_catalog_cache_refreshes_only_when_the_fingerprint_changes(self):
        bridge = FakeCatalogBridge()
        telemetry = InMemoryTelemetryAdapter()
        with tempfile.TemporaryDirectory() as directory:
            store = CompanionStateStore(str(Path(directory) / "state.db"))
            cached = CachedMissionBridge(bridge, store, telemetry)

            first = cached.prototype_catalog()
            second = cached.prototype_catalog()
            bridge.capability = CapabilitySnapshot.create(
                "player",
                2,
                recipes=("copper-cable",),
                surfaces=("nauvis",),
            )
            cached.capabilities("player")
            third = cached.prototype_catalog()

            self.assertEqual(first, second)
            self.assertEqual(bridge.catalog_reads, 2)
            self.assertEqual(bridge.profile_reads, 1)
            self.assertEqual(third["recipes"][0]["name"], "copper-cable")
            store.close()

    def test_reasoner_stages_full_mission_through_the_foreman_adapter(self):
        stager = CapturingStager()
        supervisor = ReasonerSupervisorAdapter(
            RuleBasedReasoner(),
            mission_stager=stager,
        )

        result = supervisor.interpret(
            PlayerOrder(
                "Launch a rocket",
                1,
                "player",
                "nauvis",
                order_id=11,
            ),
            WorldObservation(100, "player", "nauvis"),
        )

        self.assertIsNone(result.mission)
        self.assertEqual(len(stager.values), 1)
        self.assertEqual(stager.values[0][2].intent, "create_mission")


if __name__ == "__main__":
    unittest.main()
