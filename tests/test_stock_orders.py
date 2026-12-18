import copy
import json
import unittest
from dataclasses import replace
from pathlib import Path

from factorio_companion.adapters import ReasonerSupervisorAdapter
from factorio_companion.contracts.errors import MissionEngineError
from factorio_companion.domain.technology import TechnologySpec
from factorio_companion.domain.world import WorldObservation
from factorio_companion.mission_blueprint import MissionBlueprintCompiler
from factorio_companion.models import BridgeEvent, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.ports.supervisor import PlayerOrder
from factorio_companion.reasoners import (
    OPENAI_DECISION_TOOLS,
    ReasonerDecision,
    RuleBasedReasoner,
    _decision_from_tool_call,
    is_mission_request,
)
from factorio_companion.toolbox.catalog_index import CatalogIndex
from factorio_companion.toolbox.interpreter import CatalogReasoner
from factorio_companion.toolbox.stock_orders import (
    StockOrderReasoner,
    resolve_stock_order,
    stock_rate,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "catalog-base-2.0.json"
DATA = json.loads(FIXTURE.read_text(encoding="utf-8"))
INDEX = CatalogIndex(
    PrototypeCatalog.from_dict(DATA["catalog"]),
    [TechnologySpec.from_dict(value) for value in DATA["technologies"]],
)
DEPOT = {"inserter": 300, "transport-belt": 1000, "roboport": 4}


class FakeSource:
    def __init__(self, supply=None):
        self._supply = dict(DEPOT if supply is None else supply)

    def index(self, force):
        return INDEX

    def supply(self, force):
        return dict(self._supply)

    def observe(self, category, force, surface):
        return {"data": {}}


def event(text: str) -> BridgeEvent:
    return BridgeEvent(
        1, "user_order", 0, {"text": text, "force": "player", "surface": "nauvis"}
    )


def decide(text: str, supply=None) -> ReasonerDecision:
    reasoner = CatalogReasoner(
        FakeSource(supply), RuleBasedReasoner(), is_mission_request
    )
    return reasoner.decide(event(text), WorldSnapshot.from_dict({}), [])


def robot_index() -> CatalogIndex:
    """The catalog as a game with the logistic system researched exports it."""

    catalog = copy.copy(INDEX.catalog)
    catalog.entities = {
        **catalog.entities,
        "passive-provider-chest": replace(
            catalog.entities["passive-provider-chest"],
            available=True,
            logistic_mode="passive-provider",
        ),
        "requester-chest": replace(
            catalog.entities["requester-chest"],
            available=True,
            logistic_mode="requester",
        ),
    }
    return CatalogIndex(catalog, INDEX.technologies.values())


def keep(
    items, *, mall=False, robots=False, supply=None, index=None
) -> ReasonerDecision:
    return resolve_stock_order(
        ReasonerDecision(
            "keep_stocked",
            "",
            "",
            "",
            stock_targets=tuple(
                {"item": item, "count": count} for item, count in items
            ),
            stock_mall=mall,
            stock_robots=robots,
        ),
        index or INDEX,
        DEPOT if supply is None else supply,
    )


class StockOrderTests(unittest.TestCase):
    def test_a_stocked_depot_is_answered_not_refused_or_built(self):
        decision = decide("Keep at least 100 inserters in the depot")

        self.assertEqual(decision.intent, "reply")
        self.assertIn("already holds 300", decision.reply)
        self.assertIn("enough", decision.reply)

    def test_a_short_item_becomes_a_supply_registered_line(self):
        decision = decide("Keep my depot stocked with 200 red belts")

        self.assertEqual(decision.intent, "create_mission")
        self.assertEqual(decision.mission_kind, "stock_campaign")
        self.assertEqual(
            decision.stock_targets,
            ({"item": "fast-transport-belt", "count": 200, "rate": 20.0},),
        )
        self.assertEqual(decision.operations, ())
        self.assertFalse(decision.allow_research)

    def test_the_rate_follows_the_stock_level_within_bounds(self):
        self.assertEqual(stock_rate(5), 2.5)
        self.assertEqual(stock_rate(40), 10.0)
        self.assertEqual(stock_rate(200), 20.0)
        self.assertEqual(stock_rate(5000), 30.0)

    def test_only_short_items_are_built_unless_a_mall_is_asked_for(self):
        partial = keep([("inserter", 100), ("fast-transport-belt", 50)])
        self.assertEqual(
            [value["item"] for value in partial.stock_targets],
            ["fast-transport-belt"],
        )
        self.assertIn("already holds 300 inserter", partial.reply)

        mall = keep([("inserter", 100), ("fast-transport-belt", 50)], mall=True)
        self.assertEqual(
            [value["item"] for value in mall.stock_targets],
            ["inserter", "fast-transport-belt"],
        )

    def test_a_robot_mall_always_carries_a_roboport_step(self):
        decision = decide(
            "Set up a bot mall that keeps 50 yellow belts and 50 inserters ready"
        )

        self.assertEqual(decision.mission_kind, "stock_campaign")
        self.assertEqual(
            [value["item"] for value in decision.stock_targets],
            ["transport-belt", "inserter"],
        )
        # One roboport beside the chest each line leaves its product in.
        self.assertEqual(
            [
                (step["entity"], step["count"], step["near"])
                for step in decision.operations
            ],
            [
                ("roboport", 1, "output:transport-belt"),
                ("roboport", 1, "output:inserter"),
            ],
        )
        self.assertIn("roboport", decision.reply)
        self.assertIn("no robots", decision.reply)
        self.assertIn("no passive provider chests", decision.reply)

    def test_a_starter_mall_is_the_building_basics_at_small_rates(self):
        decision = decide("Set up a starter mall")

        self.assertEqual(decision.mission_kind, "stock_campaign")
        self.assertEqual(
            [
                (value["item"], value["count"], value["rate"])
                for value in decision.stock_targets
            ],
            [
                ("transport-belt", 200, 4.0),
                ("underground-belt", 20, 1.0),
                ("inserter", 30, 2.0),
                ("assembling-machine-1", 10, 0.5),
            ],
        )
        self.assertEqual(decision.operations, ())

    def test_a_mall_without_items_still_asks(self):
        self.assertEqual(decide("Set up a mall").intent, "ask_clarifying_question")

    def test_plain_belts_in_a_mall_mean_the_basic_belt(self):
        decision = decide(
            "Set up a bot mall that keeps 50 belts and 50 inserters ready"
        )

        self.assertEqual(
            [value["item"] for value in decision.stock_targets],
            ["transport-belt", "inserter"],
        )

    def test_a_robot_mall_uses_the_depots_provider_chests_and_robots(self):
        decision = keep(
            [("transport-belt", 50), ("inserter", 50)],
            mall=True,
            robots=True,
            supply={
                **DEPOT,
                "passive-provider-chest": 20,
                "requester-chest": 20,
                "logistic-robot": 50,
            },
            index=robot_index(),
        )

        self.assertEqual(
            [value.get("output_chest") for value in decision.stock_targets],
            ["passive-provider-chest", "passive-provider-chest"],
        )
        self.assertIn("passive provider chest", decision.reply)
        self.assertIn("logistic robots", decision.reply)

    def test_roboports_are_limited_to_what_the_depot_holds(self):
        decision = keep(
            [("transport-belt", 50), ("inserter", 50)],
            mall=True,
            robots=True,
            supply={**DEPOT, "roboport": 1},
        )

        self.assertEqual(len(decision.operations), 1)

    def test_one_provider_chest_is_not_enough_for_two_lines(self):
        decision = keep(
            [("transport-belt", 50), ("inserter", 50)],
            mall=True,
            robots=True,
            supply={**DEPOT, "passive-provider-chest": 1},
            index=robot_index(),
        )

        self.assertEqual(
            [value.get("output_chest") for value in decision.stock_targets],
            [None, None],
        )

    def test_a_robot_mall_without_a_roboport_is_refused_by_name(self):
        decision = keep(
            [("inserter", 50)], mall=True, robots=True, supply={"inserter": 300}
        )

        self.assertEqual(decision.intent, "refuse")
        self.assertEqual(decision.missing_capability, "missing material: roboport")

    def test_unclear_unknown_and_locked_items_end_honestly(self):
        ambiguous = decide("Set up a mall that keeps 50 circuits ready")
        self.assertEqual(ambiguous.intent, "ask_clarifying_question")

        unknown = keep([("flux capacitor", 10)])
        self.assertEqual(unknown.intent, "refuse")
        self.assertIn("flux capacitor", unknown.reply)

        locked = keep([("processing-unit", 10)])
        self.assertEqual(locked.intent, "refuse")
        self.assertIn("locked recipe", locked.missing_capability)

        self.assertEqual(keep([]).intent, "ask_clarifying_question")
        self.assertEqual(keep([("inserter", 0)]).intent, "ask_clarifying_question")

    def test_a_mall_with_no_items_gets_one_question(self):
        self.assertEqual(decide("Build a mall").intent, "ask_clarifying_question")


class ModelStockOrderTests(unittest.TestCase):
    def test_the_model_is_offered_keep_stocked(self):
        names = {tool["name"] for tool in OPENAI_DECISION_TOOLS}
        self.assertIn("keep_stocked", names)

        data = _decision_from_tool_call(
            "keep_stocked",
            json.dumps(
                {
                    "title": "Inserters",
                    "items": [{"item": "inserter", "count": 100}],
                    "mall": False,
                    "robots": True,
                }
            ),
        )
        decision = ReasonerDecision.from_dict(data)

        self.assertEqual(decision.intent, "keep_stocked")
        self.assertEqual(decision.stock_targets, ({"item": "inserter", "count": 100},))
        self.assertFalse(decision.stock_mall)
        self.assertTrue(decision.stock_robots)

    def test_a_model_stock_order_is_resolved_against_the_live_depot(self):
        class Model:
            def __init__(self, decision):
                self.decision = decision

            def decide(self, event, snapshot, active_executions):
                return self.decision

        asked = ReasonerDecision(
            "keep_stocked",
            "",
            "",
            "",
            stock_targets=({"item": "inserter", "count": 100},),
        )
        resolved = StockOrderReasoner(Model(asked), FakeSource()).decide(
            event("Keep at least 100 inserters in the depot"),
            WorldSnapshot.from_dict({}),
            [],
        )
        self.assertEqual(resolved.intent, "reply")
        self.assertIn("300", resolved.reply)

        other = ReasonerDecision("reply", "Hello.", "", "")
        self.assertIs(
            StockOrderReasoner(Model(other), FakeSource()).decide(
                event("hi"), WorldSnapshot.from_dict({}), []
            ),
            other,
        )

    def test_a_rate_only_plan_for_a_stock_level_becomes_a_stock_order(self):
        class Model:
            def __init__(self, decision):
                self.decision = decision

            def decide(self, event, snapshot, active_executions):
                return self.decision

        # A model that plans a production line promises "until the depot
        # holds 200", but a line is verified by its rate alone.
        planned = ReasonerDecision(
            "create_goal",
            "I'll build a line and stop it when the depot holds 200.",
            "procedural",
            "Keep 200 fast transport belts stocked",
            target_item="fast-transport-belt",
            target_rate=20.0,
        )

        def resolve(text, decision=planned, supply=None):
            return StockOrderReasoner(Model(decision), FakeSource(supply)).decide(
                event(text), WorldSnapshot.from_dict({}), []
            )

        resolved = resolve("Keep my depot stocked with 200 red belts")
        self.assertEqual(resolved.intent, "create_mission")
        self.assertEqual(resolved.mission_kind, "stock_campaign")
        self.assertEqual(
            resolved.stock_targets,
            ({"item": "fast-transport-belt", "count": 200, "rate": 20.0},),
        )
        # A level the depot already holds is answered, not built again.
        stocked = resolve(
            "Keep my depot stocked with 200 red belts",
            supply={"fast-transport-belt": 250},
        )
        self.assertEqual(stocked.intent, "reply")
        # A rate request and an item nobody can name stay the model's.
        self.assertIs(resolve("Build 20 red belts per minute"), planned)
        self.assertIs(resolve("Keep 20 red belts per minute coming"), planned)
        unnamed = ReasonerDecision("create_goal", "On it.", "procedural", "Stock")
        self.assertIs(resolve("Keep 200 widgets in the depot", unnamed), unnamed)

    def test_an_unresolved_stock_order_never_reads_as_done(self):
        class Model:
            def decide(self, event, snapshot, active_executions):
                return ReasonerDecision("keep_stocked", "", "", "")

        result = ReasonerSupervisorAdapter(Model()).interpret(
            PlayerOrder("Keep 100 inserters", 1, "player", "nauvis", order_id=7),
            WorldObservation(tick=1, force="player", surface="nauvis"),
        )

        self.assertEqual(result.outcome, "refusal")
        self.assertEqual(result.missing_capability, "standing stock orders")


class StockMissionTests(unittest.TestCase):
    def test_every_promised_part_is_its_own_stage(self):
        decision = decide(
            "Set up a bot mall that keeps 50 yellow belts and 50 inserters ready"
        )

        stages = MissionBlueprintCompiler()._stages(decision, "mission-1", ())

        # The roboports come last: they stand beside the chests the lines
        # register, which do not exist before the lines are built.
        self.assertEqual(
            [stage.id for stage in stages],
            [
                "stage-010-stock-transport-belt",
                "stage-020-stock-inserter",
                "stage-030-mall-placement",
            ],
        )
        self.assertEqual(stages[2].verification["domain"], "composed-operations")
        self.assertEqual(stages[2].verification["operations"][0]["entity"], "roboport")
        self.assertTrue(stages[2].verification["load_robots"])
        self.assertEqual(stages[2].dependencies, ("stage-020-stock-inserter",))
        self.assertEqual(
            stages[1].verification,
            {
                "domain": "solid-assembly",
                "target_item": "inserter",
                "target_rate_per_minute": 10.0,
                "register_supply": True,
                "minimum_supply_count": 50,
            },
        )

    def test_a_provider_chest_reaches_the_line_stage_and_the_budget(self):
        decision = keep(
            [("transport-belt", 50)],
            mall=True,
            robots=True,
            supply={**DEPOT, "passive-provider-chest": 20, "logistic-robot": 50},
            index=robot_index(),
        )

        stages = MissionBlueprintCompiler()._stages(decision, "mission-1", ())
        budget = MissionBlueprintCompiler._material_budget(decision, DATA["catalog"])

        self.assertEqual(
            stages[0].verification["output_chest"], "passive-provider-chest"
        )
        self.assertGreater(budget["passive-provider-chest"], 0)
        self.assertEqual(budget["logistic-robot"], 50)

    def test_the_roboport_is_inside_the_mission_budget(self):
        decision = decide(
            "Set up a bot mall that keeps 50 yellow belts and 50 inserters ready"
        )

        budget = MissionBlueprintCompiler._material_budget(decision, DATA["catalog"])

        self.assertEqual(budget["roboport"], 2)
        self.assertGreater(budget["assembling-machine-1"], 0)

    def test_an_empty_stock_mission_is_rejected(self):
        empty = ReasonerDecision(
            "create_mission", "", "", "", mission_kind="stock_campaign"
        )
        with self.assertRaises(MissionEngineError):
            MissionBlueprintCompiler()._stages(empty, "mission-1", ())


class SteadyStateVerificationTests(unittest.TestCase):
    def test_the_mod_keeps_measuring_while_buffers_fill(self):
        source = (
            ROOT / "mods" / "factorio-companion_2.0.0" / "fc" / "verification.lua"
        ).read_text(encoding="utf-8")

        self.assertIn("function verification_buffers_filling(", source)
        self.assertIn("intermediate buffers are still filling", source)
        self.assertIn("elapsed_total < deadline_ticks * 3", source)


if __name__ == "__main__":
    unittest.main()
