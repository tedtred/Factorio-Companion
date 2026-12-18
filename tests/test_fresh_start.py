import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from factorio_companion.adapters.fresh_start import (
    MISSION_KIND,
    FreshStartBlocked,
    FreshStartCampaign,
    FreshStartPaused,
    FreshStartProgressStore,
    FreshStartSupervisor,
    is_fresh_start_mission,
    owns_execution,
)
from factorio_companion.adapters.mission_supervisor import (
    LegacyMissionProgressAdapter,
)
from factorio_companion.bootstrap.mission import bootstrap_mission
from factorio_companion.contracts.errors import MissionEngineError
from factorio_companion.domain.enums import MissionStatus
from factorio_companion.domain.execution import ExecutionState
from factorio_companion.models import (
    BridgeEvent,
    PlayerSnapshot,
    Position,
    WorldSnapshot,
)
from factorio_companion.persistence.store import CompanionStateStore
from factorio_companion.reasoners import (
    ReasonerDecision,
    RuleBasedReasoner,
    is_mission_request,
    mentions_fresh_start,
)


def order(text: str) -> tuple[BridgeEvent, WorldSnapshot]:
    event = BridgeEvent(
        id=7,
        type="user_order",
        tick=1,
        payload={"text": text, "player_index": 1, "force": "player"},
    )
    snapshot = WorldSnapshot(
        tick=1,
        players=[PlayerSnapshot(1, "kyle", "player", "nauvis", Position(0, 0))],
        forces={"player": {}},
        surfaces=["nauvis"],
    )
    return event, snapshot


class FakeBridge:
    def __init__(self, *, mods: tuple[str, ...] = ("base",), depot: bool = False):
        self.mods = mods
        self.depot = depot
        self.staged: list[Any] = []
        self.said: list[str] = []
        self.mission_list: list[Any] = []

    def snapshot(self) -> Any:
        chests = {"player": [{"inventory": {}}]} if self.depot else {}
        return SimpleNamespace(supply_chests=chests)

    def missions(self) -> list[Any]:
        return list(self.mission_list)

    def world_profile(self, surface: str, force: str) -> Any:
        return SimpleNamespace(
            active_mods={name: "1.0.0" for name in self.mods},
            seed=1,
            profile_fingerprint="p",
        )

    def capabilities(self, force: str) -> Any:
        return SimpleNamespace(fingerprint="caps")

    def stage_mission(self, mission: Any) -> dict[str, Any]:
        self.staged.append(mission)
        return {"status": "awaiting_approval", "mission": mission.to_dict()}

    def say(self, message: str, **_kwargs: Any) -> dict[str, Any]:
        self.said.append(message)
        return {}


class Inner:
    def __init__(self) -> None:
        self.staged: list[Any] = []
        self.events: list[Any] = []

    def stage_from_decision(self, event: Any, snapshot: Any, decision: Any) -> str:
        self.staged.append(decision)
        return "inner"

    def on_event(self, event: Any) -> None:
        self.events.append(event)

    def reconcile(self, limit: int = 100) -> int:
        return 3


class FreshStartTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.store = CompanionStateStore(str(Path(self._dir.name) / "state.db"))
        self.addCleanup(self.store.close)

    def supervisor(self, bridge: FakeBridge) -> tuple[FreshStartSupervisor, Inner]:
        inner = Inner()
        return FreshStartSupervisor(bridge, self.store, inner), inner

    def test_start_a_base_is_a_fresh_start_mission_offline(self) -> None:
        for text in ("Start a base for me", "get me started", "bootstrap the factory"):
            self.assertTrue(mentions_fresh_start(text.lower()), text)
            self.assertTrue(is_mission_request(text.lower()), text)
            decision = RuleBasedReasoner().decide(*order(text), [])
            self.assertEqual(decision.intent, "create_mission")
            self.assertEqual(decision.mission_kind, MISSION_KIND)
        self.assertFalse(mentions_fresh_start("build 60 red science per minute"))

    def test_a_rocket_request_is_still_a_rocket_mission(self) -> None:
        decision = RuleBasedReasoner().decide(*order("Launch a rocket"), [])
        self.assertEqual(decision.mission_kind, "rocket_launch")

    def test_staging_a_fresh_start_stages_the_bootstrap_mission(self) -> None:
        bridge = FakeBridge()
        supervisor, inner = self.supervisor(bridge)
        decision = ReasonerDecision(
            intent="create_mission",
            reply="",
            skill="",
            title="",
            mission_kind=MISSION_KIND,
        )
        mission = supervisor.stage_from_decision(*order("start a base"), decision)
        self.assertTrue(is_fresh_start_mission(mission.spec.id))
        self.assertEqual(mission.spec.owner_player, 1)
        self.assertEqual(mission.spec.constraints["mission_kind"], MISSION_KIND)
        self.assertEqual(len(bridge.staged), 1)
        self.assertEqual(inner.staged, [])

    def test_other_missions_go_to_the_ordinary_supervisor(self) -> None:
        bridge = FakeBridge(depot=True)
        supervisor, inner = self.supervisor(bridge)
        decision = ReasonerDecision(
            intent="create_mission",
            reply="",
            skill="",
            title="",
            mission_kind="rocket_launch",
        )
        self.assertEqual(
            supervisor.stage_from_decision(*order("launch a rocket"), decision),
            "inner",
        )
        self.assertEqual(bridge.staged, [])

    def test_a_rocket_on_an_unstarted_base_points_at_the_start(self) -> None:
        supervisor, inner = self.supervisor(FakeBridge())
        decision = ReasonerDecision(
            intent="create_mission",
            reply="",
            skill="",
            title="",
            mission_kind="rocket_launch",
        )
        with self.assertRaisesRegex(MissionEngineError, "start a base"):
            supervisor.stage_from_decision(*order("launch a rocket"), decision)
        self.assertEqual(inner.staged, [])

    def test_a_refused_plan_on_an_unstarted_base_names_the_next_step(self) -> None:
        supervisor, inner = self.supervisor(FakeBridge())

        def refuse(*_args: Any) -> Any:
            raise MissionEngineError("recipe is not currently available: iron-ore")

        inner.stage_from_decision = refuse  # type: ignore[method-assign]
        decision = ReasonerDecision(
            intent="create_mission", reply="", skill="", title="", mission_kind=""
        )
        with self.assertRaisesRegex(MissionEngineError, "iron-ore.*start a base"):
            supervisor.stage_from_decision(*order("mine iron"), decision)
        started, inner_started = self.supervisor(FakeBridge(depot=True))
        inner_started.stage_from_decision = refuse  # type: ignore[method-assign]
        with self.assertRaises(MissionEngineError) as caught:
            started.stage_from_decision(*order("mine iron"), decision)
        self.assertNotIn("start a base", str(caught.exception))

    def test_a_modded_opening_is_refused_by_name(self) -> None:
        bridge = FakeBridge(mods=("base", "aai-industry", "factorio-companion"))
        supervisor, _ = self.supervisor(bridge)
        decision = ReasonerDecision(
            intent="create_mission",
            reply="",
            skill="",
            title="",
            mission_kind=MISSION_KIND,
        )
        with self.assertRaisesRegex(MissionEngineError, "aai-industry"):
            supervisor.stage_from_decision(*order("start a base"), decision)
        self.assertEqual(bridge.staged, [])

    def test_a_base_with_a_depot_is_not_started_again(self) -> None:
        bridge = FakeBridge(depot=True)
        supervisor, _ = self.supervisor(bridge)
        decision = ReasonerDecision(
            intent="create_mission",
            reply="",
            skill="",
            title="",
            mission_kind=MISSION_KIND,
        )
        with self.assertRaisesRegex(MissionEngineError, "already has a supply depot"):
            supervisor.stage_from_decision(*order("start a base"), decision)

    def test_a_second_start_is_refused_while_one_is_open(self) -> None:
        bridge = FakeBridge()
        bridge.mission_list = [bootstrap_mission("1", "caps")]
        supervisor, _ = self.supervisor(bridge)
        decision = ReasonerDecision(
            intent="create_mission",
            reply="",
            skill="",
            title="",
            mission_kind=MISSION_KIND,
        )
        with self.assertRaisesRegex(MissionEngineError, "already"):
            supervisor.stage_from_decision(*order("start a base"), decision)

    def test_an_unapproved_start_is_not_run(self) -> None:
        bridge = FakeBridge()
        bridge.mission_list = [bootstrap_mission("1", "caps")]
        supervisor, _ = self.supervisor(bridge)
        supervisor.tick()
        self.assertEqual(bridge.said, [])

    def test_a_blocked_start_tells_the_player_once_and_stops(self) -> None:
        bridge = FakeBridge()
        mission = bootstrap_mission("1", "caps")
        supervisor, _ = self.supervisor(bridge)

        def blocked() -> Any:
            raise FreshStartBlocked("no water within reach")
            yield

        bridge.mission_list = [mission]
        supervisor._known = True
        supervisor._running[mission.spec.id] = blocked()
        supervisor.tick()
        supervisor.tick()
        self.assertEqual(len(bridge.said), 1)
        self.assertIn("no water within reach", bridge.said[0])
        self.assertEqual(supervisor._running, {})

    def test_an_early_job_is_a_start_that_stops_at_a_phase(self) -> None:
        for text, phase in (
            ("Set up steam power", "power"),
            ("Get me some iron plates, I have nothing yet", "starter"),
            ("Set up burner mining drills on the iron ore", "starter"),
        ):
            decision = RuleBasedReasoner().decide(*order(text), [])
            self.assertEqual(decision.mission_kind, MISSION_KIND, text)
            self.assertEqual(decision.completion_target, phase, text)
        whole = RuleBasedReasoner().decide(*order("Start a base for me"), [])
        self.assertEqual(whole.completion_target, "")
        self.assertFalse(
            mentions_fresh_start("add 4 more steam engines with their boilers")
        )

    def test_a_counted_raw_material_is_gathered_by_hand(self) -> None:
        bridge = FakeBridge()
        supervisor, _ = self.supervisor(bridge)
        text = "Mine 50 iron ore for me"
        decision = RuleBasedReasoner().decide(*order(text), [])
        self.assertEqual(decision.completion_target, "gather:iron-ore")
        mission = supervisor.stage_from_decision(*order(text), decision)
        saved = FreshStartProgressStore(self.store).load(mission.spec.id)
        self.assertEqual(saved["stop_after"], "gather")
        self.assertEqual(saved["gather"], {"iron-ore": 50})
        too_many = RuleBasedReasoner().decide(*order("mine 5000 coal"), [])
        with self.assertRaisesRegex(MissionEngineError, "by hand in one go"):
            self.supervisor(FakeBridge())[0].stage_from_decision(
                *order("mine 5000 coal"), too_many
            )

    def test_opening_research_on_an_empty_world_is_a_start_to_research(self) -> None:
        text = "Research automation"
        decision = ReasonerDecision(
            intent="create_mission",
            reply="",
            skill="",
            title="",
            mission_kind="technology_progression",
        )
        supervisor, inner = self.supervisor(FakeBridge())
        mission = supervisor.stage_from_decision(*order(text), decision)
        saved = FreshStartProgressStore(self.store).load(mission.spec.id)
        self.assertEqual(saved["stop_after"], "research")
        started, inner_started = self.supervisor(FakeBridge(depot=True))
        self.assertEqual(started.stage_from_decision(*order(text), decision), "inner")

    def test_the_stop_phase_is_saved_with_the_staged_start(self) -> None:
        bridge = FakeBridge()
        supervisor, _ = self.supervisor(bridge)
        decision = RuleBasedReasoner().decide(*order("Set up steam power"), [])
        mission = supervisor.stage_from_decision(*order("Set up steam power"), decision)
        saved = FreshStartProgressStore(self.store).load(mission.spec.id)
        self.assertEqual(saved["stop_after"], "power")

    def test_a_start_pauses_at_its_phase_and_carries_on_when_asked(self) -> None:
        bridge = FakeBridge()
        mission = bootstrap_mission("1", "caps")
        mission = replace(mission, grant=object())  # type: ignore[arg-type]
        bridge.mission_list = [mission]
        supervisor, _ = self.supervisor(bridge)
        progress = FreshStartProgressStore(self.store)
        progress.save(mission.spec.id, {"phase": "power", "stop_after": "power"})

        def paused() -> Any:
            raise FreshStartPaused("power")
            yield

        supervisor._known = True
        supervisor._running[mission.spec.id] = paused()
        supervisor.tick()
        self.assertIn("Steam power is running", bridge.said[-1])
        self.assertIn(mission.spec.id, supervisor._stopped)

        again = RuleBasedReasoner().decide(*order("Set up steam power"), [])
        with self.assertRaisesRegex(MissionEngineError, "already done"):
            supervisor.stage_from_decision(*order("Set up steam power"), again)

        whole = RuleBasedReasoner().decide(*order("start a base"), [])
        resumed = supervisor.stage_from_decision(*order("start a base"), whole)
        self.assertEqual(resumed.spec.id, mission.spec.id)
        self.assertEqual(bridge.staged, [])
        self.assertEqual(progress.load(mission.spec.id)["stop_after"], "")
        self.assertNotIn(mission.spec.id, supervisor._stopped)
        self.assertIn("Carrying on", bridge.said[-1])

    def test_events_and_reconciliation_of_a_start_stay_with_the_start(self) -> None:
        supervisor, inner = self.supervisor(FakeBridge())
        supervisor.on_event(SimpleNamespace(mission_id="fc-fresh-bootstrap-9"))
        supervisor.on_event(SimpleNamespace(mission_id="fc-mission-9"))
        self.assertEqual(len(inner.events), 1)
        self.assertEqual(supervisor.reconcile(), 3)

    def test_ordinary_mission_progress_skips_a_start(self) -> None:
        advanced: list[str] = []
        runtime = SimpleNamespace(
            advance_mission=lambda mission_id, reconsider=False: advanced.append(
                mission_id
            ),
            handle_event=lambda event: advanced.append("event"),
        )
        progress = LegacyMissionProgressAdapter(runtime, is_fresh_start_mission)  # type: ignore[arg-type]
        self.assertIsNone(progress.advance_mission("fc-fresh-bootstrap-9"))
        progress.advance_mission("fc-mission-9")
        self.assertEqual(advanced, ["fc-mission-9"])

    def test_a_start_drives_its_own_executions(self) -> None:
        def execution(execution_id: str, mission_id: str) -> ExecutionState:
            return ExecutionState(
                id=execution_id,
                plan_id="p",
                revision_hash="r",
                owner_player=1,
                force="player",
                surface="nauvis",
                mission_id=mission_id,
            )

        self.assertTrue(owns_execution(execution("e1", "fc-fresh-bootstrap-9")))
        self.assertTrue(
            owns_execution(execution("fc-execution-fc-fresh-bootstrap-9-starter-1", ""))
        )
        self.assertFalse(owns_execution(execution("e2", "fc-mission-9")))

    def test_progress_survives_a_restart(self) -> None:
        progress = FreshStartProgressStore(self.store)
        progress.save("fc-fresh-bootstrap-9", {"phase": "power", "plans": {}})
        again = FreshStartProgressStore(self.store)
        self.assertEqual(again.load("fc-fresh-bootstrap-9")["phase"], "power")
        self.assertEqual(again.load("fc-fresh-bootstrap-other"), {})
        mission = bootstrap_mission("9", "caps")
        campaign = FreshStartCampaign(
            FakeBridge(), again, mission, lambda _text, _key: None
        )
        self.assertTrue(campaign._done("survey"))
        self.assertTrue(campaign._done("power"))
        self.assertFalse(campaign._done("research"))
        self.assertEqual(mission.status, MissionStatus.DRAFTED)


