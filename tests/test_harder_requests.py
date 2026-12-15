"""Gaps the v1 benchmark found: several jobs in one message, vehicles, a small
stock of a modded item, mod names that differ from the name on screen, and a
rail outpost on a patch with no room to spare."""

import copy
import json
import unittest
from pathlib import Path
from typing import Any

from factorio_companion.adapters import ReasonerSupervisorAdapter
from factorio_companion.adapters.site_work import SiteWorkStager
from factorio_companion.contracts import decode_action, encode_action
from factorio_companion.domain.actions import Point
from factorio_companion.domain.factory_model import (
    AmmoItem,
    FactoryEntity,
    FactoryModel,
    FactoryScan,
    SiteOperation,
    SupplyDepot,
)
from factorio_companion.domain.orders import SiteOrder, parse_site_order
from factorio_companion.domain.technology import TechnologySpec
from factorio_companion.domain.world import WorldObservation
from factorio_companion.mission_blueprint import MissionBlueprintCompiler
from factorio_companion.models import (
    BridgeEvent,
    PlayerSnapshot,
    Position,
    WorldSnapshot,
)
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.planning.site_work import (
    FUEL_PER_VEHICLE,
    SiteWorkPlanner,
    SiteWorkRefusal,
    SiteWorkRequest,
)
from factorio_companion.ports.supervisor import PlayerOrder
from factorio_companion.rail.resources import RailResourcePlanner
from factorio_companion.rail.types import PatchTooSmall, RailServiceGeometry
from factorio_companion.reasoners import (
    OPENAI_DECISION_TOOLS,
    OpenAIReasoner,
    ReasonerDecision,
    RuleBasedReasoner,
    _decision_from_tool_call,
    is_mission_request,
)
from factorio_companion.toolbox.catalog_index import CatalogIndex
from factorio_companion.toolbox.interpreter import (
    UNRECOGNIZED_REPLY,
    CatalogReasoner,
    split_candidates,
)
from factorio_companion.toolbox.stock_orders import stock_rate
from factorio_companion.toolbox.tools import catalog_tool_handlers

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "catalog-base-2.0.json"
DATA = json.loads(FIXTURE.read_text(encoding="utf-8"))
MOD = ROOT / "mods" / "factorio-companion_2.0.0" / "fc"


def index_with(*, items=(), entities=()) -> CatalogIndex:
    data = copy.deepcopy(DATA)
    data["catalog"]["items"].extend(items)
    data["catalog"]["entities"].extend(entities)
    return CatalogIndex(
        PrototypeCatalog.from_dict(data["catalog"]),
        [TechnologySpec.from_dict(value) for value in data["technologies"]],
    )


INDEX = index_with()


def modded_index() -> CatalogIndex:
    """The base catalog plus AAI's Zone Scanner, whose prototype is zone-scan."""

    radar = next(
        value for value in DATA["catalog"]["entities"] if value["name"] == "radar"
    )
    radar_item = next(
        value for value in DATA["catalog"]["items"] if value["name"] == "radar"
    )
    return index_with(
        items=[{**radar_item, "name": "zone-scan"}],
        entities=[{**radar, "name": "zone-scan", "item": "zone-scan"}],
    )


class FakeSource:
    def __init__(self, supply=None, index=None):
        self._supply = dict(supply or {})
        self._index = index or INDEX

    def inputs(self, force):
        return set()

    def index(self, force):
        return self._index

    def supply(self, force):
        return dict(self._supply)

    def observe(self, category, force, surface):
        return {"data": {}}


def offline(supply=None, index=None) -> CatalogReasoner:
    return CatalogReasoner(
        FakeSource(supply, index), RuleBasedReasoner(), is_mission_request
    )


def decide(text: str, supply=None, index=None) -> ReasonerDecision:
    event = BridgeEvent(
        1, "user_order", 0, {"text": text, "force": "player", "surface": "nauvis"}
    )
    return offline(supply, index).decide(event, WorldSnapshot.from_dict({}), [])


