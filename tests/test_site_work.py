import json
import unittest
from pathlib import Path
from typing import Any

from factorio_companion.adapters.mission_services.planning_snapshot import (
    select_discovered_sources,
)
from factorio_companion.adapters.site_work import SiteWorkDeclined, SiteWorkStager
from factorio_companion.bridge import FactorioBridge
from factorio_companion.contracts import decode_action, encode_action
from factorio_companion.domain.actions import Point
from factorio_companion.domain.enums import RiskLevel
from factorio_companion.domain.factory_model import (
    AmmoItem,
    FactoryEntity,
    FactoryModel,
    FactoryScan,
    RepairTool,
    SiteOperation,
    SourceCandidate,
    SupplyDepot,
    UpgradeStep,
)
from factorio_companion.domain.immutable import FrozenMap
from factorio_companion.domain.orders import SiteOrder, parse_site_order
from factorio_companion.models import BridgeEvent, WorldSnapshot
from factorio_companion.planning.site_work import (
    MAX_SITE_ACTIONS,
    SiteWorkPlanner,
    SiteWorkRefusal,
    SiteWorkRequest,
    choose_replacement,
    choose_upgrade,
    matches_target,
    normalize_term,
)
from factorio_companion.ports.supervisor import PlayerOrder
from factorio_companion.reasoners import ReasonerDecision, RuleBasedReasoner

ROOT = Path(__file__).resolve().parents[1]
MOD = ROOT / "mods" / "factorio-companion_2.0.0"

BELT_CHAIN = (
    UpgradeStep("fast-transport-belt", "fast-transport-belt"),
    UpgradeStep("express-transport-belt", "express-transport-belt"),
)
INSERTER_SWAPS = (
    UpgradeStep("fast-inserter", "fast-inserter"),
    UpgradeStep("inserter", "inserter"),
    UpgradeStep("long-handed-inserter", "long-handed-inserter"),
)
DEPOT = SupplyDepot(40, "steel-chest", Point(0.5, 0.5))


def entity(
    unit_number: int,
    name: str,
    kind: str,
    x: float,
    y: float = 0.5,
    **extra: Any,
) -> FactoryEntity:
    return FactoryEntity(unit_number, name, kind, Point(x, y), **extra)


def scan(
    *entities: FactoryEntity,
    tools: bool = True,
    ammo: tuple[AmmoItem, ...] = (),
) -> FactoryScan:
    return FactoryScan(
        ammo_items=ammo,
        surface="nauvis",
        force="player",
        center=Point(0, 0),
        radius=32,
        tick=600,
        entities=tuple(entities),
        upgrade_chains=FrozenMap(
            [
                ("transport-belt", BELT_CHAIN),
                ("fast-transport-belt", BELT_CHAIN[1:]),
            ]
        ),
        replacements=FrozenMap([("burner-inserter", INSERTER_SWAPS)]),
        repair_tools=(RepairTool("repair-pack", 300.0),) if tools else (),
    )


MAGAZINES = (
    AmmoItem("firearm-magazine", "bullet", 200),
    AmmoItem("piercing-rounds-magazine", "bullet", 20),
    AmmoItem("rocket", "rocket", 500),
)


def turret(unit_number: int, x: float, **extra: Any) -> FactoryEntity:
    return entity(
        unit_number,
        "gun-turret",
        "ammo-turret",
        x,
        ammo_categories=("bullet",),
        **extra,
    )


def request(operation: SiteOperation, **extra: Any) -> SiteWorkRequest:
    values: dict[str, Any] = {
        "operation": operation,
        "request_id": "7",
        "player_index": 1,
        "force": "player",
        "surface": "nauvis",
        "center": Point(0, 0),
    }
    values.update(extra)
    return SiteWorkRequest(**values)