class StockLineInputFitTest(unittest.TestCase):
    """A stock line is slowed to its inputs; a rate line keeps its rate."""

    @staticmethod
    def _planner(minimum_supply_count: int, calls: list[float]):
        from types import SimpleNamespace

        from factorio_companion.capabilities.solid_assembly import (
            SolidAssemblyCapabilityPlanner,
        )
        from factorio_companion.planning.types import MissingInputError

        def compiler(goal):
            calls.append(goal.target_rate)
            if goal.target_rate > 9:
                raise MissingInputError(
                    {"iron-plate": 2.5},
                    {
                        "iron-plate": {
                            "required": 40.0,
                            "declared": 60.0,
                            "usable": 37.5,
                            "missing": 2.5,
                        }
                    },
                )
            return "plan"

        stage = SimpleNamespace(
            verification={"minimum_supply_count": minimum_supply_count}
        )
        planner = SimpleNamespace(stage=stage, _goal_compiler=compiler)
        return lambda goal, rate: (
            SolidAssemblyCapabilityPlanner._compile_within_inputs(planner, goal, rate)
        )

    @staticmethod
    def _goal(rate: float):
        from factorio_companion.domain.gameplay import GoalSpec

        return GoalSpec(
            id="g",
            text="",
            title="",
            player_index=1,
            force="player",
            surface="nauvis",
            target_item="inserter",
            target_rate=rate,
        )

    def test_stock_line_is_slowed_to_fit(self) -> None:
        calls: list[float] = []
        plan, rate = self._planner(50, calls)(self._goal(10.0), 10.0)
        self.assertEqual(plan, "plan")
        self.assertEqual(calls, [10.0, 8.9])
        self.assertEqual(rate, 8.9)

    def test_rate_line_reports_the_shortfall(self) -> None:
        from factorio_companion.planning.types import MissingInputError

        with self.assertRaises(MissingInputError):
            self._planner(0, [])(self._goal(10.0), 10.0)


if __name__ == "__main__":
    unittest.main()