class SplittingTests(unittest.TestCase):
    def test_two_site_jobs_become_two_requests(self):
        decision = decide(
            "Upgrade the yellow belts to red belts and clear out the old stone "
            "furnaces"
        )
        self.assertEqual(decision.intent, "several_requests")
        self.assertEqual(
            decision.parts,
            (
                "Upgrade the yellow belts to red belts",
                "clear out the old stone furnaces",
            ),
        )

    def test_three_jobs_in_a_list_are_all_kept(self):
        decision = decide(
            "Repair the damaged walls, put ammunition in my gun turrets and "
            "clear out the old stone furnaces"
        )
        self.assertEqual(decision.intent, "several_requests")
        self.assertEqual(len(decision.parts), 3)
        self.assertEqual(
            [parse_site_order(part).operation for part in decision.parts],
            ["repair", "load_ammo", "remove"],
        )

    def test_a_build_and_a_question_are_split_at_the_sentence(self):
        decision = decide(
            "Build 120 iron gear wheels a minute. Also, what do I need to make "
            "an electric engine unit?"
        )
        self.assertEqual(decision.intent, "several_requests")
        self.assertEqual(
            decision.parts[1], "what do I need to make an electric engine unit?"
        )

    def test_two_rates_joined_by_and_are_two_lines(self):
        decision = decide(
            "I need 60 red science per minute and another 60 iron gear wheels "
            "per minute on top"
        )
        self.assertEqual(decision.intent, "several_requests")
        self.assertEqual(len(decision.parts), 2)

    def test_a_refused_part_does_not_swallow_the_rest(self):
        decision = decide(
            "Go and kill the biter nest east of the base, and repair the "
            "damaged walls while you're at it"
        )
        self.assertEqual(decision.intent, "several_requests")
        self.assertEqual(decision.parts[1], "repair the damaged walls")

    def test_a_later_part_borrows_the_verb(self):
        decision = decide(
            "Place 2 radars and 4 lamps", supply={"radar": 5, "small-lamp": 5}
        )
        self.assertEqual(decision.intent, "several_requests")
        self.assertEqual(decision.parts, ("Place 2 radars", "Place 4 lamps"))

    def test_one_request_that_contains_and_stays_whole(self):
        fortify = decide(
            "Wall and turret the west side of my base",
            supply={"stone-wall": 100, "gun-turret": 10},
        )
        self.assertEqual(fortify.mission_kind, "composed_operations")
        rail = decide(
            "We have large deposits of copper and iron up north, can you set up "
            "a rail depot and mine to collect them?"
        )
        self.assertEqual(rail.mission_kind, "rail_outpost")
        plan_only = decide(
            "I want 60 red science per minute, but don't build anything yet, "
            "just tell me the plan"
        )
        self.assertEqual(plan_only.intent, "create_mission")

    def test_an_unreadable_message_still_gets_the_one_question(self):
        decision = decide("do the thing and the other thing")
        self.assertEqual(decision.intent, "ask_clarifying_question")
        self.assertEqual(decision.reply, UNRECOGNIZED_REPLY)

    def test_a_greeting_in_front_is_not_a_request(self):
        self.assertEqual(decide("Hello, what can you do?").intent, "reply")

    def test_candidates_run_from_the_coarsest_cut_to_the_finest(self):
        self.assertEqual(
            split_candidates("Do a and b, then c"),
            [["Do a and b", "c"], ["Do a", "b", "c"]],
        )

    def test_the_model_has_a_tool_for_several_jobs(self):
        self.assertIn(
            "several_requests", {tool["name"] for tool in OPENAI_DECISION_TOOLS}
        )
        data = _decision_from_tool_call(
            "several_requests",
            json.dumps({"reply": "", "requests": ["repair the walls", " "]}),
        )
        decision = ReasonerDecision.from_dict(data)
        self.assertEqual(decision.intent, "several_requests")
        self.assertEqual(decision.parts, ("repair the walls",))


class ScriptedReasoner:
    """Answers each text with the decision registered for it."""

    def __init__(self, decisions: dict[str, ReasonerDecision]):
        self.decisions = decisions
        self.asked: list[str] = []

    def decide(self, event, snapshot, active_executions=None):
        text = str(event.payload["text"])
        self.asked.append(text)
        return self.decisions[text]


