import copy
import json
import unittest
from dataclasses import replace
from pathlib import Path

from factorio_companion.adapters import ReasonerSupervisorAdapter
from factorio_companion.contracts.errors import MissionEngineError
from factorio_companion.domain.technology import TechnologySpec
from factorio_companion.domain.world import WorldObservation
from factorio_companion.models import BridgeEvent, WorldSnapshot
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.ports.supervisor import PlayerOrder
from factorio_companion.reasoners import (
    OPENAI_DECISION_TOOLS,
    ReasonerDecision,
    RuleBasedReasoner,
    is_mission_request,
)
from factorio_companion.toolbox.catalog_index import CatalogIndex, display_name
from factorio_companion.toolbox.interpreter import CatalogReasoner
from factorio_companion.toolbox.operations import (
    OperationError,
    parse_operations,
)
from factorio_companion.toolbox.placer import (
    PlacementError,
    block_layout,
    cover_with_poles,
    find_site,
)

FIXTURE = Path(__file__).parent / "fixtures" / "catalog-base-2.0.json"


def load_index() -> CatalogIndex:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return CatalogIndex(
        PrototypeCatalog.from_dict(data["catalog"]),
        [TechnologySpec.from_dict(value) for value in data["technologies"]],
    )


INDEX = load_index()


class FakeSource:
    def __init__(self, supply=None, inputs=()):
        self._supply = dict(supply or {})
        self._inputs = set(inputs)

    def inputs(self, force):
        return set(self._inputs)

    def index(self, force):
        return INDEX

    def supply(self, force):
        return dict(self._supply)

    def observe(self, category, force, surface):
        return {"data": {}}


def decide(text: str, supply=None, inputs=()) -> ReasonerDecision:
    reasoner = CatalogReasoner(
        FakeSource(supply, inputs), RuleBasedReasoner(), is_mission_request
    )
    event = BridgeEvent(
        1, "user_order", 0, {"text": text, "force": "player", "surface": "nauvis"}
    )
    return reasoner.decide(event, WorldSnapshot.from_dict({}), [])


class CatalogIndexTests(unittest.TestCase):
    def test_nicknames_and_plurals_resolve_to_prototype_names(self):
        self.assertEqual(INDEX.resolve("red science").name, "automation-science-pack")
        self.assertEqual(INDEX.resolve("iron gear wheels").name, "iron-gear-wheel")
        self.assertEqual(INDEX.resolve("red belts").name, "fast-transport-belt")

    def test_unknown_names_are_not_guessed(self):
        self.assertFalse(INDEX.resolve("flux capacitors").found)

    def test_recipes_and_unlocks_come_from_the_catalog(self):
        recipe = INDEX.recipes_making("electric-engine-unit")[0]
        self.assertIn("lubricant", {part.name for part in recipe.ingredients})
        self.assertIn("electric-engine", INDEX.unlocking_technologies(recipe.name))
        self.assertEqual(display_name("iron-gear-wheel"), "iron gear wheel")


class InterpreterTests(unittest.TestCase):
    def test_rate_request_becomes_a_typed_production_mission(self):
        decision = decide("Build 60 red science per minute")
        self.assertEqual(decision.intent, "create_mission")
        self.assertEqual(decision.completion_target, "automation-science-pack")
        self.assertEqual(decision.completion_amount, 60)

    def test_unknown_item_is_refused_by_name(self):
        decision = decide("Build 30 flux capacitors per minute")
        self.assertEqual(decision.intent, "refuse")
        self.assertIn("flux capacitors", decision.reply)

    def test_locked_recipe_refusal_names_the_research(self):
        decision = decide("Make 10 processing units per minute")
        self.assertEqual(decision.intent, "refuse")
        self.assertIn("locked recipe", decision.missing_capability)

    def test_fluid_recipe_is_planned_offline(self):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        for recipe in data["catalog"]["recipes"]:
            if recipe["name"] == "sulfur":
                recipe["enabled"] = True
        index = CatalogIndex(
            PrototypeCatalog.from_dict(data["catalog"]),
            [TechnologySpec.from_dict(value) for value in data["technologies"]],
        )
        source = FakeSource()
        source.index = lambda force: index
        event = BridgeEvent(1, "user_order", 0, {"text": "Make 30 sulfur per minute"})
        decision = CatalogReasoner(source).decide(
            event, WorldSnapshot.from_dict({}), []
        )
        self.assertEqual(decision.intent, "create_mission")
        self.assertEqual(decision.completion_target, "sulfur")
        self.assertEqual(decision.completion_amount, 30)

    def test_placement_becomes_operations_without_geometry(self):
        decision = decide("Put up a radar", {"radar": 2})
        self.assertEqual(decision.mission_kind, "composed_operations")
        operation = decision.operations[0]
        self.assertEqual(operation["entity"], "radar")
        self.assertEqual(operation["count"], 1)
        self.assertNotIn("position", operation)
        parse_operations(list(decision.operations))

    def test_a_side_of_the_base_becomes_one_fortify_step(self):
        decision = decide(
            "Wall and turret the west side of my base",
            {"stone-wall": 400, "gun-turret": 20},
        )
        self.assertEqual(decision.mission_kind, "composed_operations")
        self.assertEqual(
            decision.operations,
            (
                {
                    "op": "fortify",
                    "id": "west-line",
                    "side": "west",
                    "wall": "stone-wall",
                    "turret": "gun-turret",
                },
            ),
        )
        parse_operations(list(decision.operations))
        walls_only = decide("Wall off the north side", {"stone-wall": 50})
        self.assertEqual(walls_only.operations[0]["turret"], "")

    def test_fortify_without_stock_names_the_missing_material(self):
        decision = decide("Wall and turret the west side of my base", {})
        self.assertEqual(decision.intent, "refuse")
        self.assertIn("missing material", decision.missing_capability)

    def test_other_orders_that_name_a_side_keep_their_route(self):
        self.assertEqual(decide("Repair the west walls").intent, "site_work")
        self.assertEqual(
            decide("kill the biters to the west").missing_capability,
            "autonomous combat",
        )
        ammo = decide("Put ammunition in my gun turrets")
        self.assertEqual(
            (ammo.intent, ammo.site_operation), ("site_work", "load_ammo")
        )

    def test_placement_without_stock_names_the_missing_material(self):
        decision = decide("Put up a radar", {})
        self.assertEqual(decision.intent, "refuse")

    def test_vague_request_gets_one_question(self):
        self.assertEqual(
            decide("Set up some science").intent, "ask_clarifying_question"
        )

    def test_combat_is_refused(self):
        decision = decide("Go and kill the biter nest east of the base")
        self.assertEqual(decision.missing_capability, "autonomous combat")

    def test_recipe_question_is_answered_from_the_catalog(self):
        decision = decide("What do I need to make an electric engine unit?")
        self.assertEqual(decision.intent, "reply")
        self.assertIn("lubricant", decision.reply)

    def test_site_orders_go_to_the_site_work_planner(self):
        decision = decide("Upgrade the yellow belts to red belts")
        self.assertEqual(decision.intent, "site_work")
        self.assertEqual(decision.site_operation, "upgrade")

    def test_rocket_request_still_reaches_the_mission_reasoner(self):
        self.assertEqual(decide("Launch a rocket").mission_kind, "rocket_launch")