class SiteOrderParsingTests(unittest.TestCase):
    def test_recognizes_remove_upgrade_and_repair(self):
        self.assertEqual(
            parse_site_order("remove the walls within 12 tiles"),
            SiteOrder("remove", "walls", 12.0),
        )
        self.assertEqual(
            parse_site_order("Upgrade all my belts to red belts"),
            SiteOrder("upgrade", "belts", 0.0, "fast belts"),
        )
        self.assertEqual(
            parse_site_order("repair the damaged walls"),
            SiteOrder("repair", "walls"),
        )
        self.assertEqual(parse_site_order("repair everything").operation, "repair")

    def test_recognizes_ammunition_orders(self):
        self.assertEqual(
            parse_site_order("Put ammunition in my gun turrets"),
            SiteOrder("load_ammo", "gun turrets"),
        )
        self.assertEqual(
            parse_site_order("restock the turrets with magazines within 40 tiles"),
            SiteOrder("load_ammo", "turrets", 40.0),
        )
        self.assertIsNone(parse_site_order("build an ammo factory"))
        self.assertIsNone(parse_site_order("Wall and turret the west side"))

    def test_leaves_questions_and_other_planners_alone(self):
        for text in (
            "how do I remove belts?",
            "should I upgrade my belts",
            "clear the trees",
            "remove the biters",
            "build 30 green circuits a minute",
        ):
            with self.subTest(text=text):
                self.assertIsNone(parse_site_order(text))


class SiteOrderReasonerTests(unittest.TestCase):
    def decide(self, text: str):
        event = BridgeEvent.from_dict(
            {"id": 1, "type": "user_order", "tick": 1, "text": text, "player_index": 1}
        )
        return RuleBasedReasoner().decide(event, WorldSnapshot(tick=1, players=[]), [])

    def test_offline_reasoner_routes_site_orders(self):
        decision = self.decide("upgrade the belts to red belts within 20 tiles")
        self.assertEqual(decision.intent, "site_work")
        self.assertEqual(decision.site_operation, "upgrade")
        self.assertEqual(decision.site_target, "belts")
        self.assertEqual(decision.site_upgrade_to, "fast belts")
        self.assertEqual(decision.site_radius, 20.0)

    def test_other_orders_keep_their_route(self):
        self.assertNotEqual(self.decide("defend the base").intent, "site_work")


class TargetMatchingTests(unittest.TestCase):
    def test_normalizes_player_words(self):
        self.assertEqual(normalize_term("All the Stone Walls"), "stone-wall")
        self.assertEqual(normalize_term("assemblies"), "assembly")
        self.assertEqual(normalize_term("chests"), "chest")
        self.assertEqual(normalize_term("boxes"), "box")

    def test_matches_names_types_and_aliases(self):
        belt = entity(1, "transport-belt", "transport-belt", 1)
        fast = entity(2, "fast-transport-belt", "transport-belt", 2)
        splitter = entity(3, "splitter", "splitter", 3)
        modded = entity(4, "aai-loader", "loader-1x1", 4)
        self.assertTrue(matches_target(belt, "belts"))
        self.assertTrue(matches_target(splitter, "belts"))
        self.assertTrue(matches_target(fast, "fast belts"))
        self.assertFalse(matches_target(belt, "fast belts"))
        self.assertTrue(matches_target(modded, "aai loaders"))
        self.assertFalse(matches_target(modded, "belts"))
        self.assertTrue(matches_target(modded, "everything"))

    def test_yellow_means_the_lowest_tier(self):
        upgraded = frozenset({"fast-transport-belt", "express-transport-belt"})
        belt = entity(1, "transport-belt", "transport-belt", 1)
        fast = entity(2, "fast-transport-belt", "transport-belt", 2)
        self.assertTrue(matches_target(belt, "yellow belts", upgraded))
        self.assertFalse(matches_target(fast, "yellow belts", upgraded))

    def test_chooses_upgrades_from_the_live_chain(self):
        self.assertEqual(choose_upgrade(BELT_CHAIN, ""), BELT_CHAIN[0])
        self.assertEqual(choose_upgrade(BELT_CHAIN, "best"), BELT_CHAIN[1])
        self.assertEqual(choose_upgrade(BELT_CHAIN, "express belts"), BELT_CHAIN[1])
        self.assertEqual(
            choose_upgrade(BELT_CHAIN, "fast-transport-belt"),
            BELT_CHAIN[0],
        )
        self.assertIsNone(choose_upgrade(BELT_CHAIN, "turbo belts"))
        self.assertIsNone(choose_upgrade((), ""))
        self.assertIsNone(choose_upgrade((UpgradeStep("x", ""),), ""))


    def test_a_named_replacement_stands_in_where_no_upgrade_exists(self):
        self.assertEqual(choose_replacement(INSERTER_SWAPS, "inserter").name, "inserter")
        self.assertEqual(
            choose_replacement(INSERTER_SWAPS, "normal inserters").name, "inserter"
        )
        self.assertEqual(
            choose_replacement(INSERTER_SWAPS, "fast inserters").name, "fast-inserter"
        )
        self.assertIsNone(choose_replacement(INSERTER_SWAPS, ""))
        self.assertIsNone(choose_replacement(INSERTER_SWAPS, "best"))
        self.assertIsNone(choose_replacement(INSERTER_SWAPS, "stack inserter"))