class RecordingSiteStager:
    def __init__(self):
        self.calls: list[tuple[int, str, str]] = []

    def stage(self, order, *, operation, target="", radius=0.0, upgrade_to=""):
        self.calls.append((order.order_id, operation, target))
        return f"{operation} {target} staged as plan {order.order_id}."


class RecordingMissionStager:
    def __init__(self):
        self.staged: list[tuple[int, ReasonerDecision]] = []

    def stage_from_decision(self, event, snapshot, decision):
        self.staged.append((event.id, decision))
        return object()


def site(operation: str, target: str) -> ReasonerDecision:
    return ReasonerDecision(
        "site_work", "ok", "", "", 1.0, site_operation=operation, site_target=target
    )


def line(item: str, rate: float) -> ReasonerDecision:
    return ReasonerDecision(
        "create_mission",
        f"I'll plan a line for {rate:g} {item} per minute.",
        "",
        f"{rate:g} {item}",
        0.9,
        mission_kind="production_campaign",
        completion_target=item,
        completion_amount=rate,
        allow_research=False,
    )


def several(*parts: str, reply: str = "") -> ReasonerDecision:
    return ReasonerDecision("several_requests", reply, "", "", 1.0, parts=parts)


def supervise(decisions: dict[str, ReasonerDecision]):
    reasoner = ScriptedReasoner(decisions)
    sites = RecordingSiteStager()
    missions = RecordingMissionStager()
    supervisor = ReasonerSupervisorAdapter(
        reasoner, mission_stager=missions, site_work_stager=sites
    )
    result = supervisor.interpret(
        PlayerOrder("everything", 1, "player", "nauvis", order_id=7),
        WorldObservation(100, "player", "nauvis"),
    )
    return result, reasoner, sites, missions