class TransferOrderTests(unittest.TestCase):
    ORDER = (
        "Belt iron plates from my iron input chest into a new buffer chest "
        "beside the depot"
    )

    def test_belting_from_an_input_chest_becomes_a_transfer_step(self):
        decision = decide(self.ORDER, {"steel-chest": 5}, inputs={"iron-plate"})
        self.assertEqual(decision.intent, "create_mission")
        self.assertEqual(decision.mission_kind, "composed_operations")
        self.assertEqual(
            decision.operations,
            (
                {
                    "op": "transfer",
                    "id": "transfer-1",
                    "item": "iron-plate",
                    "entity": "steel-chest",
                    "near": "depot",
                },
            ),
        )

    def test_an_item_with_no_registered_input_is_refused_by_name(self):
        decision = decide(self.ORDER, {"steel-chest": 5})
        self.assertEqual(decision.intent, "refuse")
        self.assertEqual(decision.missing_capability, "registered input: iron-plate")
        self.assertIn("/fc input add iron-plate", decision.reply)

    def test_no_chest_in_the_depot_is_refused_by_name(self):
        decision = decide(self.ORDER, {}, inputs={"iron-plate"})
        self.assertEqual(decision.intent, "refuse")
        self.assertIn("holds no chests", decision.reply)


class OperationTests(unittest.TestCase):
    def test_coordinates_are_rejected(self):
        with self.assertRaises(OperationError):
            parse_operations(
                [{"op": "place", "id": "a", "entity": "radar", "position": {"x": 1}}]
            )

    def test_unknown_kind_and_anchor_are_rejected(self):
        with self.assertRaises(OperationError):
            parse_operations([{"op": "bulldoze", "id": "a", "entity": "radar"}])
        with self.assertRaises(OperationError):
            parse_operations(
                [{"op": "place", "id": "a", "entity": "radar", "near": "the lake"}]
            )

    def test_a_step_can_anchor_on_an_earlier_step(self):
        operations = parse_operations(
            [
                {"op": "place", "id": "solar", "entity": "solar-panel", "count": 4},
                {
                    "op": "place",
                    "id": "store",
                    "entity": "accumulator",
                    "near": "solar",
                },
            ]
        )
        self.assertEqual(operations[1].near, "solar")

    def test_a_transfer_step_names_an_item_and_a_chest(self):
        (operation,) = parse_operations(
            [
                {
                    "op": "transfer",
                    "id": "move",
                    "item": "iron-plate",
                    "entity": "steel-chest",
                }
            ]
        )
        self.assertEqual(
            (operation.to_dict()["op"], operation.item, operation.entity, operation.near),
            ("transfer", "iron-plate", "steel-chest", "depot"),
        )
        with self.assertRaises(OperationError):
            parse_operations([{"op": "transfer", "id": "move", "entity": "steel-chest"}])

    def test_decision_tools_offer_compose_and_refuse(self):
        names = {tool["name"] for tool in OPENAI_DECISION_TOOLS}
        self.assertLessEqual({"compose_operations", "refuse"}, names)
        # A fixed skill with no planner behind it always ended in a refusal.
        self.assertNotIn("choose_factory_skill", names)


class PlacerTests(unittest.TestCase):
    def test_site_avoids_blocked_tiles_and_stays_in_bounds(self):
        blocked = {(x, y) for x in range(-3, 4) for y in range(-3, 4)}
        layout = find_site((0, 0), 4, 3, 3, blocked, (-40, -40, 40, 40))
        self.assertEqual(len(layout.footprints), 4)
        self.assertFalse(layout.occupied() & blocked)
        left, top, right, bottom = layout.bounds
        self.assertTrue(left >= -40 and right <= 40 and top >= -40 and bottom <= 40)

    def test_footprints_never_overlap(self):
        layout = block_layout((0, 0), 7, 2, 2, pole_lanes=True)
        tiles = [tile for footprint in layout.footprints for tile in footprint.tiles()]
        self.assertEqual(len(tiles), len(set(tiles)))
        self.assertFalse(set(tiles) & layout.lane_tiles)

    def test_poles_reach_every_entity(self):
        layout = block_layout((0, 0), 9, 3, 3, pole_lanes=True)
        poles = cover_with_poles(layout, 3.5)
        self.assertTrue(poles)
        self.assertTrue(set(poles) <= layout.lane_tiles)

    def test_no_room_is_reported_not_forced(self):
        with self.assertRaises(PlacementError):
            find_site((0, 0), 4, 3, 3, set(), (-2, -2, 2, 2), search_radius=8)


class FixedReasoner:
    def __init__(self, decision):
        self.decision = decision

    def decide(self, event, snapshot, active_executions=None):
        return self.decision


class FailingStager:
    def stage_from_decision(self, event, snapshot, decision):
        raise MissionEngineError("a production mission needs a measurable target item")


def interpret(decision, stager=None):
    supervisor = ReasonerSupervisorAdapter(
        FixedReasoner(decision), mission_stager=stager
    )
    return supervisor.interpret(
        PlayerOrder("anything", 1, "player", "nauvis", order_id=7),
        WorldObservation(100, "player", "nauvis"),
    )


