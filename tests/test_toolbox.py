import json
import unittest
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
    def __init__(self, supply=None):
        self._supply = dict(supply or {})

    def index(self, force):
        return INDEX

    def supply(self, force):
        return dict(self._supply)

    def observe(self, category, force, surface):
        return {"data": {}}


def decide(text: str, supply=None) -> ReasonerDecision:
    reasoner = CatalogReasoner(
        FakeSource(supply), RuleBasedReasoner(), is_mission_request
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

    def test_fluid_recipe_is_refused_offline(self):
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
        self.assertEqual(decision.intent, "refuse")
        self.assertIn("fluid recipe", decision.missing_capability)

    def test_placement_becomes_operations_without_geometry(self):
        decision = decide("Put up a radar", {"radar": 2})
        self.assertEqual(decision.mission_kind, "composed_operations")
        operation = decision.operations[0]
        self.assertEqual(operation["entity"], "radar")
        self.assertEqual(operation["count"], 1)
        self.assertNotIn("position", operation)
        parse_operations(list(decision.operations))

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

    def test_decision_tools_offer_compose_and_refuse(self):
        names = {tool["name"] for tool in OPENAI_DECISION_TOOLS}
        self.assertLessEqual({"compose_operations", "refuse"}, names)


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
    def planner(self, operations, inventory, power_poles=True, site=None):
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
            verification={"domain": "composed-operations", "operations": operations},
        )
        snapshot = WorldSnapshot.from_dict(
            {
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
                    "blockers": [{"position": {"x": -7.5, "y": -17.5}}],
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
            mission, stage, snapshot, INDEX.catalog
        )
        return planner, sketch, capabilities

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
            {"name": "oil-processing", "research_trigger": {"type": "mine-entity"}},
            {"name": "plastics", "prerequisites": ["oil-processing"]},
        )
    )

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

    def test_research_behind_a_world_trigger_is_refused_up_front(self):
        with self.assertRaisesRegex(MissionEngineError, "oil-processing requires"):
            self.resolve("plastics")


if __name__ == "__main__":
    unittest.main()