class SeveralRequestsSupervisionTests(unittest.TestCase):
    def test_every_site_job_is_staged_under_its_own_id(self):
        result, reasoner, sites, _ = supervise(
            {
                "everything": several("upgrade belts", "remove furnaces"),
                "upgrade belts": site("upgrade", "belts"),
                "remove furnaces": site("remove", "furnaces"),
            }
        )
        self.assertEqual(
            reasoner.asked, ["everything", "upgrade belts", "remove furnaces"]
        )
        self.assertEqual(
            [(operation, target) for _, operation, target in sites.calls],
            [("upgrade", "belts"), ("remove", "furnaces")],
        )
        identifiers = [order_id for order_id, _, _ in sites.calls]
        self.assertEqual(len(set(identifiers)), 2)
        self.assertNotIn(7, identifiers)
        self.assertEqual(result.outcome, "proposal")
        self.assertIn("upgrade belts staged", result.reply)
        self.assertIn("remove furnaces staged", result.reply)

    def test_a_refused_part_is_said_and_the_rest_is_done(self):
        result, _, sites, _ = supervise(
            {
                "everything": several("kill the nest", "repair walls"),
                "kill the nest": ReasonerDecision(
                    "refuse",
                    "I don't fight.",
                    "",
                    "",
                    1.0,
                    missing_capability="autonomous combat",
                ),
                "repair walls": site("repair", "walls"),
            }
        )
        self.assertEqual(len(sites.calls), 1)
        self.assertEqual(result.outcome, "proposal")
        self.assertIn("I don't fight.", result.reply)
        self.assertEqual(result.missing_capability, "")

    def test_what_the_model_settled_itself_leads_the_reply(self):
        result, _, _, _ = supervise(
            {
                "everything": several(
                    "repair walls", "load turrets", reply="An engine needs gears."
                ),
                "repair walls": site("repair", "walls"),
                "load turrets": site("load_ammo", "turrets"),
            }
        )
        self.assertTrue(result.reply.startswith("An engine needs gears."))

    def test_two_lines_become_one_mission_built_in_turn(self):
        result, _, _, missions = supervise(
            {
                "everything": several("science", "gears"),
                "science": line("automation-science-pack", 60),
                "gears": line("iron-gear-wheel", 60),
            }
        )
        self.assertEqual(len(missions.staged), 1)
        decision = missions.staged[0][1]
        self.assertEqual(decision.completion_target, "automation-science-pack")
        self.assertEqual(decision.extra_targets, (("iron-gear-wheel", 60),))
        self.assertEqual(result.outcome, "proposal")
        self.assertIn("iron gear wheel", result.reply)

        stages = MissionBlueprintCompiler()._stages(decision, "mission-1", ())
        self.assertEqual(
            [stage.id for stage in stages],
            ["stage-010-production", "stage-020-production-iron-gear-wheel"],
        )
        self.assertEqual(stages[1].dependencies, (stages[0].id,))
        self.assertEqual(stages[1].verification["target_item"], "iron-gear-wheel")
        self.assertEqual(stages[1].verification["target_rate_per_minute"], 60.0)

    def test_two_answers_end_as_an_answer(self):
        result, _, _, _ = supervise(
            {
                "everything": several("q1", "q2"),
                "q1": ReasonerDecision("reply", "Lubricant.", "", "", 1.0),
                "q2": ReasonerDecision("reply", "Plastic.", "", "", 1.0),
            }
        )
        self.assertEqual(result.outcome, "reply")
        self.assertEqual(result.reply, "Lubricant. Plastic.")

    def test_only_refusals_end_as_a_refusal_that_names_them(self):
        refuse = ReasonerDecision(
            "refuse", "No.", "", "", 1.0, missing_capability="autonomous combat"
        )
        result, _, _, _ = supervise(
            {"everything": several("a", "b"), "a": refuse, "b": refuse}
        )
        self.assertEqual(result.outcome, "refusal")
        self.assertIn("autonomous combat", result.missing_capability)

    def test_jobs_past_the_limit_are_named_not_dropped_in_silence(self):
        parts = [f"job {number}" for number in range(1, 7)]
        decisions = {part: site("repair", part) for part in parts}
        decisions["everything"] = several(*parts)
        result, _, sites, _ = supervise(decisions)
        self.assertEqual(len(sites.calls), 4)
        self.assertIn("job 5; job 6", result.reply)

    def test_one_rail_outpost_split_per_ore_is_one_mission(self):
        def rail(ore: str) -> ReasonerDecision:
            return ReasonerDecision(
                "create_mission",
                f"I'll plan a rail outpost for {ore}.",
                "",
                f"{ore} rail outpost",
                0.9,
                mission_kind="rail_outpost",
            )

        result, _, _, missions = supervise(
            {
                "everything": several("rail the iron", "rail the copper"),
                "rail the iron": rail("iron"),
                "rail the copper": rail("copper"),
            }
        )
        self.assertEqual(len(missions.staged), 1)
        self.assertNotIn("one mission per message", result.reply)

    def test_a_part_that_splits_again_gets_a_question(self):
        result, _, sites, _ = supervise(
            {
                "everything": several("a", "b"),
                "a": several("c", "d"),
                "b": site("repair", "walls"),
            }
        )
        self.assertEqual(len(sites.calls), 1)
        self.assertIn("Ask for it on its own", result.reply)


class ModNameTests(unittest.TestCase):
    def test_the_name_on_screen_finds_the_shorter_prototype_name(self):
        index = modded_index()
        resolution = index.resolve("zone scanner")
        self.assertEqual(resolution.name, "zone-scan")
        self.assertGreaterEqual(index.search("zone scanners")[0].score, 90)

    def test_an_exact_name_still_beats_a_stem_match(self):
        index = modded_index()
        self.assertEqual(index.search("radar")[0].name, "radar")
        self.assertEqual(index.resolve("inserter").name, "inserter")
        self.assertFalse(index.resolve("flux capacitors").found)

    def test_placing_by_the_name_on_screen_works_offline(self):
        decision = decide(
            "Place a zone scanner beside the depot",
            supply={"zone-scan": 2},
            index=modded_index(),
        )
        self.assertEqual(decision.mission_kind, "composed_operations")
        self.assertEqual(decision.operations[0]["entity"], "zone-scan")

    def test_a_search_with_no_close_match_offers_similar_names(self):
        index = modded_index()
        search = catalog_tool_handlers(lambda force: index)["search_catalog"]

        class Context:
            force = "player"

        found = search({"query": "zone scanner"}, Context())
        self.assertEqual(found["matches"][0]["name"], "zone-scan")
        self.assertNotIn("similar_names", found)
        missed = search({"query": "zone mapper"}, Context())
        self.assertEqual(missed["matches"], [])
        self.assertIn(
            "zone-scan", [value["name"] for value in missed["similar_names"]]
        )