class SiteWorkPlannerTests(unittest.TestCase):
    def setUp(self):
        self.planner = SiteWorkPlanner()

    def test_requires_a_depot(self):
        with self.assertRaisesRegex(SiteWorkRefusal, "supply depot"):
            self.planner.compile(
                request(SiteOperation.REMOVE),
                scan(entity(1, "stone-wall", "wall", 1)),
                (),
            )

    def test_upgrade_binds_every_action_to_a_reported_entity(self):
        outcome = self.planner.compile(
            request(SiteOperation.UPGRADE, target="belts", upgrade_to="fast belts"),
            scan(
                entity(1, "transport-belt", "transport-belt", 3.5),
                entity(2, "transport-belt", "transport-belt", 2.5),
                entity(3, "fast-transport-belt", "transport-belt", 4.5),
                entity(4, "stone-wall", "wall", 5.5),
                entity(5, "transport-belt", "transport-belt", 90.5),
            ),
            (DEPOT,),
        )
        plan = outcome.plan
        self.assertEqual(plan.plan_id, "fc-site-upgrade-7")
        self.assertEqual(outcome.counts, (("transport-belt", 2),))
        self.assertEqual(
            outcome.skipped,
            ("1 x fast-transport-belt (no matching upgrade)",),
        )
        self.assertEqual(
            [action.type for action in plan.actions],
            ["upgrade_entity", "upgrade_entity", "stow_materials"],
        )
        first = plan.actions[0]
        self.assertEqual(first.payload["unit_number"], 2)
        self.assertEqual(first.payload["target"], "fast-transport-belt")
        self.assertEqual(plan.required_items, {"fast-transport-belt": 2})
        self.assertEqual(plan.risk.level, RiskLevel.LOW)
        self.assertEqual(plan.verification.domain, "site-work")
        self.assertEqual(plan.verification.contracts["depot_unit_number"], 40)
        self.assertEqual(
            plan.work_packages[0].required_items,
            {"fast-transport-belt": 2},
        )

    def test_burner_inserters_are_swapped_for_the_inserter_that_was_named(self):
        burners = (
            entity(1, "burner-inserter", "inserter", 1.5),
            entity(2, "burner-inserter", "inserter", 3.5),
        )
        request = SiteWorkRequest(
            SiteOperation.UPGRADE,
            "7",
            1,
            "player",
            "nauvis",
            Point(0, 0),
            target="burner inserters",
            upgrade_to="normal inserters",
        )
        outcome = SiteWorkPlanner().compile(request, scan(*burners), (DEPOT,))
        upgrades = [a for a in outcome.plan.actions if a.type == "upgrade_entity"]
        self.assertEqual(
            [(a.payload["unit_number"], a.payload["target"]) for a in upgrades],
            [(1, "inserter"), (2, "inserter")],
        )
        self.assertEqual(outcome.plan.required_items, {"inserter": 2})
        # With no named target there is nothing to swap them for.
        with self.assertRaises(SiteWorkRefusal):
            SiteWorkPlanner().compile(
                SiteWorkRequest(
                    SiteOperation.UPGRADE,
                    "8",
                    1,
                    "player",
                    "nauvis",
                    Point(0, 0),
                    target="burner inserters",
                ),
                scan(*burners),
                (DEPOT,),
            )

    def test_removal_is_high_risk_and_skips_protected_entities(self):
        outcome = self.planner.compile(
            request(SiteOperation.REMOVE, radius=10),
            scan(
                entity(1, "stone-wall", "wall", 1.5),
                entity(2, "car", "car", 2.5),
                entity(3, "steel-chest", "container", 3.5, companion_role="depot"),
                entity(4, "crash-site", "container", 4.5, minable=False),
            ),
            (DEPOT,),
        )
        plan = outcome.plan
        self.assertEqual(outcome.counts, (("stone-wall", 1),))
        self.assertEqual(len(outcome.skipped), 3)
        self.assertEqual(plan.risk.level, RiskLevel.HIGH)
        self.assertTrue(plan.risk.requires_reapproval)
        self.assertEqual(plan.actions[0].risk, RiskLevel.HIGH)
        self.assertTrue(plan.goal.constraints["allow_deconstruction"])
        self.assertEqual(plan.actions[-1].type, "stow_materials")
        self.assertEqual(plan.required_items, {})

    def test_removal_returns_to_the_depot_before_the_worker_is_full(self):
        chests = [
            entity(index, "steel-chest", "container", index + 0.5, item_count=1500)
            for index in range(1, 5)
        ]
        outcome = self.planner.compile(
            request(SiteOperation.REMOVE, radius=10, target="chests"),
            scan(*chests),
            (DEPOT,),
        )
        types = [action.type for action in outcome.plan.actions]
        self.assertEqual(types.count("stow_materials"), 2)
        self.assertEqual(types[-1], "stow_materials")

    def test_repair_counts_tools_from_missing_health(self):
        outcome = self.planner.compile(
            request(SiteOperation.REPAIR),
            scan(
                entity(1, "stone-wall", "wall", 1.5, health=10, max_health=350),
                entity(2, "stone-wall", "wall", 2.5, health=350, max_health=350),
                entity(3, "gun-turret", "ammo-turret", 3.5, health=100, max_health=400),
            ),
            (DEPOT,),
        )
        plan = outcome.plan
        self.assertEqual(outcome.total, 2)
        repairs = [a for a in plan.actions if a.type == "repair_entity"]
        self.assertEqual([a.payload["count"] for a in repairs], [2, 1])
        self.assertEqual(plan.required_items, {"repair-pack": 3})

    def test_repair_refuses_without_a_repair_tool_prototype(self):
        with self.assertRaisesRegex(SiteWorkRefusal, "no repair tool"):
            self.planner.compile(
                request(SiteOperation.REPAIR),
                scan(
                    entity(1, "stone-wall", "wall", 1.5, health=1, max_health=350),
                    tools=False,
                ),
                (DEPOT,),
            )

    def test_refusal_names_what_was_not_found(self):
        with self.assertRaisesRegex(
            SiteWorkRefusal,
            "nothing matching walls to remove within 8 tiles",
        ):
            self.planner.compile(
                request(SiteOperation.REMOVE, target="walls"),
                scan(entity(1, "transport-belt", "transport-belt", 1.5)),
                (DEPOT,),
            )

    def test_large_jobs_are_limited_split_and_deterministic(self):
        belts = [
            entity(index, "transport-belt", "transport-belt", (index % 60) + 0.5,
                   (index // 60) + 0.5)
            for index in range(1, MAX_SITE_ACTIONS + 50)
        ]
        site_request = request(SiteOperation.UPGRADE, radius=100)
        first = self.planner.compile(site_request, scan(*belts), (DEPOT,))
        second = self.planner.compile(
            site_request,
            scan(*reversed(belts)),
            (DEPOT,),
        )
        self.assertTrue(first.limited)
        self.assertEqual(first.total, MAX_SITE_ACTIONS)
        self.assertEqual(len(first.plan.work_packages), 2)
        self.assertIn("ask again for the rest", first.plan.summary)
        self.assertEqual(first.plan.revision_hash, second.plan.revision_hash)
        identifiers = [action.id for action in first.plan.actions]
        self.assertEqual(len(identifiers), len(set(identifiers)))

    def test_empty_turrets_get_the_ammunition_the_depot_holds_most_of(self):
        outcome = self.planner.compile(
            request(SiteOperation.LOAD_AMMO, target="gun turrets"),
            scan(
                turret(1, 60.5),
                turret(2, 64.5, ammo_count=10, ammo_name="firearm-magazine"),
                turret(3, 68.5, ammo_count=4, ammo_name="firearm-magazine"),
                entity(4, "stone-wall", "wall", 70.5),
                ammo=MAGAZINES,
            ),
            (DEPOT,),
        )
        plan = outcome.plan
        loads = [a for a in plan.actions if a.type == "load_ammo"]
        self.assertEqual(
            [(a.payload["unit_number"], a.payload["item"], a.payload["count"])
             for a in loads],
            [(1, "firearm-magazine", 10), (3, "firearm-magazine", 6)],
        )
        self.assertEqual(plan.required_items, {"firearm-magazine": 16})
        self.assertEqual(plan.actions[-1].type, "stow_materials")
        self.assertEqual(plan.risk.level, RiskLevel.LOW)
        self.assertIn("Load 2 gun-turret", plan.summary)
        self.assertEqual(outcome.skipped, ("1 x gun-turret (already loaded)",))

    def test_short_ammunition_is_shared_between_the_turrets(self):
        outcome = self.planner.compile(
            request(SiteOperation.LOAD_AMMO),
            scan(
                *(turret(index, index * 4 + 0.5) for index in range(1, 5)),
                ammo=(AmmoItem("firearm-magazine", "bullet", 9),),
            ),
            (DEPOT,),
        )
        loads = [a for a in outcome.plan.actions if a.type == "load_ammo"]
        self.assertEqual([a.payload["count"] for a in loads], [2, 2, 2, 2])

    def test_ammunition_refusals_say_what_is_missing(self):
        with self.assertRaisesRegex(SiteWorkRefusal, "holds no ammunition"):
            self.planner.compile(
                request(SiteOperation.LOAD_AMMO),
                scan(
                    turret(1, 1.5),
                    ammo=(
                        AmmoItem("firearm-magazine", "bullet", 0),
                        AmmoItem("rocket", "rocket", 50),
                    ),
                ),
                (DEPOT,),
            )
        with self.assertRaisesRegex(SiteWorkRefusal, "no turret that takes ammunition"):
            self.planner.compile(
                request(SiteOperation.LOAD_AMMO),
                scan(entity(1, "stone-wall", "wall", 1.5), ammo=MAGAZINES),
                (DEPOT,),
            )
        with self.assertRaisesRegex(SiteWorkRefusal, "needs any"):
            self.planner.compile(
                request(SiteOperation.LOAD_AMMO),
                scan(
                    turret(1, 1.5, ammo_count=10, ammo_name="firearm-magazine"),
                    ammo=MAGAZINES,
                ),
                (DEPOT,),
            )

    def test_nearest_depot_is_used(self):
        far = SupplyDepot(12, "wooden-chest", Point(200.5, 0.5))
        outcome = self.planner.compile(
            request(SiteOperation.REMOVE),
            scan(entity(1, "stone-wall", "wall", 1.5)),
            (far, DEPOT),
        )
        self.assertEqual(outcome.plan.actions[-1].payload["depot_unit_number"], 40)


class SiteActionCodecTests(unittest.TestCase):
    def test_planned_actions_round_trip_through_protocol_v2(self):
        planner = SiteWorkPlanner()
        damaged = entity(1, "stone-wall", "wall", 1.5, health=1, max_health=350)
        belt = entity(2, "transport-belt", "transport-belt", 2.5)
        plans = (
            planner.compile(request(SiteOperation.REMOVE), scan(belt), (DEPOT,)),
            planner.compile(request(SiteOperation.UPGRADE), scan(belt), (DEPOT,)),
            planner.compile(request(SiteOperation.REPAIR), scan(damaged), (DEPOT,)),
            planner.compile(
                request(SiteOperation.LOAD_AMMO),
                scan(turret(3, 3.5), ammo=MAGAZINES),
                (DEPOT,),
            ),
        )
        seen = set()
        for outcome in plans:
            for action in outcome.plan.actions:
                wire = action.to_dict()
                typed = decode_action(wire)
                self.assertEqual(encode_action(typed)["type"], action.type)
                seen.add(action.type)
        self.assertEqual(
            seen,
            {
                "deconstruct_entity",
                "upgrade_entity",
                "repair_entity",
                "load_ammo",
                "stow_materials",
            },
        )


class FakeSiteBridge:
    def __init__(self, entities: tuple[FactoryEntity, ...], depots=(DEPOT,)):
        self.entities = entities
        self.depots = depots
        self.modes: list[str] = []
        self.staged: list[Any] = []

    def factory_scan(self, surface, force, center, radius, *, mode="all"):
        self.modes.append(mode)
        return scan(*self.entities)

    def factory_model(self, surface, force, center, radius=96):
        return FactoryModel(
            surface=surface,
            force=force,
            center=Point(center["x"], center["y"]),
            radius=radius,
            tick=1,
            supply_depots=tuple(self.depots),
        )

    def stage_plan(self, plan):
        self.staged.append(plan)
        return {"plan": {"id": plan.plan_id, "status": "pending_approval"}}


class SiteWorkStagerTests(unittest.TestCase):
    order = PlayerOrder("remove the walls", 1, "player", "nauvis", order_id=9)

    def test_stages_for_approval_and_never_approves(self):
        bridge = FakeSiteBridge((entity(1, "stone-wall", "wall", 1.5),))
        reply = SiteWorkStager(bridge).stage(
            self.order,
            operation="remove",
            target="walls",
        )
        self.assertEqual(bridge.modes, ["all"])
        self.assertEqual(len(bridge.staged), 1)
        self.assertFalse(getattr(bridge.staged[0], "mission_id", ""))
        self.assertIn("Nothing is removed until you approve.", reply)
        self.assertTrue(reply.endswith("run /fc approve fc-site-remove-9."))
        self.assertFalse(hasattr(bridge, "approve_plan"))

    def test_reports_needed_items_and_scans_by_operation(self):
        bridge = FakeSiteBridge(
            (entity(1, "transport-belt", "transport-belt", 1.5),)
        )
        reply = SiteWorkStager(bridge).stage(self.order, operation="upgrade")
        self.assertEqual(bridge.modes, ["upgradeable"])
        self.assertIn("Needs 1 fast-transport-belt in the depot.", reply)

    def test_refusals_stage_nothing(self):
        bridge = FakeSiteBridge((), depots=())
        stager = SiteWorkStager(bridge)
        self.assertIn(
            "supply depot",
            stager.stage(self.order, operation="repair"),
        )
        self.assertIn(
            "remove, upgrade, repair, load ammunition into, or refuel",
            stager.stage(self.order, operation="paint"),
        )
        self.assertEqual(bridge.staged, [])
        self.assertIsInstance(
            stager.stage(self.order, operation="repair"), SiteWorkDeclined
        )

    def test_a_staged_plan_is_not_a_declined_reply(self):
        bridge = FakeSiteBridge((entity(1, "stone-wall", "wall", 1.5),))
        reply = SiteWorkStager(bridge).stage(
            self.order, operation="remove", target="walls"
        )
        self.assertNotIsInstance(reply, SiteWorkDeclined)


class SiteWorkSupervisionTests(unittest.TestCase):
    def interpret(self, entities):
        from factorio_companion.adapters.supervisor import ReasonerSupervisorAdapter
        from factorio_companion.domain.world import WorldObservation

        order = PlayerOrder(
            "Replace the burner inserters with normal inserters",
            1,
            "player",
            "nauvis",
            order_id=9,
        )
        class Model:
            def decide(self, event, snapshot, active_executions=None):
                return ReasonerDecision(
                    "site_work",
                    "I'll look.",
                    "",
                    "",
                    1.0,
                    site_operation="upgrade",
                    site_target="burner inserters",
                    site_upgrade_to="normal inserters",
                )

        return ReasonerSupervisorAdapter(
            Model(),
            site_work_stager=SiteWorkStager(FakeSiteBridge(entities)),
        ).interpret(order, WorldObservation(1, "player", "nauvis"))

    def test_a_staged_swap_is_a_proposal(self):
        result = self.interpret((entity(1, "burner-inserter", "inserter", 1.5),))
        self.assertEqual(result.outcome, "proposal")
        self.assertIn("Needs 1 inserter in the depot.", result.reply)

    def test_nothing_to_swap_ends_as_a_refusal_not_a_promise(self):
        result = self.interpret(())
        self.assertEqual(result.outcome, "refusal")
        self.assertIn("I found nothing matching", result.reply)


class ScriptedRcon:
    def __init__(self, responses: list[dict[str, Any]]):
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    def execute(self, command: str) -> str:
        self.requests.append(json.loads(command.removeprefix("/fcbridge ")))
        return json.dumps({"ok": True, **self.responses.pop(0)})


class FactoryBridgeTests(unittest.TestCase):
    def test_factory_scan_follows_the_cursor(self):
        wall = {"name": "stone-wall", "type": "wall", "position": {"x": 1, "y": 2}}
        rcon = ScriptedRcon(
            [
                {
                    "surface": "nauvis",
                    "force": "player",
                    "tick": 77,
                    "radius": 8,
                    "center": {"x": 0, "y": 0},
                    "entities": [{**wall, "unit_number": 5, "health": 10,
                                  "max_health": 350}],
                    "upgrade_chains": {
                        "transport-belt": [
                            {"name": "fast-transport-belt",
                             "item": "fast-transport-belt"}
                        ]
                    },
                    "repair_tools": [{"name": "repair-pack", "durability": 300}],
                    "next_cursor": 5,
                },
                {"entities": [{**wall, "unit_number": 3}]},
            ]
        )
        result = FactorioBridge(rcon, secret="s").factory_scan(
            "nauvis",
            "player",
            {"x": 0, "y": 0},
            8,
            mode="damaged",
        )
        self.assertEqual([e.unit_number for e in result.entities], [3, 5])
        self.assertEqual(result.entities[1].missing_health, 340)
        self.assertEqual(result.tick, 77)
        self.assertEqual(result.repair_tools, (RepairTool("repair-pack", 300.0),))
        self.assertEqual(
            result.upgrade_chains["transport-belt"],
            (UpgradeStep("fast-transport-belt", "fast-transport-belt"),),
        )
        self.assertNotIn("cursor", rcon.requests[0])
        self.assertEqual(rcon.requests[1]["cursor"], 5)
        self.assertEqual(rcon.requests[1]["mode"], "damaged")

    def test_factory_model_parses_the_summary(self):
        rcon = ScriptedRcon(
            [
                {
                    "factory_model": {
                        "surface": "nauvis",
                        "force": "player",
                        "center": {"x": 0, "y": 0},
                        "radius": 32,
                        "tick": 9,
                        "entity_total": 3,
                        "entity_counts": {"transport-belt": 2, "iron-chest": 1},
                        "belts": {"tiles": 2, "items": {"iron-plate": 6}},
                        "power_networks": [{"id": 1}],
                        "containers": [
                            {
                                "unit_number": 8,
                                "name": "iron-chest",
                                "position": {"x": 1, "y": 1},
                                "contents": {"iron-plate": 200},
                            }
                        ],
                        "supply_depots": [
                            {
                                "unit_number": 40,
                                "entity_name": "steel-chest",
                                "position": {"x": 0.5, "y": 0.5},
                            }
                        ],
                        "upgradeable": {"transport-belt": {"count": 2}},
                        "occupied_chunks": [{"x": 0, "y": 0}],
                        "damaged_count": 1,
                    }
                }
            ]
        )
        model = FactorioBridge(rcon, secret="s").factory_model(
            "nauvis",
            "player",
            {"x": 0, "y": 0},
            32,
        )
        self.assertEqual(model.entity_counts["transport-belt"], 2)
        self.assertEqual(model.belt_items["iron-plate"], 6)
        self.assertEqual(model.stock_of("iron-plate"), 200)
        self.assertEqual(model.supply_depots, (DEPOT,))
        self.assertEqual(model.upgradeable["transport-belt"], 2)
        self.assertEqual(model.power_network_count, 1)
        self.assertEqual(model.free_chunks(), ((-1, -1), (0, -1), (-1, 0)))

    def test_discovers_and_adopts_sources_by_name_and_position(self):
        rcon = ScriptedRcon(
            [
                {
                    "inputs": [
                        {
                            "unit_number": 11,
                            "entity_name": "iron-chest",
                            "position": {"x": 4.5, "y": 2.5},
                            "item": "iron-plate",
                            "count": 400,
                            "rate_per_minute": 18,
                            "basis": "inserter",
                            "sustained": True,
                        }
                    ],
                    "fluid_inputs": [
                        {
                            "unit_number": 12,
                            "entity_name": "storage-tank",
                            "position": {"x": 9.5, "y": 2.5},
                            "fluid": "water",
                            "amount": 5000,
                            "rate_per_minute": 500,
                        }
                    ],
                },
                {"adopted": 2},
            ]
        )
        bridge = FactorioBridge(rcon, secret="s")
        found = bridge.discover_sources("nauvis", "player", {"x": 0, "y": 0})
        self.assertEqual([c.kind for c in found], ["item", "fluid"])
        bridge.adopt_sources("nauvis", "player", 1, found)
        sent = rcon.requests[1]
        self.assertEqual(sent["action"], "adopt_sources")
        self.assertTrue(sent["idempotency_key"].startswith("adopt-sources:"))
        payload = sent.get("payload", sent)
        self.assertEqual(payload["inputs"][0]["entity_name"], "iron-chest")
        self.assertEqual(payload["inputs"][0]["position"], {"x": 4.5, "y": 2.5})
        self.assertEqual(payload["fluid_inputs"][0]["fluid"], "water")


def candidate(unit: int, material: str, rate: float, **extra: Any) -> SourceCandidate:
    values: dict[str, Any] = {
        "kind": "item",
        "unit_number": unit,
        "entity_name": "iron-chest",
        "position": Point(unit, 0),
        "material": material,
        "amount": 100,
        "rate_per_minute": rate,
        "basis": "stock",
        "sustained": False,
    }
    values.update(extra)
    return SourceCandidate(**values)


class DiscoveredSourceSelectionTests(unittest.TestCase):
    def test_hand_registered_inputs_always_win(self):
        chosen = select_discovered_sources(
            (
                candidate(1, "iron-plate", 60),
                candidate(2, "copper-plate", 30),
                candidate(3, "water", 500, kind="fluid"),
            ),
            registered_items={"iron-plate"},
            registered_fluids={"water"},
        )
        self.assertEqual([c.unit_number for c in chosen], [2])

    def test_prefers_sustained_then_faster_and_caps_per_material(self):
        chosen = select_discovered_sources(
            (
                candidate(1, "iron-plate", 120),
                candidate(2, "iron-plate", 20, sustained=True),
                candidate(3, "iron-plate", 60),
                candidate(4, "iron-plate", 0.5, sustained=True),
            ),
            registered_items=set(),
            registered_fluids=set(),
        )
        self.assertEqual([c.unit_number for c in chosen], [2, 1])


class ExistingFactoryLuaTests(unittest.TestCase):
    def read(self, name: str) -> str:
        return (MOD / "fc" / name).read_text(encoding="utf-8")

    def test_the_mod_no_longer_refuses_saves_that_are_already_running(self):
        repository = self.read("state_repository.lua")
        self.assertNotIn("game.tick > 0", repository)

    def test_removal_never_rides_inside_a_mission(self):
        plans = self.read("plans.lua")
        self.assertIn("plan_removes_entities", plans)
        self.assertIn("always need their own approval", plans)

    def test_site_work_only_touches_approved_targets(self):
        site_work = self.read("site_work.lua")
        for needle in (
            "approved_target",
            "PROTECTED_TYPES",
            "companion_unit_index",
            "removed_entities",
            "fast_replace",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, site_work)

    def test_discovery_and_model_operations_are_registered(self):
        bridge = self.read("bridge.lua")
        for operation in (
            "factory_model",
            "factory_entities",
            "discover_sources",
            "adopt_sources",
        ):
            with self.subTest(operation=operation):
                self.assertIn(f'"{operation}"', bridge)
        control = (MOD / "control.lua").read_text(encoding="utf-8")
        self.assertIn('require("fc.factory_model")', control)
        self.assertIn('require("fc.site_work")', control)


if __name__ == "__main__":
    unittest.main()