class HonestEndingTests(unittest.TestCase):
    def test_refusal_keeps_its_missing_capability(self):
        result = interpret(
            ReasonerDecision(
                "refuse",
                "I don't fight.",
                "",
                "",
                1.0,
                missing_capability="autonomous combat",
            )
        )
        self.assertEqual(result.outcome, "refusal")
        self.assertEqual(result.missing_capability, "autonomous combat")

    def test_question_is_marked_as_a_question(self):
        result = interpret(
            ReasonerDecision("ask_clarifying_question", "Which one?", "", "", 1.0)
        )
        self.assertEqual(result.outcome, "question")

    def test_planner_failure_becomes_a_refusal_not_an_exception(self):
        result = interpret(
            ReasonerDecision(
                "create_mission",
                "On it.",
                "",
                "Thing",
                0.9,
                mission_kind="production_campaign",
            ),
            FailingStager(),
        )
        self.assertEqual(result.outcome, "refusal")
        self.assertIn("measurable target item", result.reply)


class ComposedOperationsPlannerTests(unittest.TestCase):
    def planner(
        self,
        operations,
        inventory,
        power_poles=True,
        blockers=None,
        catalog=None,
        site=None,
        verification=None,
        inputs=None,
    ):
        from factorio_companion.capabilities.composed_operations import (
            ComposedOperationsCapabilityPlanner,
        )
        from factorio_companion.contracts.models.topology import PlanSketch
        from factorio_companion.domain.mission import (
            MissionEnvelope,
            MissionSpec,
            MissionStage,
            MissionState,
        )
        from factorio_companion.domain.technology import CapabilitySnapshot

        zone = {
            "id": "zone",
            "surface": "nauvis",
            "left_top_x": -60,
            "left_top_y": -60,
            "right_bottom_x": 60,
            "right_bottom_y": 60,
        }
        mission = MissionState(
            MissionSpec("mission-1", "Place things.", "Place", 1, "player"),
            MissionEnvelope("mission-1", 1, "player", ("nauvis",), (zone,)),
        )
        stage = MissionStage(
            "stage-010-placement",
            "mission-1",
            10,
            "construction",
            "Place things.",
            verification={
                "domain": "composed-operations",
                "operations": operations,
                **(verification or {}),
            },
        )
        snapshot = WorldSnapshot.from_dict(
            {
                "input_endpoints": inputs or [],
                "supply_chests": {
                    "player": [
                        {
                            "surface": "nauvis",
                            "position": {"x": -7.5, "y": -17.5},
                            "inventory": inventory,
                        }
                    ]
                },
                "site_context": {
                    "blockers": blockers
                    or [{"position": {"x": -7.5, "y": -17.5}}],
                    "power_poles": (
                        [{"position": {"x": 0.5, "y": -10.5}}] if power_poles else []
                    ),
                    **(site or {}),
                },
            }
        )
        sketch = PlanSketch(
            "sketch-1",
            "mission-1",
            stage.id,
            "Place things.",
            ("nauvis",),
            strategy_preferences={"domain": "composed-operations"},
        )
        capabilities = CapabilitySnapshot.create(
            "player", 0, entities=list(INDEX.catalog.entities)
        )
        planner = ComposedOperationsCapabilityPlanner(
            mission, stage, snapshot, catalog or INDEX.catalog
        )
        return planner, sketch, capabilities

    def fortify(self, inventory, side="west", blockers=None):
        catalog = copy.copy(INDEX.catalog)
        catalog.entities = {
            **catalog.entities,
            "gun-turret": replace(
                catalog.entities["gun-turret"], ammo_categories=("bullet",)
            ),
        }
        catalog.items = {
            **catalog.items,
            "firearm-magazine": replace(
                catalog.items["firearm-magazine"], ammo_category="bullet"
            ),
        }
        base = [
            {"force": "player", "type": "container", "position": {"x": x, "y": y}}
            for x, y in ((-20.5, -10.5), (10.5, 20.5))
        ]
        return self.planner(
            [
                {
                    "op": "fortify",
                    "id": "line",
                    "side": side,
                    "wall": "stone-wall",
                    "turret": "gun-turret",
                }
            ],
            inventory,
            blockers=[
                *base,
                # Trees and enemy buildings are not the base.
                {"force": "neutral", "type": "tree", "position": {"x": -50.5, "y": 0.5}},
                *(blockers or []),
            ],
            catalog=catalog,
        )

    def test_a_west_line_spans_the_base_with_loaded_turrets_behind_the_wall(self):
        planner, sketch, capabilities = self.fortify(
            {"stone-wall": 400, "gun-turret": 20, "firearm-magazine": 200}
        )
        self.assertEqual(planner.supports(sketch, capabilities), (True, ()))
        plan = planner.compile(sketch, capabilities)

        walls = [a for a in plan.actions if a.payload.get("entity") == "stone-wall"]
        turrets = [
            a
            for a in plan.actions
            if a.type == "build" and a.payload["entity"] == "gun-turret"
        ]
        loads = [a for a in plan.actions if a.type == "load_ammo"]
        # The depot chest at y -17.5 is part of the base: -18..20 plus 3 each end.
        self.assertEqual(len(walls), 45)
        self.assertEqual({a.payload["position"]["x"] for a in walls}, {-27.5})
        self.assertEqual(
            (walls[0].payload["position"]["y"], walls[-1].payload["position"]["y"]),
            (-20.5, 23.5),
        )
        self.assertEqual(len(turrets), 5)
        # Behind the wall, on the base side, with walking room left.
        self.assertEqual({a.payload["position"]["x"] for a in turrets}, {-25.0})
        self.assertEqual(
            [(a.depends_on, a.payload["item"], a.payload["count"]) for a in loads],
            [((t.id,), "firearm-magazine", 10) for t in turrets],
        )
        self.assertEqual(
            plan.required_items,
            {"stone-wall": 45, "gun-turret": 5, "firearm-magazine": 50},
        )
        positions = [
            (preview["position"]["x"], preview["position"]["y"])
            for preview in plan.entity_previews
        ]
        self.assertEqual(len(positions), len(set(positions)))
        packaged = {
            action_id
            for package in plan.work_packages
            for action_id in package.action_ids
        }
        self.assertEqual(packaged, {action.id for action in plan.actions})

    def test_each_side_puts_the_wall_outside_the_turrets(self):
        stock = {"stone-wall": 400, "gun-turret": 20, "firearm-magazine": 200}
        for side, axis, wall_at, turret_at in (
            ("east", "x", 17.5, 15.0),
            ("north", "y", -24.5, -22.0),
            ("south", "y", 27.5, 25.0),
        ):
            with self.subTest(side=side):
                planner, sketch, capabilities = self.fortify(stock, side=side)
                plan = planner.compile(sketch, capabilities)
                builds = [a for a in plan.actions if a.type == "build"]
                self.assertEqual(
                    {
                        a.payload["position"][axis]
                        for a in builds
                        if a.payload["entity"] == "stone-wall"
                    },
                    {wall_at},
                )
                self.assertEqual(
                    {
                        a.payload["position"][axis]
                        for a in builds
                        if a.payload["entity"] == "gun-turret"
                    },
                    {turret_at},
                )

    def test_a_short_depot_covers_the_middle_and_says_so(self):
        planner, sketch, capabilities = self.fortify(
            {"stone-wall": 20, "gun-turret": 1}
        )
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(plan.required_items, {"stone-wall": 20, "gun-turret": 1})
        self.assertIn("cover 20 of the 45 tiles", plan.summary)
        self.assertIn("built empty", plan.summary)
        self.assertFalse([a for a in plan.actions if a.type == "load_ammo"])

    def test_occupied_tiles_are_left_as_gaps_in_the_line(self):
        belt = {
            "force": "player",
            "type": "wall",
            "position": {"x": -27.5, "y": 0.5},
        }
        planner, sketch, capabilities = self.fortify(
            {"stone-wall": 400, "gun-turret": 20}, blockers=[belt]
        )
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(plan.required_items["stone-wall"], 44)

    def test_fortify_needs_a_base_and_stock(self):
        from factorio_companion.contracts.errors import MissionStrategyRequired

        planner, sketch, capabilities = self.fortify({"gun-turret": 2})
        with self.assertRaisesRegex(MissionStrategyRequired, "needs stone-wall"):
            planner.compile(sketch, capabilities)

    def test_radars_are_placed_powered_and_never_overlap(self):
        planner, sketch, capabilities = self.planner(
            [{"op": "place", "id": "a", "entity": "radar", "count": 4}],
            {"radar": 4, "medium-electric-pole": 50, "small-electric-pole": 50},
        )
        self.assertEqual(planner.supports(sketch, capabilities), (True, ()))

        plan = planner.compile(sketch, capabilities)

        self.assertEqual(plan.required_items["radar"], 4)
        # The pole is picked by supply area from what the depot holds.
        self.assertGreater(plan.required_items["medium-electric-pole"], 0)
        self.assertNotIn("small-electric-pole", plan.required_items)
        positions = [
            (preview["position"]["x"], preview["position"]["y"])
            for preview in plan.entity_previews
        ]
        self.assertEqual(len(positions), len(set(positions)))
        radars = [a for a in plan.actions if a.payload["entity"] == "radar"]
        self.assertTrue(all(action.depends_on for action in radars))

    def test_connect_power_after_a_placement_is_already_done(self):
        # A model sometimes adds connect_power "to be safe" after placing.
        stock = {"radar": 2, "medium-electric-pole": 50}
        alone, sketch, capabilities = self.planner(
            [{"op": "place", "id": "a", "entity": "radar"}], stock
        )
        expected = alone.compile(sketch, capabilities)
        for entity in ("radar", ""):
            planner, sketch, capabilities = self.planner(
                [
                    {"op": "place", "id": "a", "entity": "radar"},
                    {"op": "connect_power", "id": "b", "entity": entity},
                    {"op": "place", "id": "c", "entity": "wooden-chest", "near": "b"},
                ],
                {**stock, "wooden-chest": 1},
            )
            plan = planner.compile(sketch, capabilities)
            self.assertEqual(plan.required_items["radar"], 1)
            self.assertEqual(
                plan.required_items["medium-electric-pole"],
                expected.required_items["medium-electric-pole"],
            )

    def test_connect_power_for_something_else_is_still_refused(self):
        from factorio_companion.contracts.errors import MissionStrategyRequired

        planner, sketch, capabilities = self.planner(
            [
                {"op": "place", "id": "a", "entity": "radar"},
                {"op": "connect_power", "id": "b", "entity": "lab"},
            ],
            {"radar": 2, "medium-electric-pole": 50},
        )
        with self.assertRaisesRegex(MissionStrategyRequired, "no lab without power"):
            planner.compile(sketch, capabilities)

    def mall_roboports(self, inventory, outputs):
        """Roboport steps beside the registered output chest of each item."""

        return self.planner(
            [
                {
                    "op": "place",
                    "id": f"mall-roboport-{number}",
                    "entity": "roboport",
                    "count": 1,
                    "near": f"output:{item}",
                }
                for number, item in enumerate(outputs, start=1)
            ],
            {"medium-electric-pole": 50, **inventory},
            verification={"load_robots": True},
            inputs=[
                {
                    "id": f"fc-mission-input-mission-1-stage-{item}-01",
                    "item": item,
                    "rate_per_minute": 10,
                    "unit_number": 100 + number,
                    "position": {"x": x, "y": y},
                    "direction": 0,
                    "force": "player",
                    "surface": "nauvis",
                    "owner_player": 1,
                    "egress_direction": 4,
                    "egress_inserter_position": {"x": x + 1, "y": y},
                    "egress_belt_position": {"x": x + 2, "y": y},
                }
                for number, (item, (x, y)) in enumerate(outputs.items())
            ],
        )

    TRANSFER = [
        {
            "op": "transfer",
            "id": "transfer-1",
            "item": "iron-plate",
            "entity": "steel-chest",
            "near": "depot",
        }
    ]
    IRON_INPUT = {
        "id": "iron-1",
        "item": "iron-plate",
        "rate_per_minute": 120,
        "unit_number": 7,
        "position": {"x": -40.5, "y": -20.5},
        "direction": 0,
        "force": "player",
        "surface": "nauvis",
        "owner_player": 1,
    }

    def test_transfer_belts_an_input_chest_into_a_new_chest(self):
        planner, sketch, capabilities = self.planner(
            self.TRANSFER,
            {
                "steel-chest": 5,
                "transport-belt": 200,
                "inserter": 10,
                "medium-electric-pole": 50,
            },
            inputs=[self.IRON_INPUT],
        )
        self.assertEqual(planner.supports(sketch, capabilities), (True, ()))

        plan = planner.compile(sketch, capabilities)

        builds = [a.payload for a in plan.actions if a.type == "build"]
        tiles = {
            (b["position"]["x"], b["position"]["y"]): b["entity"] for b in builds
        }
        belts = [b for b in builds if b["entity"] == "transport-belt"]
        chests = [b for b in builds if b["entity"] == "steel-chest"]
        inserters = [b for b in builds if b["entity"] == "inserter"]
        self.assertGreaterEqual(len(belts), 10)
        self.assertEqual((len(chests), len(inserters)), (1, 2))
        chest = (chests[0]["position"]["x"], chests[0]["position"]["y"])
        self.assertLess(abs(chest[0] + 7.5) + abs(chest[1] + 17.5), 12)
        # Each inserter points at what it picks up and drops on the far side.
        step = {0: (0, -1), 4: (1, 0), 8: (0, 1), 12: (-1, 0)}
        ends = set()
        for inserter in inserters:
            x, y = inserter["position"]["x"], inserter["position"]["y"]
            dx, dy = step[inserter["direction"]]
            pickup, drop = (x + dx, y + dy), (x - dx, y - dy)
            ends.add((tiles.get(pickup, "input"), tiles.get(drop, "input")))
            self.assertTrue(inserter.get("requires_power"))
        self.assertEqual(
            ends,
            {("input", "transport-belt"), ("transport-belt", "steel-chest")},
        )
        source = next(
            i for i in inserters
            if abs(i["position"]["x"] + 40.5) + abs(i["position"]["y"] + 20.5) == 1
        )
        self.assertIsNotNone(source)
        # The belt is one unbroken run.
        positions = [(b["position"]["x"], b["position"]["y"]) for b in belts]
        for here, there in zip(positions, positions[1:], strict=False):
            self.assertEqual(abs(here[0] - there[0]) + abs(here[1] - there[1]), 1)
        self.assertEqual(plan.required_items["transport-belt"], len(belts))

    def test_transfer_needs_a_registered_input_for_the_item(self):
        from factorio_companion.contracts.errors import MissionStrategyRequired

        planner, sketch, capabilities = self.planner(
            self.TRANSFER,
            {"steel-chest": 5, "transport-belt": 200, "inserter": 10},
        )
        with self.assertRaisesRegex(MissionStrategyRequired, "registered as an input"):
            planner.compile(sketch, capabilities)

    def test_transfer_names_the_belts_it_is_missing(self):
        from factorio_companion.contracts.errors import MissionStrategyRequired

        planner, sketch, capabilities = self.planner(
            self.TRANSFER,
            {"steel-chest": 5, "inserter": 10},
            inputs=[self.IRON_INPUT],
        )
        with self.assertRaisesRegex(MissionStrategyRequired, "transport belts"):
            planner.compile(sketch, capabilities)

    def test_one_roboport_serves_output_chests_that_are_close_together(self):
        planner, sketch, capabilities = self.mall_roboports(
            {"roboport": 4, "logistic-robot": 50, "construction-robot": 10},
            {"transport-belt": (30.5, 10.5), "inserter": (36.5, 10.5)},
        )
        self.assertEqual(planner.supports(sketch, capabilities), (True, ()))

        plan = planner.compile(sketch, capabilities)

        roboports = [
            a
            for a in plan.actions
            if a.type == "build" and a.payload["entity"] == "roboport"
        ]
        self.assertEqual(len(roboports), 1)
        position = roboports[0].payload["position"]
        self.assertLess(abs(position["x"] - 30.5) + abs(position["y"] - 10.5), 20)
        # Nothing stands on the run a later line takes the belts out along.
        occupied = {
            (preview["position"]["x"], preview["position"]["y"])
            for preview in plan.entity_previews
        }
        self.assertFalse(occupied & {(31.5 + step, 10.5) for step in range(6)})
        loads = {
            a.payload["item"]: a for a in plan.actions if a.type == "load_ammo"
        }
        self.assertEqual(
            {item: a.payload["count"] for item, a in loads.items()},
            {"logistic-robot": 50, "construction-robot": 10},
        )
        self.assertEqual(loads["logistic-robot"].payload["entity"], "roboport")
        self.assertEqual(loads["logistic-robot"].payload["position"], position)
        self.assertEqual(loads["logistic-robot"].depends_on, (roboports[0].id,))
        self.assertEqual(plan.required_items["logistic-robot"], 50)
        self.assertIn("loaded with", plan.summary)

    def test_distant_output_chests_each_get_a_roboport_and_share_the_robots(self):
        planner, sketch, capabilities = self.mall_roboports(
            {"roboport": 4, "logistic-robot": 50},
            {"transport-belt": (-40.5, 30.5), "inserter": (40.5, 30.5)},
        )

        plan = planner.compile(sketch, capabilities)

        self.assertEqual(plan.required_items["roboport"], 2)
        loads = [a for a in plan.actions if a.type == "load_ammo"]
        self.assertEqual([a.payload["count"] for a in loads], [25, 25])

    def test_a_roboport_without_robots_in_the_depot_is_built_empty_and_says_so(self):
        planner, sketch, capabilities = self.mall_roboports(
            {"roboport": 1}, {"inserter": (30.5, 10.5)}
        )

        plan = planner.compile(sketch, capabilities)

        self.assertFalse([a for a in plan.actions if a.type == "load_ammo"])
        self.assertIn("no robots", plan.summary)

    def test_an_output_anchor_needs_a_registered_output(self):
        from factorio_companion.contracts.errors import MissionStrategyRequired

        # The belt line registered its chest; the inserter line never did.
        planner, sketch, capabilities = self.mall_roboports(
            {"roboport": 1}, {"transport-belt": (30.5, 10.5)}
        )
        planner.stage = replace(
            planner.stage,
            verification={
                **planner.stage.verification,
                "operations": [
                    {
                        "op": "place",
                        "id": "mall-roboport-1",
                        "entity": "roboport",
                        "count": 1,
                        "near": "output:inserter",
                    }
                ],
            },
        )
        with self.assertRaisesRegex(MissionStrategyRequired, "inserter"):
            planner.compile(sketch, capabilities)

    def test_unpowered_entities_need_no_poles(self):
        planner, sketch, capabilities = self.planner(
            [{"op": "place", "id": "a", "entity": "iron-chest", "count": 6}],
            {"iron-chest": 6},
            power_poles=False,
        )
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(plan.required_items, {"iron-chest": 6})

    def test_shortage_and_missing_power_are_reported(self):
        from factorio_companion.contracts.errors import MissionStrategyRequired

        planner, sketch, capabilities = self.planner(
            [{"op": "place", "id": "a", "entity": "radar", "count": 4}],
            {"radar": 1, "medium-electric-pole": 50},
        )
        with self.assertRaisesRegex(MissionStrategyRequired, "3 more radar"):
            planner.compile(sketch, capabilities)
        planner, sketch, capabilities = self.planner(
            [{"op": "place", "id": "a", "entity": "radar"}],
            {"radar": 1, "medium-electric-pole": 50},
            power_poles=False,
        )
        with self.assertRaisesRegex(MissionStrategyRequired, "no power pole"):
            planner.compile(sketch, capabilities)

    def test_a_large_solar_field_orders_its_poles_without_a_cycle(self):
        from factorio_companion.capabilities.site_support import (
            bind_explicit_power_connections,
        )

        planner, sketch, capabilities = self.planner(
            [
                {"op": "place", "id": "panels", "entity": "solar-panel", "count": 119},
                {
                    "op": "place",
                    "id": "storage",
                    "entity": "accumulator",
                    "count": 100,
                    "near": "panels",
                },
            ],
            {"solar-panel": 120, "accumulator": 120, "medium-electric-pole": 200},
        )
        plan = planner.compile(sketch, capabilities)

        # Binding the wires used to pick parents that contradicted the pole
        # chain and fail with "contains an unsatisfied dependency cycle".
        bound = bind_explicit_power_connections(
            plan, INDEX.catalog, planner.snapshot.site_context or {}
        )

        packaged = [
            action_id
            for package in bound.work_packages
            for action_id in package.action_ids
        ]
        self.assertCountEqual(packaged, [action.id for action in bound.actions])
        positions = {
            action.id: action.payload["position"] for action in bound.actions
        }
        for action in bound.actions:
            parent = action.payload.get("power_parent_action_id")
            if parent:
                # Every new pole waits for the pole its wire comes from.
                self.assertIn(parent, action.depends_on)
                self.assertEqual(
                    dict(action.payload["power_parent_position"]),
                    dict(positions[parent]),
                )

    SHORE = {
        # A lake south of y=20; the game reports one pump spot on its north shore.
        "water_samples": [
            {"x": x, "y": y} for x in range(20, 41) for y in range(20, 41)
        ],
        "offshore_pump_placements": [
            {
                "name": "offshore-pump",
                "position": {"x": 30.5, "y": 19.5},
                "direction": 8,
            }
        ],
    }
    STEAM_STOCK = {
        "steam-engine": 8,
        "boiler": 4,
        "offshore-pump": 2,
        "pipe": 200,
        "medium-electric-pole": 200,
    }

    def test_steam_engines_are_built_as_one_block_on_the_shore(self):
        from factorio_companion.geometry.fluid_routing import fluid_connection_points
        from factorio_companion.models import Position

        planner, sketch, capabilities = self.planner(
            [
                {"op": "place", "id": "engines", "entity": "steam-engine", "count": 4},
                {
                    "op": "place",
                    "id": "boilers",
                    "entity": "boiler",
                    "count": 2,
                    "near": "engines",
                },
                {
                    "op": "place",
                    "id": "pump",
                    "entity": "offshore-pump",
                    "near": "boilers",
                },
            ],
            self.STEAM_STOCK,
            site=self.SHORE,
        )
        plan = planner.compile(sketch, capabilities)

        self.assertEqual(plan.required_items["steam-engine"], 4)
        self.assertEqual(plan.required_items["boiler"], 2)
        self.assertEqual(plan.required_items["offshore-pump"], 1)
        self.assertGreater(plan.required_items["pipe"], 0)
        self.assertGreater(plan.required_items["medium-electric-pole"], 0)

        by_entity: dict[str, list] = {}
        for action in plan.actions:
            by_entity.setdefault(action.payload["entity"], []).append(action.payload)
        # The pump stands where the game said one can, not on dry land.
        pump = by_entity["offshore-pump"][0]
        self.assertEqual(dict(pump["position"]), {"x": 30.5, "y": 19.5})
        self.assertEqual(pump["direction"], 8)

        def tile(position):
            return (int(position["x"] // 1), int(position["y"] // 1))

        water = {(x, y) for x in range(20, 41) for y in range(20, 41)}
        pipes = {tile(value["position"]) for value in by_entity["pipe"]}
        entities = INDEX.catalog.entities

        def ports(name, production=""):
            return {
                (int(point.x // 1), int(point.y // 1))
                for value in by_entity[name]
                for point, _ in fluid_connection_points(
                    entities[name],
                    Position.from_dict(value["position"]),
                    direction=value["direction"],
                    production_type=production,
                )
            }

        def body(name):
            tiles = set()
            for value in by_entity[name]:
                spec = entities[name]
                x, y = value["position"]["x"], value["position"]["y"]
                tiles |= {
                    (int((x - spec.width / 2) // 1) + dx, int((y - spec.height / 2) // 1) + dy)
                    for dx in range(spec.width)
                    for dy in range(spec.height)
                }
            return tiles

        boilers, engines = body("boiler"), body("steam-engine")
        self.assertFalse((pipes | boilers | engines) & water)
        self.assertFalse(boilers & engines)
        self.assertFalse(pipes & (boilers | engines))
        # Water: pump outlet -> pipe run -> a boiler inlet.
        self.assertTrue(ports("offshore-pump", "output") & pipes)
        self.assertTrue(ports("boiler", "input") & pipes)
        # Steam: every boiler outlet opens into an engine, and no water pipe
        # touches an engine's open end.
        self.assertLessEqual(ports("boiler", "output"), engines)
        self.assertFalse(ports("steam-engine") & pipes)

    def test_engines_alone_get_their_boilers_pump_and_pipe(self):
        planner, sketch, capabilities = self.planner(
            [{"op": "place", "id": "engines", "entity": "steam-engine", "count": 4}],
            self.STEAM_STOCK,
            power_poles=False,
            site=self.SHORE,
        )
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(plan.required_items["boiler"], 2)
        self.assertEqual(plan.required_items["offshore-pump"], 1)
        # With no grid to join, the block still gets a pole of its own.
        self.assertGreater(plan.required_items["medium-electric-pole"], 0)

    def test_steam_without_a_shore_is_refused_with_the_reason(self):
        from factorio_companion.contracts.errors import MissionStrategyRequired

        planner, sketch, capabilities = self.planner(
            [{"op": "place", "id": "engines", "entity": "steam-engine", "count": 4}],
            self.STEAM_STOCK,
        )
        with self.assertRaisesRegex(MissionStrategyRequired, "no shore"):
            planner.compile(sketch, capabilities)

    @staticmethod
    def machine(x, recipe="", no_power=False):
        return {
            "name": "assembling-machine-2",
            "type": "assembling-machine",
            "force": "player",
            "position": {"x": x, "y": 20.5},
            "bounding_box": {
                "left_top": {"x": x - 1.2, "y": 19.3},
                "right_bottom": {"x": x + 1.2, "y": 21.7},
            },
            "recipe": recipe,
            "no_power": no_power or None,
        }

    def site(self, machines, producers=True):
        return {
            "blockers": machines,
            "power_poles": [
                {"position": {"x": 0.5, "y": -10.5}, "electric_network_id": 1},
                # A pole nobody feeds must not be mistaken for power.
                {"position": {"x": 30.5, "y": 25.5}, "electric_network_id": 2},
            ],
            "power_producers": (
                [{"name": "steam-engine", "electric_network_id": 1}]
                if producers
                else []
            ),
        }

    def test_connect_power_runs_poles_from_live_power_to_dark_machines(self):
        machines = [self.machine(x, "iron-gear-wheel", True) for x in (20.5, 24.5)]
        planner, sketch, capabilities = self.planner(
            [{"op": "connect_power", "id": "east"}],
            {"medium-electric-pole": 50},
            site=self.site(machines),
        )
        self.assertEqual(planner.supports(sketch, capabilities), (True, ()))

        plan = planner.compile(sketch, capabilities)

        self.assertEqual(set(plan.required_items), {"medium-electric-pole"})
        covering = [a for a in plan.actions if a.payload.get("must_power")]
        promised = {
            target["position"]["x"]
            for action in covering
            for target in action.payload["must_power"]
        }
        self.assertEqual(promised, {20.5, 24.5})
        # Every pole is within wire reach of the one before it, back to power.
        tiles = [(0, -11)] + [
            (int(a.payload["position"]["x"] - 0.5), int(a.payload["position"]["y"] - 0.5))
            for a in plan.actions
        ]
        for tile in tiles[1:]:
            self.assertTrue(
                any(
                    0 < (tile[0] - other[0]) ** 2 + (tile[1] - other[1]) ** 2 <= 81
                    for other in tiles
                )
            )
        self.assertNotIn((30, 25), tiles[1:])

    def test_connect_power_plan_survives_pole_binding_without_empty_packages(self):
        from factorio_companion.capabilities.site_support import (
            bind_explicit_power_connections,
        )
        from factorio_companion.contracts.compiled_execution import (
            encode_compiled_execution,
        )

        machines = [
            self.machine(x, "iron-gear-wheel", True) for x in (20.5, 24.5, 28.5, 32.5)
        ]
        site = self.site(machines)
        planner, sketch, capabilities = self.planner(
            [{"op": "connect_power", "id": "east"}],
            {"medium-electric-pole": 50},
            site=site,
        )
        plan = planner.compile(sketch, capabilities)
        self.assertGreater(len(plan.work_packages), 1)

        bound = bind_explicit_power_connections(plan, planner.catalog, site)

        # One pole chain belongs to one package; nothing empty is left behind.
        self.assertTrue(bound.work_packages)
        self.assertTrue(all(package.action_ids for package in bound.work_packages))
        self.assertEqual(
            sorted(a for package in bound.work_packages for a in package.action_ids),
            sorted(action.id for action in bound.actions),
        )
        encode_compiled_execution(bound.to_dict())

    def test_connect_power_is_refused_without_a_source_or_a_dark_machine(self):
        from factorio_companion.contracts.errors import MissionStrategyRequired

        dark = [self.machine(20.5, "iron-gear-wheel", True)]
        planner, sketch, capabilities = self.planner(
            [{"op": "connect_power", "id": "a"}],
            {"medium-electric-pole": 50},
            site=self.site(dark, producers=False),
        )
        with self.assertRaisesRegex(MissionStrategyRequired, "no working power source"):
            planner.compile(sketch, capabilities)
        planner, sketch, capabilities = self.planner(
            [{"op": "connect_power", "id": "a"}],
            {"medium-electric-pole": 50},
            site=self.site([self.machine(20.5, "iron-gear-wheel")]),
        )
        with self.assertRaisesRegex(MissionStrategyRequired, "without power"):
            planner.compile(sketch, capabilities)

    def test_add_machines_copies_the_existing_machine_and_recipe(self):
        planner, sketch, capabilities = self.planner(
            [{"op": "add_machines", "id": "more", "recipe": "copper-cable", "count": 4}],
            {"assembling-machine-2": 4, "medium-electric-pole": 50},
            site=self.site([self.machine(20.5, "copper-cable")]),
        )
        self.assertEqual(planner.supports(sketch, capabilities), (True, ()))

        plan = planner.compile(sketch, capabilities)

        machines = [
            a for a in plan.actions if a.payload["entity"] == "assembling-machine-2"
        ]
        self.assertEqual(len(machines), 4)
        self.assertEqual({a.payload["recipe"] for a in machines}, {"copper-cable"})
        self.assertTrue(all(a.payload["requires_power"] for a in machines))
        self.assertTrue(all(a.depends_on for a in machines))
        # Beside the existing machine, in one row, never on top of it.
        xs = sorted(a.payload["position"]["x"] for a in machines)
        self.assertEqual(len({a.payload["position"]["y"] for a in machines}), 1)
        self.assertEqual({a.payload["position"]["y"] for a in machines}, {20.5})
        self.assertEqual(xs, [24.5, 27.5, 30.5, 33.5])

    def test_add_machines_needs_an_existing_machine_on_that_recipe(self):
        from factorio_companion.contracts.errors import MissionStrategyRequired

        planner, sketch, capabilities = self.planner(
            [{"op": "add_machines", "id": "a", "recipe": "copper-cable", "count": 2}],
            {"assembling-machine-2": 4, "medium-electric-pole": 50},
            site=self.site([self.machine(20.5, "iron-gear-wheel")]),
        )
        with self.assertRaisesRegex(MissionStrategyRequired, "nothing to add to"):
            planner.compile(sketch, capabilities)


class TechnologyTargetTests(unittest.TestCase):
    TECHNOLOGIES = tuple(
        TechnologySpec.from_dict(value)
        for value in (
            {"name": "uranium-processing", "researched": True},
            {
                "name": "nuclear-power",
                "prerequisites": ["uranium-processing"],
                "effects": [{"type": "unlock-recipe", "recipe": "nuclear-reactor"}],
                "science_ingredients": {"automation-science-pack": 1},
                "unit_count": 800,
            },
            {
                "name": "oil-gathering",
                "science_ingredients": {"automation-science-pack": 1},
                "unit_count": 100,
            },
            {
                "name": "oil-processing",
                "prerequisites": ["oil-gathering"],
                "research_trigger": {"type": "mine-entity", "entity": "crude-oil"},
            },
            {"name": "plastics", "prerequisites": ["oil-processing"]},
            {
                "name": "steam-power",
                "research_trigger": {
                    "type": "craft-item",
                    "item": "iron-plate",
                    "count": 50,
                },
            },
            {"name": "engine", "prerequisites": ["steam-power"]},
        )
    )

    def stages(self, target):
        from factorio_companion.capabilities.research import (
            technology_progression_stages,
        )

        return technology_progression_stages("m", target, self.TECHNOLOGIES)

    def resolve(self, target):
        from factorio_companion.mission_blueprint import resolve_technology_target

        return resolve_technology_target(target, self.TECHNOLOGIES)

    def test_a_technology_name_is_kept(self):
        self.assertEqual(self.resolve("Nuclear power"), "nuclear-power")

    def test_a_recipe_name_becomes_the_technology_that_unlocks_it(self):
        # The model asked to research "nuclear-reactor", which is a recipe.
        self.assertEqual(self.resolve("nuclear-reactor"), "nuclear-power")

    def test_an_invented_technology_is_refused_by_name(self):
        with self.assertRaisesRegex(MissionEngineError, "no technology named warp"):
            self.resolve("warp")

    def test_a_trigger_nothing_can_satisfy_is_refused_up_front(self):
        with self.assertRaisesRegex(
            MissionEngineError, "steam-power unlocks by crafting 50 iron plate"
        ):
            self.resolve("engine")

    def test_research_behind_the_crude_oil_trigger_is_accepted(self):
        self.assertEqual(self.resolve("plastics"), "plastics")

    def test_research_without_a_trigger_stays_one_stage(self):
        (stage,) = self.stages("nuclear-power")
        self.assertEqual((stage.id, stage.kind), ("stage-010-research", "research"))
        self.assertEqual(stage.required_capabilities, ("nuclear-power",))

    def test_a_trigger_splits_the_path_into_research_build_research(self):
        before, trigger, after = self.stages("plastics")
        self.assertEqual(before.kind, "research")
        self.assertEqual(before.required_capabilities, ("oil-gathering",))
        self.assertEqual(trigger.kind, "construction")
        self.assertEqual(
            trigger.verification,
            {
                "domain": "research-trigger",
                "technology": "oil-processing",
                "trigger": {"type": "mine-entity", "entity": "crude-oil"},
            },
        )
        self.assertEqual(after.kind, "research")
        self.assertEqual(after.required_capabilities, ("plastics",))
        self.assertEqual(trigger.dependencies, (before.id,))
        self.assertEqual(after.dependencies, (trigger.id,))

    def test_the_factorio_21_entity_list_is_read_like_the_single_entity(self):
        from factorio_companion.capabilities.research import (
            describe_research_trigger,
            research_trigger_is_buildable,
        )

        listed = {"type": "mine-entity", "entities": ["crude-oil"]}
        self.assertTrue(research_trigger_is_buildable(listed))
        self.assertEqual(describe_research_trigger(listed), "mining crude oil")
        self.assertFalse(
            research_trigger_is_buildable(
                {"type": "mine-entity", "entities": ["uranium-ore"]}
            )
        )

    def test_a_trigger_technology_as_the_target_is_only_the_build(self):
        researched = tuple(
            replace(value, researched=True)
            if value.name == "oil-gathering"
            else value
            for value in self.TECHNOLOGIES
        )
        from factorio_companion.capabilities.research import (
            technology_progression_stages,
        )

        (stage,) = technology_progression_stages("m", "oil-processing", researched)
        self.assertEqual(stage.verification["domain"], "research-trigger")
        self.assertEqual(stage.dependencies, ())


class ResearchOrderTests(unittest.TestCase):
    def test_a_named_technology_becomes_a_research_mission(self):
        decision = decide("Research flammables")
        self.assertEqual(decision.intent, "create_mission")
        self.assertEqual(decision.mission_kind, "technology_progression")
        self.assertEqual(decision.completion_target, "flammables")
        self.assertTrue(decision.allow_research)
        self.assertIn("oil processing", decision.reply)

    def test_unlock_and_filler_words_name_the_same_technology(self):
        decision = decide("please unlock the oil processing technology.")
        self.assertEqual(decision.completion_target, "oil-processing")

    def test_a_researched_technology_is_answered_not_planned(self):
        decision = decide("research electronics")
        self.assertEqual(decision.intent, "reply")
        self.assertIn("already researched", decision.reply)

    def test_a_research_question_is_still_a_question(self):
        self.assertEqual(decide("What should I research next?").intent, "reply")


class StepVocabularyTests(unittest.TestCase):
    def test_new_kinds_parse_and_describe_themselves(self):
        power, more = parse_operations(
            [
                {"op": "connect_power", "id": "p", "entity": "", "count": 0},
                {"op": "add_machines", "id": "m", "recipe": "copper-cable", "count": 4},
            ]
        )
        self.assertIn("without power", power.describe())
        self.assertEqual(more.describe(), "4 more machines making copper-cable")
        with self.assertRaises(OperationError):
            parse_operations([{"op": "add_machines", "id": "m", "count": 4}])


if __name__ == "__main__":
    unittest.main()