class SmallStockTests(unittest.TestCase):
    def test_a_handful_is_a_small_line(self):
        self.assertEqual(stock_rate(2), 1.0)
        self.assertEqual(stock_rate(1), 1.0)
        self.assertEqual(stock_rate(10), 5.0)

    def test_larger_levels_keep_their_rate(self):
        self.assertEqual(stock_rate(20), 10.0)
        self.assertEqual(stock_rate(50), 10.0)
        self.assertEqual(stock_rate(200), 20.0)
        self.assertEqual(stock_rate(5000), 30.0)


DEPOT = SupplyDepot(40, "steel-chest", Point(0.5, 0.5))
FUELS = (
    AmmoItem("coal", "chemical", 200),
    AmmoItem("wood", "chemical", 10),
    AmmoItem("uranium-fuel-cell", "nuclear", 50),
)


def hauler(unit_number: int, x: float, **extra: Any) -> FactoryEntity:
    return FactoryEntity(
        unit_number,
        "vehicle-hauler",
        "car",
        Point(x, 0.5),
        fuel_categories=("chemical",),
        **extra,
    )


def vehicle_scan(*entities: FactoryEntity, fuel=FUELS) -> FactoryScan:
    return FactoryScan(
        surface="nauvis",
        force="player",
        center=Point(0, 0),
        radius=64,
        tick=600,
        entities=tuple(entities),
        fuel_items=fuel,
    )


def refuel_request(**extra: Any) -> SiteWorkRequest:
    values: dict[str, Any] = {
        "operation": SiteOperation.LOAD_FUEL,
        "request_id": "7",
        "player_index": 1,
        "force": "player",
        "surface": "nauvis",
        "center": Point(0, 0),
    }
    values.update(extra)
    return SiteWorkRequest(**values)


class RefuelTests(unittest.TestCase):
    def test_refuel_orders_are_recognized(self):
        self.assertEqual(
            parse_site_order("Refuel my haulers"), SiteOrder("refuel", "haulers")
        )
        self.assertEqual(
            parse_site_order("put coal in my cars"), SiteOrder("refuel", "cars")
        )
        self.assertEqual(
            parse_site_order("refuel the vehicles within 40 tiles"),
            SiteOrder("refuel", "vehicles", 40.0),
        )
        self.assertIsNone(parse_site_order("Make 30 solid fuel per minute"))
        self.assertIsNone(parse_site_order("How do I refuel my car?"))

    def test_the_offline_reasoner_sends_refuelling_to_site_work(self):
        decision = decide("Refuel my haulers")
        self.assertEqual(decision.intent, "site_work")
        self.assertEqual(decision.site_operation, "refuel")
        self.assertEqual(decision.site_target, "haulers")

    def test_empty_vehicles_get_the_fuel_the_depot_holds_most_of(self):
        outcome = SiteWorkPlanner().compile(
            refuel_request(target="haulers"),
            vehicle_scan(
                hauler(1, 8.5),
                hauler(2, 16.5, fuel_count=5, fuel_name="wood"),
                hauler(3, 24.5, fuel_count=FUEL_PER_VEHICLE, fuel_name="coal"),
            ),
            (DEPOT,),
        )
        loads = [a for a in outcome.plan.actions if a.type == "load_ammo"]
        self.assertEqual(
            [
                (a.payload["unit_number"], a.payload["item"], a.payload["count"])
                for a in loads
            ],
            [(1, "coal", 20), (2, "wood", 10)],
        )
        self.assertTrue(all(a.payload["slot"] == "fuel" for a in loads))
        self.assertEqual(outcome.plan.required_items, {"coal": 20, "wood": 10})
        self.assertIn("Refuel 2 vehicle-hauler", outcome.plan.summary)
        self.assertEqual(outcome.skipped, ("1 x vehicle-hauler (already fuelled)",))
        self.assertEqual(outcome.plan.actions[-1].type, "stow_materials")

    def test_any_vehicle_word_covers_modded_vehicles(self):
        for target in ("vehicles", "", "hauler"):
            outcome = SiteWorkPlanner().compile(
                refuel_request(target=target), vehicle_scan(hauler(1, 8.5)), (DEPOT,)
            )
            self.assertEqual(outcome.total, 1)

    def test_refuel_refusals_say_what_is_missing(self):
        with self.assertRaisesRegex(SiteWorkRefusal, "holds no fuel"):
            SiteWorkPlanner().compile(
                refuel_request(),
                vehicle_scan(hauler(1, 8.5), fuel=(AmmoItem("coal", "chemical", 0),)),
                (DEPOT,),
            )
        with self.assertRaisesRegex(SiteWorkRefusal, "already fuelled"):
            SiteWorkPlanner().compile(
                refuel_request(),
                vehicle_scan(hauler(1, 8.5, fuel_count=FUEL_PER_VEHICLE)),
                (DEPOT,),
            )
        with self.assertRaisesRegex(SiteWorkRefusal, "no haulers that burns fuel"):
            SiteWorkPlanner().compile(
                refuel_request(target="haulers"), vehicle_scan(), (DEPOT,)
            )

    def test_the_stager_scans_for_vehicles(self):
        class Bridge:
            modes: list[str] = []
            staged: list[Any] = []

            def factory_scan(self, surface, force, center, radius, *, mode="all"):
                self.modes.append(mode)
                return vehicle_scan(hauler(1, 8.5))

            def factory_model(self, surface, force, center, radius=96):
                return FactoryModel(
                    surface=surface,
                    force=force,
                    center=Point(center["x"], center["y"]),
                    radius=radius,
                    tick=1,
                    supply_depots=(DEPOT,),
                )

            def stage_plan(self, plan):
                self.staged.append(plan)
                return {"plan": {"id": plan.plan_id}}

        bridge = Bridge()
        reply = SiteWorkStager(bridge).stage(
            PlayerOrder("Refuel my haulers", 1, "player", "nauvis", order_id=9),
            operation="refuel",
            target="haulers",
        )
        self.assertEqual(bridge.modes, ["vehicles"])
        self.assertEqual(bridge.staged[0].plan_id, "fc-site-refuel-9")
        self.assertIn("Needs 20 coal", reply)

    def test_the_fuel_slot_survives_the_action_codec(self):
        outcome = SiteWorkPlanner().compile(
            refuel_request(), vehicle_scan(hauler(1, 8.5)), (DEPOT,)
        )
        action = next(a for a in outcome.plan.actions if a.type == "load_ammo")
        wire = {
            "id": action.id,
            "type": action.type,
            "payload": dict(action.payload),
            "depends_on": [],
            "idempotency_key": action.idempotency_key,
        }
        self.assertEqual(encode_action(decode_action(wire))["payload"]["slot"], "fuel")

    def test_wire_fuel_fields_are_read(self):
        entity = FactoryEntity.from_wire(
            {
                "unit_number": 3,
                "name": "vehicle-hauler",
                "type": "car",
                "position": {"x": 1, "y": 2},
                "fuel_count": 4,
                "fuel_name": "coal",
                "fuel_categories": ["chemical"],
            }
        )
        self.assertEqual(
            (entity.fuel_count, entity.fuel_name, entity.fuel_categories),
            (4, "coal", ("chemical",)),
        )
        scanned = FactoryScan.from_wire(
            {"fuel_items": [{"name": "coal", "category": "chemical", "stock": 7}]},
            [],
        )
        self.assertEqual(scanned.fuel_items, (AmmoItem("coal", "chemical", 7),))

    def test_a_fuel_in_several_categories_fits_any_of_them(self):
        # Factorio 2.1 lists every category an item burns in.
        scanned = FactoryScan.from_wire(
            {
                "fuel_items": [
                    {
                        "name": "processed-fuel",
                        "category": "chemical",
                        "categories": ["chemical", "vehicle-fuel"],
                        "stock": 40,
                    }
                ]
            },
            [],
        )
        fuel = scanned.fuel_items[0]
        self.assertTrue(fuel.fits(("vehicle-fuel",)))
        self.assertFalse(fuel.fits(("nuclear",)))
        outcome = SiteWorkPlanner().compile(
            refuel_request(),
            vehicle_scan(
                FactoryEntity(
                    1,
                    "vehicle-hauler",
                    "car",
                    Point(8.5, 0.5),
                    fuel_categories=("vehicle-fuel",),
                ),
                fuel=scanned.fuel_items,
            ),
            (DEPOT,),
        )
        self.assertEqual(dict(outcome.plan.required_items), {"processed-fuel": 20})

    def test_the_mod_reads_fuel_categories_the_2_1_way(self):
        model = (MOD / "factory_model.lua").read_text(encoding="utf-8")
        self.assertIn("item_fuel_categories(prototype)", model)

    def test_the_mod_scans_vehicles_and_fills_the_fuel_slot(self):
        model = (MOD / "factory_model.lua").read_text(encoding="utf-8")
        self.assertIn('mode ~= "vehicles"', model)
        self.assertIn("fuel_items_in_depots", model)
        self.assertIn("record.fuel_categories", model)
        work = (MOD / "site_work.lua").read_text(encoding="utf-8")
        self.assertIn("mission_api.load_step_inventory", work)
        self.assertIn("get_fuel_inventory", work)

    def test_the_model_is_offered_refuel(self):
        tool = next(t for t in OPENAI_DECISION_TOOLS if t["name"] == "site_work")
        self.assertIn(
            "refuel", tool["parameters"]["properties"]["operation"]["enum"]
        )


class FarRemovalTests(unittest.TestCase):
    def _stage(self, target: str, radius: float = 0.0):
        class Bridge:
            def __init__(self):
                self.radii: list[float] = []
                self.staged: list[Any] = []

            def factory_scan(self, surface, force, center, radius, *, mode="all"):
                self.radii.append(radius)
                furnace = FactoryEntity(
                    unit_number=5,
                    name="stone-furnace",
                    type="furnace",
                    position=Point(15.0, 0.0),
                    minable=True,
                )
                return FactoryScan(
                    surface="nauvis",
                    force="player",
                    center=Point(0.0, 0.0),
                    radius=radius,
                    tick=1,
                    entities=(furnace,) if radius >= 15 else (),
                )

            def factory_model(self, surface, force, center, radius=96):
                return FactoryModel(
                    surface=surface,
                    force=force,
                    center=Point(center["x"], center["y"]),
                    radius=radius,
                    tick=1,
                    supply_depots=(DEPOT,),
                )

            def stage_plan(self, plan):
                self.staged.append(plan)
                return {"plan": {"id": plan.plan_id}}

        bridge = Bridge()
        reply = SiteWorkStager(bridge).stage(
            PlayerOrder("Clear them", 1, "player", "nauvis", order_id=4),
            operation="remove",
            target=target,
            radius=radius,
        )
        return bridge, str(reply)

    def test_a_named_removal_looks_further_when_nothing_is_close(self):
        bridge, reply = self._stage("stone-furnace")
        self.assertEqual(bridge.radii, [8.0, 32.0])
        self.assertEqual(len(bridge.staged), 1)
        self.assertIn("within 32 tiles", reply)

    def test_removing_everything_never_widens(self):
        bridge, _ = self._stage("everything")
        self.assertEqual(bridge.radii, [8.0])
        self.assertEqual(bridge.staged, [])

    def test_a_radius_the_player_gave_is_kept(self):
        bridge, _ = self._stage("stone-furnace", radius=10.0)
        self.assertEqual(bridge.radii, [10.0])
        self.assertEqual(bridge.staged, [])


class CombatWithVehiclesTests(unittest.TestCase):
    def test_sending_vehicles_at_a_nest_is_still_combat(self):
        decision = decide(
            "Send my chaingunners to wipe out the biter nest to the east"
        )
        self.assertEqual(decision.intent, "refuse")
        self.assertEqual(decision.missing_capability, "autonomous combat")
        self.assertIn("fight", decision.reply)


class FailingToolTests(unittest.TestCase):
    def test_a_read_tool_that_raises_does_not_end_the_model_turn(self):
        class Stub(OpenAIReasoner):
            def __init__(self, responses, executor):
                super().__init__("test-key", tool_executor=executor)
                self.responses = list(responses)
                self.requests: list[dict[str, Any]] = []

            def _post_response(self, payload):
                self.requests.append(payload)
                return self.responses.pop(0)

        def broken(name, arguments):
            raise RuntimeError("bridge exploded")

        reasoner = Stub(
            [
                {
                    "output": [
                        {
                            "type": "function_call",
                            "name": "inspect_factory",
                            "call_id": "call-1",
                            "arguments": json.dumps(
                                {
                                    "player_index": 1,
                                    "force": "player",
                                    "surface": "nauvis",
                                }
                            ),
                        }
                    ]
                },
                {
                    "output": [
                        {
                            "type": "function_call",
                            "name": "site_work",
                            "call_id": "call-2",
                            "arguments": json.dumps(
                                {
                                    "reply": "Refuelling.",
                                    "operation": "refuel",
                                    "target": "haulers",
                                    "radius": 0,
                                    "upgrade_to": "",
                                }
                            ),
                        }
                    ]
                },
            ],
            broken,
        )
        event = BridgeEvent.from_dict(
            {"id": 1, "type": "user_order", "player_index": 1, "text": "refuel"}
        )
        snapshot = WorldSnapshot(
            1, [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))]
        )
        decision = reasoner.decide(event, snapshot, [])
        self.assertEqual(decision.site_operation, "refuel")
        output = next(
            item
            for item in reasoner.requests[1]["input"]
            if item.get("type") == "function_call_output"
        )
        self.assertIn("bridge exploded", output["output"])
        self.assertFalse(json.loads(output["output"])["ok"])


class _NoPrototypes:
    """A catalog with no drill or ore data: every drill mines 30 a minute."""

    entities: dict[str, Any] = {}
    resources: dict[str, Any] = {}


def _patch_samples(unplaceable: set[tuple[int, int]]) -> list[dict[str, Any]]:
    """The benchmark's ore patch: 16 by 8 samples, four tiles apart."""

    return [
        {
            "amount": 1_000_000,
            "position": {"x": 14.5 + column * 4, "y": -146.5 + row * 4},
            "placeable_entities": {
                "electric-mining-drill": (column, row) not in unplaceable
            },
        }
        for row in range(8)
        for column in range(16)
    ]


def _fit_drills(unplaceable: set[tuple[int, int]]) -> list[Position]:
    planner = RailResourcePlanner(
        WorldSnapshot.from_dict({}), _NoPrototypes(), ("copper-ore",), 16 / 15
    )
    service = RailServiceGeometry(
        service_id="copper",
        item="copper-ore",
        target_rate=900.0,
        minimum_rate=810.0,
        line_x=45,
        loading_stop_y=-100,
        unloading_stop_y=-20,
        loading_station="load",
        unloading_station="unload",
    )
    context = {
        "resource_samples_by_name": {"copper-ore": _patch_samples(unplaceable)}
    }
    return planner.select_drills(service, context, set())


class RailPatchWithNoRoomToSpareTests(unittest.TestCase):
    def test_a_clear_patch_gets_the_full_margin(self):
        self.assertEqual(len(_fit_drills(set())), 32)

    def test_a_patch_that_lost_a_spot_still_meets_the_rate(self):
        drills = _fit_drills({(4, 7)})
        self.assertGreaterEqual(len(drills), 30)
        self.assertLess(len(drills), 32)

    def test_a_patch_too_small_for_the_rate_is_refused_with_the_room_it_has(self):
        blocked = {(column, row) for column in range(16) for row in range(4)}
        with self.assertRaisesRegex(
            PatchTooSmall, r"cannot fit 30 .*\(room for \d+\)"
        ) as raised:
            _fit_drills(blocked)
        self.assertEqual(raised.exception.needed, 30)
        self.assertLess(raised.exception.room, 30)


if __name__ == "__main__":
    unittest.main()
