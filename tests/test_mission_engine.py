import math
import unittest
from dataclasses import replace

from factorio_companion.copilot_models import (
    CapabilitySnapshot,
    GoalSpec,
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
    MissionStatus,
    PlanAction,
    PlanRevision,
    PlanSketch,
    ProductionBlock,
    RiskAssessment,
    StrategyCandidate,
    TechnologySpec,
    ValidationIssue,
)
from factorio_companion.mission_engine import (
    FluidChemistryCapabilityPlanner,
    MiningCapabilityPlanner,
    MissionBlueprintCompiler,
    MissionEngine,
    RocketConstructionCapabilityPlanner,
    RocketLaunchCapabilityPlanner,
    RuleBasedMissionStrategist,
    ScienceLabCapabilityPlanner,
    SmeltingCapabilityPlanner,
    SolidAssemblyCapabilityPlanner,
    TopologyValidationError,
    WaterFedAssemblyCapabilityPlanner,
    _select_strategy_candidate,
)
from factorio_companion.models import BridgeEvent, PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.procedural_planner import (
    Direction,
    ProceduralPlanner,
    PrototypeCatalog,
)
from factorio_companion.reasoners import ReasonerDecision, RuleBasedReasoner


def capability() -> CapabilitySnapshot:
    return CapabilitySnapshot.create(
        "player",
        10,
        recipes=["automation-science-pack"],
        machines=["assembling-machine-2"],
        entities=[
            "assembling-machine-2",
            "transport-belt",
            "fast-inserter",
            "medium-electric-pole",
            "steel-chest",
        ],
        surfaces=["nauvis"],
        technologies=["automation"],
    )


def snapshot() -> WorldSnapshot:
    return WorldSnapshot(
        10,
        [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
        surfaces=["nauvis"],
    )


class FakeMissionBridge:
    def __init__(self):
        self.capability = capability()
        self.technology_list = [
            TechnologySpec("automation", True, True),
            TechnologySpec(
                "rocket-silo",
                False,
                True,
                prerequisites=("automation",),
                science_ingredients={"automation-science-pack": 1},
                unit_count=100,
            ),
        ]
        self.mission_store = {}
        self.messages = []
        self.queued = []
        self.staged_plans = []

    def capabilities(self, force="player"):
        return self.capability

    def technologies(self, force="player", page_size=100):
        return list(self.technology_list)

    def prototype_catalog(self, force="player"):
        return {
            "items": [
                {"name": "transport-belt", "stack_size": 100},
                {"name": "assembling-machine-2", "stack_size": 50},
            ]
        }

    def stage_mission(self, mission, research_plans=()):
        stored = MissionState.from_dict(
            {
                **mission.to_dict(),
                "status": "awaiting_approval",
            }
        )
        self.mission_store[stored.spec.id] = stored
        return {"ok": True, "status": "awaiting_approval", "mission": stored.to_dict()}

    def missions(self, **_):
        return list(self.mission_store.values())

    def mission_step(self, mission_id):
        return {"ok": True, "mission": self.mission_store[mission_id].to_dict()}

    def queue_research(self, mission_id, stage_id, plan, capability_fingerprint):
        self.queued.append((mission_id, stage_id, plan, capability_fingerprint))
        mission = self.mission_store[mission_id]
        self.mission_store[mission_id] = MissionState.from_dict(
            {**mission.to_dict(), "status": "active"}
        )
        return {"ok": True, "status": "queued"}

    def snapshot(self):
        return snapshot()

    def validate_plan(self, plan):
        return {"ok": True, "status": "valid"}

    def stage_plan(self, plan):
        self.staged_plans.append(plan)
        return {"ok": True, "status": "approved"}

    def say(self, message, player_index=None, idempotency_key=""):
        self.messages.append((player_index, message, idempotency_key))
        return {"ok": True}


class StubProceduralPlanner:
    def plan(self, goal, world, catalog=None):
        return PlanRevision(
            "temporary-plan",
            1,
            goal,
            goal.title,
            "Compiled solid layout.",
            (
                PlanAction(
                    "build-machine",
                    "build",
                    "Build assembler.",
                    {
                        "entity": "assembling-machine-2",
                        "item": "assembling-machine-2",
                        "recipe": "automation-science-pack",
                        "position": {"x": 16.5, "y": 0.5},
                    },
                ),
            ),
            entity_previews=(
                {
                    "name": "assembling-machine-2",
                    "position": {"x": 16.5, "y": 0.5},
                },
            ),
            required_items={"assembling-machine-2": 1},
            risk=RiskAssessment(),
            anchor=Position(16, 0),
            expected_metrics={"estimated_power_kw": 150},
            revision_schema=2,
        )


class MissionEngineTests(unittest.TestCase):
    def test_schema_two_topology_gets_at_most_three_repairs(self):
        class RepairStrategist:
            def __init__(self):
                self.repairs = []

            def plan_sketch(self, mission, stage, capabilities, technologies):
                return PlanSketch(
                    "draft-0",
                    mission.spec.id,
                    stage.id,
                    stage.objective,
                    ("nauvis",),
                    sketch_schema=2,
                )

            def repair_plan_sketch(
                self,
                mission,
                stage,
                capabilities,
                technologies,
                previous,
                issues,
                attempt,
            ):
                self.repairs.append((attempt, issues[0].code))
                return replace(previous, id=f"draft-{attempt}")

        class RejectingEngine(MissionEngine):
            def __post_init__(self):
                self.attempts = 0

            def _compile_construction_once(self, *args, **kwargs):
                self.attempts += 1
                raise TopologyValidationError(
                    (
                        ValidationIssue(
                            "route_blocked",
                            "The selected logistics route is blocked.",
                            repair_options=("revise_logistics",),
                        ),
                    )
                )

        strategist = RepairStrategist()
        engine = RejectingEngine(
            bridge=FakeMissionBridge(),
            strategist=strategist,
        )
        engine.attempts = 0
        spec = MissionSpec(
            "repair-mission",
            "Build a production chain.",
            "Production chain",
            1,
            "player",
        )
        stage = MissionStage(
            "production",
            spec.id,
            1,
            "construction",
            "Build a production chain.",
        )
        mission = MissionState(
            spec,
            MissionEnvelope(
                spec.id,
                1,
                "player",
                ("nauvis",),
                ({"id": "zone", "surface": "nauvis"},),
            ),
            (stage,),
        )
        with self.assertRaises(TopologyValidationError):
            engine._compile_construction(
                mission,
                stage,
                capability(),
                (),
            )
        self.assertEqual(engine.attempts, 4)
        self.assertEqual(
            strategist.repairs,
            [
                (1, "route_blocked"),
                (2, "route_blocked"),
                (3, "route_blocked"),
            ],
        )

    def test_planning_snapshot_surveys_the_approved_zone_center(self):
        class SurveyBridge(FakeMissionBridge):
            def __init__(self):
                super().__init__()
                self.survey = None

            def inputs(self, force, surface, player_index):
                return []

            def site_context(self, surface, force, center, radius):
                self.survey = (surface, force, center, radius)
                return {"blockers": []}

        bridge = SurveyBridge()
        spec = MissionSpec(
            "survey-mission",
            "Survey the approved area.",
            "Survey",
            1,
            "player",
        )
        mission = MissionState(
            spec,
            MissionEnvelope(
                spec.id,
                1,
                "player",
                ("nauvis",),
                (
                    {
                        "id": "offset-zone",
                        "surface": "nauvis",
                        "left_top_x": -128,
                        "left_top_y": -256,
                        "right_bottom_x": 384,
                        "right_bottom_y": 256,
                    },
                ),
            ),
        )
        planned = MissionEngine(bridge=bridge)._planning_snapshot(mission)
        self.assertEqual(
            bridge.survey,
            (
                "nauvis",
                "player",
                {"x": 128.0, "y": 0.0},
                256,
            ),
        )
        self.assertEqual(planned.site_context, {"blockers": []})

    def test_strategy_reconsideration_requires_material_improvement_threshold(self):
        previous = StrategyCandidate(
            "old-a",
            "planner-a",
            "old-sketch",
            True,
            material_quote={"transport-belt": 100},
        )
        refreshed = StrategyCandidate(
            "new-a",
            "planner-a",
            "new-sketch",
            True,
            material_quote={"transport-belt": 100},
        )
        modest = StrategyCandidate(
            "new-b",
            "planner-b",
            "new-sketch",
            True,
            material_quote={"transport-belt": 90},
        )
        improved = StrategyCandidate(
            "better-b",
            "planner-b",
            "newer-sketch",
            True,
            material_quote={"transport-belt": 75},
        )
        self.assertEqual(
            _select_strategy_candidate(
                (modest, refreshed),
                previous,
                reconsider=True,
            ),
            refreshed,
        )
        self.assertEqual(
            _select_strategy_candidate(
                (improved, refreshed),
                previous,
                reconsider=True,
            ),
            improved,
        )

    def test_rule_reasoner_promotes_rocket_outcome_to_mission(self):
        event = BridgeEvent.from_dict(
            {
                "id": 7,
                "type": "user_order",
                "player_index": 1,
                "text": "launch a rocket for me",
            }
        )
        decision = RuleBasedReasoner().decide(event, snapshot(), [])
        self.assertEqual(decision.intent, "create_mission")
        self.assertEqual(decision.mission_kind, "rocket_launch")
        self.assertEqual(decision.completion_target, "rocket-launch")

    def test_rule_reasoner_promotes_north_deposit_rail_request_to_mission(self):
        event = BridgeEvent.from_dict(
            {
                "id": 71,
                "type": "user_order",
                "player_index": 1,
                "text": (
                    "We have large copper and iron deposits up north. "
                    "Set up a railroad depot and mine to collect them."
                ),
            }
        )
        decision = RuleBasedReasoner().decide(event, snapshot(), [])
        self.assertEqual(decision.intent, "create_mission")
        self.assertEqual(decision.mission_kind, "rail_outpost")
        self.assertTrue(decision.allow_research)

    def test_rail_blueprint_researches_only_locked_capabilities_then_builds(self):
        decision = ReasonerDecision(
            "create_mission",
            "",
            "",
            "North ore rail outpost",
            mission_kind="rail_outpost",
            mission_objective="Mine northern iron and copper by rail.",
        )
        technologies = (
            TechnologySpec("railway", False, True),
            TechnologySpec(
                "automated-rail-transportation",
                False,
                True,
                prerequisites=("railway",),
            ),
            TechnologySpec("fast-inserter", True, True),
        )
        mission = MissionBlueprintCompiler().compile(
            decision,
            BridgeEvent.from_dict(
                {"id": 72, "type": "user_order", "player_index": 1}
            ),
            snapshot(),
            capability(),
            technologies,
            {
                "items": [
                    {"name": name}
                    for name in (
                        "rail",
                        "train-stop",
                        "locomotive",
                        "cargo-wagon",
                        "electric-mining-drill",
                        "transport-belt",
                        "fast-inserter",
                        "medium-electric-pole",
                        "steel-chest",
                        "coal",
                    )
                ]
            },
        )
        self.assertEqual(
            mission.spec.constraints["allowed_technologies"],
            [
                "railway",
                "automated-rail-transportation",
                "fast-inserter",
            ],
        )
        self.assertIn("rail", mission.envelope.material_budget)
        self.assertEqual(mission.envelope.max_risk.value, "medium")
        by_id = {stage.id: stage for stage in mission.stages}
        research = by_id["stage-010-research-rail-logistics"]
        construction = by_id["stage-020-north-ore-rail-outpost"]
        self.assertEqual(
            research.required_capabilities,
            ("railway", "automated-rail-transportation"),
        )
        self.assertEqual(construction.dependencies, (research.id,))
        self.assertEqual(
            construction.verification["domain"],
            "rail-deliveries",
        )
        self.assertEqual(
            construction.verification["output_rates"],
            {"iron-ore": 900.0, "copper-ore": 900.0},
        )

    def test_blueprint_binds_live_surface_budget_and_progression_stages(self):
        decision = ReasonerDecision(
            "create_mission",
            "",
            "",
            "Launch a rocket",
            mission_kind="rocket_launch",
            mission_objective="Launch one rocket.",
            completion_target="rocket-launch",
            completion_amount=1,
        )
        event = BridgeEvent.from_dict(
            {"id": 8, "type": "user_order", "player_index": 1}
        )
        mission = MissionBlueprintCompiler().compile(
            decision,
            event,
            snapshot(),
            capability(),
            (
                TechnologySpec("automation", True, True),
                TechnologySpec("rocket-silo", False, True),
            ),
            {
                "items": [
                    {"name": "transport-belt"},
                    {"name": "rocket-silo"},
                ]
            },
        )
        self.assertEqual(mission.envelope.approved_surfaces, ("nauvis",))
        self.assertEqual(
            mission.envelope.material_budget,
            {"rocket-silo": 2, "transport-belt": 12000},
        )
        self.assertIn(
            "stage-130-research-rocket-silo",
            {stage.id for stage in mission.stages},
        )
        by_id = {stage.id: stage for stage in mission.stages}
        self.assertTrue(
            by_id["stage-036-transport-belt-supply"].verification[
                "register_supply"
            ]
        )
        self.assertTrue(
            by_id["stage-037-inserter-supply"].verification[
                "register_supply"
            ]
        )
        self.assertEqual(
            by_id["stage-030-mining"].verification["output_rates"],
            {
                "iron-ore": 600.0,
                "copper-ore": 240.0,
                "coal": 120.0,
                "stone": 60.0,
            },
        )
        self.assertEqual(
            by_id["stage-035-smelting"].verification["output_rates"],
            {
                "iron-plate": 600.0,
                "copper-plate": 240.0,
            },
        )
        self.assertFalse(mission.envelope.allow_deconstruction)

    def test_rocket_blueprint_decomposes_blue_science_into_fluid_and_solid_stages(self):
        decision = ReasonerDecision(
            "create_mission",
            "",
            "",
            "Launch a rocket",
            mission_kind="rocket_launch",
            mission_objective="Launch one rocket.",
            completion_target="rocket-launch",
            completion_amount=1,
        )
        mission = MissionBlueprintCompiler().compile(
            decision,
            BridgeEvent.from_dict(
                {"id": 81, "type": "user_order", "player_index": 1}
            ),
            snapshot(),
            capability(),
            (
                TechnologySpec("logistic-science-pack", False, True),
                TechnologySpec("chemical-science-pack", False, True),
                TechnologySpec("rocket-silo", False, True),
            ),
            {"items": [{"name": "transport-belt"}]},
        )
        by_id = {stage.id: stage for stage in mission.stages}
        self.assertEqual(
            by_id["stage-080-chemical-precursors"].verification["domain"],
            "fluids-chemistry",
        )
        self.assertEqual(
            by_id["stage-080-chemical-precursors"].verification["output_rates"],
            {"plastic-bar": 180.0, "sulfur": 30.0},
        )
        self.assertEqual(
            by_id["stage-052-capacity-mining"].verification["output_rates"],
            {
                "iron-ore": 1230.0,
                "copper-ore": 1080.0,
                "coal": 600.0,
                "stone": 300.0,
            },
        )
        self.assertEqual(
            by_id[
                "stage-076-campaign-plate-capacity"
            ].verification["output_rates"],
            {"iron-plate": 600.0, "copper-plate": 480.0},
        )
        self.assertEqual(
            by_id["stage-077-electronic-circuit"].dependencies,
            ("stage-076-campaign-plate-capacity",),
        )
        self.assertEqual(
            by_id["stage-081-advanced-circuit"].dependencies,
            ("stage-080-chemical-precursors",),
        )
        self.assertEqual(
            by_id["stage-082-chemical-science-pack"].verification["domain"],
            "solid-assembly",
        )
        self.assertEqual(
            by_id["stage-082-chemical-science-pack"].dependencies,
            ("stage-081-advanced-circuit",),
        )
        self.assertEqual(
            by_id["stage-082-chemical-science-pack"].verification[
                "target_rate_per_minute"
            ],
            15.0,
        )

    def test_rocket_blueprint_adds_secondary_smelting_and_starter_advanced_rates(self):
        decision = ReasonerDecision(
            "create_mission",
            "",
            "",
            "Launch a rocket",
            mission_kind="rocket_launch",
            mission_objective="Launch one rocket.",
            completion_target="rocket-launch",
            completion_amount=1,
        )
        mission = MissionBlueprintCompiler().compile(
            decision,
            BridgeEvent.from_dict(
                {"id": 82, "type": "user_order", "player_index": 1}
            ),
            snapshot(),
            capability(),
            (
                TechnologySpec("production-science-pack", False, True),
                TechnologySpec("utility-science-pack", False, True),
            ),
            {"items": [{"name": "transport-belt"}]},
        )
        by_id = {stage.id: stage for stage in mission.stages}
        self.assertEqual(
            by_id["stage-095-advanced-smelting"].verification["output_rates"],
            {"steel-plate": 45.0, "stone-brick": 20.0},
        )
        self.assertEqual(
            by_id["stage-100-production-science-pack"].dependencies,
            ("stage-098-productivity-module",),
        )
        self.assertEqual(
            [
                by_id[f"stage-0{sequence}-{item}"].verification[
                    "target_rate_per_minute"
                ]
                for sequence, item in (
                    (96, "rail"),
                    (97, "electric-furnace"),
                    (98, "productivity-module"),
                )
            ],
            [45.0, 2.0, 2.0],
        )
        self.assertEqual(
            by_id["stage-100-production-science-pack"].verification[
                "target_rate_per_minute"
            ],
            4.0,
        )
        self.assertEqual(
            by_id["stage-120-utility-science-pack"].verification[
                "target_rate_per_minute"
            ],
            3.0,
        )

    def test_engine_stages_game_authoritative_mission(self):
        bridge = FakeMissionBridge()
        engine = MissionEngine(bridge=bridge)
        event = BridgeEvent.from_dict(
            {
                "id": 9,
                "type": "user_order",
                "player_index": 1,
                "text": "launch a rocket",
            }
        )
        decision = RuleBasedReasoner().decide(event, snapshot(), [])
        mission = engine.stage_from_decision(event, snapshot(), decision)
        self.assertEqual(mission.status, MissionStatus.AWAITING_APPROVAL)
        self.assertIn(mission.spec.id, bridge.mission_store)
        self.assertTrue(any("ready for review" in value[1] for value in bridge.messages))

    def test_research_stage_uses_deterministic_prerequisite_closure(self):
        bridge = FakeMissionBridge()
        spec = MissionSpec("mission-1", "Research rocket silo.", "Rocket", 1, "player")
        envelope = MissionEnvelope(
            "mission-1",
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
            material_budget={"transport-belt": 10},
            power_budget_kw=1000,
            area_budget_tiles=1000,
        )
        stage = MissionStage(
            "research",
            "mission-1",
            1,
            "research",
            "Research rocket silo.",
            required_capabilities=("rocket-silo",),
        )
        bridge.mission_store[spec.id] = MissionState(
            spec,
            envelope,
            (stage,),
            status=MissionStatus.PAUSED_STRATEGY,
            current_stage_id=stage.id,
        )
        result = MissionEngine(bridge=bridge).advance_mission(spec.id)
        self.assertEqual(result.status, MissionStatus.ACTIVE)
        self.assertEqual(bridge.queued[0][2].technologies, ("rocket-silo",))

    def test_solid_adapter_binds_plan_to_mission_envelope(self):
        spec = MissionSpec("mission-2", "Build science.", "Science", 1, "player")
        envelope = MissionEnvelope(
            "mission-2",
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
            material_budget={"assembling-machine-2": 10},
            power_budget_kw=1000,
            area_budget_tiles=1000,
        )
        stage = MissionStage(
            "science",
            spec.id,
            1,
            "construction",
            "Build automation science.",
            verification={
                "domain": "solid-assembly",
                "target_item": "automation-science-pack",
                "target_rate_per_minute": 60,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capability(),
            (),
        )
        adapter = SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            snapshot(),
            PrototypeCatalog.from_dict(None),
            StubProceduralPlanner(),
        )
        plan = adapter.compile(sketch, capability())
        self.assertEqual(plan.revision_schema, 3)
        self.assertEqual(plan.mission_id, mission.spec.id)
        self.assertEqual(plan.mission_envelope_hash, envelope.envelope_hash)
        self.assertEqual(
            plan.mission_quote["materials"],
            {"assembling-machine-2": 1},
        )

    def test_batch_supply_is_not_registered_as_continuous_production(self):
        spec = MissionSpec(
            "mission-batch-supply",
            "Replenish belts.",
            "Belt supply",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
        )
        stage = MissionStage(
            "belt-supply",
            spec.id,
            1,
            "construction",
            "Replenish belts.",
            verification={
                "domain": "solid-assembly",
                "target_item": "transport-belt",
                "target_rate_per_minute": 120,
                "register_supply": True,
                "batch_production": True,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [{"name": "steel-chest", "stack_size": 50}],
                "entities": [
                    {
                        "name": "steel-chest",
                        "item": "steel-chest",
                        "type": "container",
                    }
                ],
            }
        )
        adapter = SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            snapshot(),
            catalog,
            StubProceduralPlanner(),
        )
        chest = PlanAction(
            "build-output-chest",
            "build",
            "Build output chest.",
            {
                "entity": "steel-chest",
                "item": "steel-chest",
                "position": {"x": 20.5, "y": 0.5},
                "block_id": "block-belts",
            },
        )
        base = PlanRevision(
            "batch-plan",
            1,
            GoalSpec(
                "batch-goal",
                "Replenish belts.",
                "Replenish belts.",
                1,
                "player",
                "nauvis",
                target_item="transport-belt",
                target_rate=120,
            ),
            "Belt supply",
            "Build a measured belt batch.",
            (chest,),
            production_blocks=(
                ProductionBlock(
                    "block-belts",
                    "transport-belt",
                    "assembling-machine-2",
                    1,
                    0,
                    Position(16.5, 0.5),
                    {"iron-plate": 180},
                    {"transport-belt": 120},
                    (),
                    (chest.id,),
                    {
                        "left_top_x": 16,
                        "left_top_y": -2,
                        "right_bottom_x": 21,
                        "right_bottom_y": 2,
                    },
                ),
            ),
        )

        plan = adapter._register_output_contracts(
            base,
            "transport-belt",
            120,
        )

        self.assertFalse(
            any(action.type == "register_input" for action in plan.actions)
        )
        supply = next(
            action for action in plan.actions if action.type == "register_supply"
        )
        self.assertEqual(supply.depends_on, (chest.id,))
        self.assertEqual(plan.verification.contracts["endpoints"], [])
        self.assertTrue(
            plan.verification.contracts[
                "pause_and_release_inputs_on_complete"
            ]
        )

    def test_advanced_assembly_reports_an_unresolved_fluid_boundary(self):
        spec = MissionSpec(
            "mission-advanced",
            "Build utility science.",
            "Utility science",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -64,
                    "left_top_y": -64,
                    "right_bottom_x": 128,
                    "right_bottom_y": 128,
                },
            ),
        )
        stage = MissionStage(
            "utility",
            spec.id,
            1,
            "construction",
            "Build utility science.",
            verification={
                "domain": "advanced-assembly",
                "target_item": "utility-science-pack",
                "target_rate_per_minute": 6,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        advanced_capability = CapabilitySnapshot.create(
            "player",
            10,
            recipes=["utility-science-pack", "processing-unit"],
            machines=["assembling-machine-2"],
            entities=["assembling-machine-2"],
            surfaces=["nauvis"],
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "utility-science-pack",
                        "energy": 21,
                        "categories": ["crafting"],
                        "ingredients": [
                            {"name": "processing-unit", "amount": 2},
                            {"name": "flying-robot-frame", "amount": 1},
                            {"name": "low-density-structure", "amount": 3},
                        ],
                        "products": [
                            {"name": "utility-science-pack", "amount": 3}
                        ],
                    },
                    {
                        "name": "processing-unit",
                        "energy": 10,
                        "categories": ["electronics-with-fluid"],
                        "ingredients": [
                            {"name": "electronic-circuit", "amount": 20},
                            {"name": "advanced-circuit", "amount": 2},
                            {
                                "name": "sulfuric-acid",
                                "amount": 5,
                                "type": "fluid",
                            },
                        ],
                        "products": [{"name": "processing-unit", "amount": 1}],
                    },
                ],
                "machines": [
                    {
                        "name": "assembling-machine-2",
                        "item": "assembling-machine-2",
                        "crafting_speed": 0.75,
                        "categories": ["crafting", "electronics-with-fluid"],
                    }
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            advanced_capability,
            (),
        )
        adapter = SolidAssemblyCapabilityPlanner(
            mission,
            stage,
            snapshot(),
            catalog,
            ProceduralPlanner(catalog),
        )
        supported, reasons = adapter.supports(sketch, advanced_capability)
        self.assertFalse(supported)
        self.assertTrue(
            any("fluid ingredients" in reason for reason in reasons),
            reasons,
        )

    def test_engine_binds_selected_strategy_and_capabilities_into_subplan(self):
        bridge = FakeMissionBridge()
        spec = MissionSpec("mission-strategy", "Build science.", "Science", 1, "player")
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
            material_budget={"assembling-machine-2": 10},
            power_budget_kw=1000,
            area_budget_tiles=1000,
        )
        stage = MissionStage(
            "science",
            spec.id,
            1,
            "construction",
            "Build automation science.",
            verification={
                "domain": "solid-assembly",
                "target_item": "automation-science-pack",
                "target_rate_per_minute": 60,
            },
        )
        mission = MissionState(
            spec,
            envelope,
            (stage,),
            status=MissionStatus.PAUSED_STRATEGY,
            current_stage_id=stage.id,
        )
        bridge.mission_store[spec.id] = mission
        MissionEngine(
            bridge=bridge,
            planner=StubProceduralPlanner(),
        )._compile_construction(
            mission,
            stage,
            bridge.capability,
            tuple(bridge.technology_list),
        )
        staged = bridge.staged_plans[0]
        self.assertEqual(
            staged.mission_quote["strategy_id"],
            f"{spec.id}-{stage.id}-sketch-{bridge.capability.fingerprint}:nauvis-solid-v3",
        )
        self.assertEqual(
            staged.mission_quote["capability_fingerprint"],
            bridge.capability.fingerprint,
        )

    def test_mining_compiler_creates_registered_outputs_in_two_packages(self):
        mining_capability = CapabilitySnapshot.create(
            "player",
            10,
            entities=[
                "electric-mining-drill",
                "steel-chest",
                "medium-electric-pole",
            ],
            surfaces=["nauvis"],
        )
        spec = MissionSpec("mission-3", "Mine ore.", "Mining", 1, "player")
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -64,
                    "left_top_y": -64,
                    "right_bottom_x": 128,
                    "right_bottom_y": 128,
                },
            ),
            material_budget={
                "electric-mining-drill": 10,
                "steel-chest": 10,
                "medium-electric-pole": 40,
            },
            power_budget_kw=1000,
            area_budget_tiles=40000,
        )
        stage = MissionStage(
            "mining",
            spec.id,
            1,
            "construction",
            "Mine ore.",
            verification={
                "domain": "mining",
                "output_rates": {"iron-ore": 60, "copper-ore": 30},
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        mining_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            site_context={
                "resource_samples_by_name": {
                    "iron-ore": [
                        {"position": {"x": 24.5, "y": 0.5}},
                        {"position": {"x": 28.5, "y": 0.5}},
                        {"position": {"x": 32.5, "y": 0.5}},
                        {"position": {"x": 36.5, "y": 0.5}},
                    ],
                    "copper-ore": [
                        {"position": {"x": 24.5, "y": 16.5}},
                        {"position": {"x": 28.5, "y": 16.5}},
                    ],
                },
                "power_poles": [
                    {"name": "medium-electric-pole", "position": {"x": 0.5, "y": 0.5}}
                ],
                "blockers": [
                    {
                        "name": "transport-belt",
                        "position": {"x": 22.5, "y": 0.5},
                        "bounding_box": {
                            "left_top": {"x": 22.1, "y": 0.1},
                            "right_bottom": {"x": 22.9, "y": 0.9},
                        },
                    }
                ],
            },
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            mining_capability,
            (),
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [
                    {"name": "electric-mining-drill", "stack_size": 50},
                    {"name": "steel-chest", "stack_size": 50},
                    {"name": "medium-electric-pole", "stack_size": 50},
                ],
                "entities": [
                    {"name": "electric-mining-drill", "type": "mining-drill"},
                    {"name": "steel-chest", "type": "container"},
                    {
                        "name": "medium-electric-pole",
                        "type": "electric-pole",
                        "max_wire_distance": 9,
                    },
                ],
            }
        )
        planner = MiningCapabilityPlanner(
            mission,
            stage,
            mining_snapshot,
            catalog,
        )
        supported, reasons = planner.supports(sketch, mining_capability)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, mining_capability)
        self.assertEqual(len(plan.work_packages), 2)
        self.assertNotIn(
            {"x": 24.5, "y": 0.5},
            [
                action.payload["position"]
                for action in plan.actions
                if action.payload.get("entity") == "electric-mining-drill"
            ],
        )
        self.assertEqual(
            len([action for action in plan.actions if action.type == "register_input"]),
            3,
        )
        self.assertTrue(
            all(
                action.depends_on
                for action in plan.actions
                if action.type == "register_input"
            )
        )
        build_tiles = {
            (
                math.floor(
                    Position.from_dict(action.payload["position"]).x
                ),
                math.floor(
                    Position.from_dict(action.payload["position"]).y
                ),
            )
            for action in plan.actions
            if action.type == "build"
        }
        for action in plan.actions:
            if action.type != "register_input":
                continue
            self.assertIn(
                action.payload["egress_direction"],
                (
                    Direction.NORTH,
                    Direction.EAST,
                    Direction.SOUTH,
                    Direction.WEST,
                ),
            )
            for key in (
                "egress_inserter_position",
                "egress_belt_position",
            ):
                position = Position.from_dict(action.payload[key])
                self.assertNotIn(
                    (math.floor(position.x), math.floor(position.y)),
                    build_tiles,
                )
        self.assertEqual(plan.verification.domain, "mining-outputs")
        self.assertEqual(
            {
                target.item: target.minimum_rate_per_minute
                for target in plan.verification.targets
            },
            {"copper-ore": 27, "iron-ore": 54},
        )

    def test_smelting_compiler_consumes_ore_contracts_and_registers_plates(self):
        smelting_capability = CapabilitySnapshot.create(
            "player",
            10,
            recipes=["iron-plate", "copper-plate"],
            machines=["stone-furnace"],
            entities=[
                "stone-furnace",
                "steel-chest",
                "transport-belt",
                "inserter",
                "medium-electric-pole",
            ],
            surfaces=["nauvis"],
        )
        spec = MissionSpec("mission-4", "Smelt plates.", "Smelting", 1, "player")
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -128,
                    "left_top_y": -128,
                    "right_bottom_x": 256,
                    "right_bottom_y": 128,
                },
            ),
            material_budget={
                "stone-furnace": 100,
                "steel-chest": 100,
                "transport-belt": 5000,
                "inserter": 500,
                "medium-electric-pole": 500,
            },
            power_budget_kw=10000,
            area_budget_tiles=100000,
        )
        stage = MissionStage(
            "smelting",
            spec.id,
            1,
            "construction",
            "Smelt plates.",
            verification={"domain": "smelting"},
        )
        mission = MissionState(spec, envelope, (stage,))
        endpoints = []
        unit_number = 1
        for item, count, start_y in (
            ("iron-ore", 11, -60),
            ("copper-ore", 3, 20),
            ("coal", 2, 60),
        ):
            for index in range(count):
                endpoints.append(
                    {
                        "id": f"{item}-{index}",
                        "item": item,
                        "rate_per_minute": 30,
                        "unit_number": unit_number,
                        "position": {"x": -48.5, "y": start_y + index * 4 + 0.5},
                        "direction": 4,
                        "force": "player",
                        "surface": "nauvis",
                        "owner_player": 1,
                    }
                )
                unit_number += 1
        smelting_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {"name": "medium-electric-pole", "position": {"x": -64.5, "y": 0.5}}
                ],
                "blockers": [
                    {
                        "name": "steel-chest",
                        "type": "container",
                        "position": value["position"],
                    }
                    for value in endpoints
                ]
                + [
                    {
                        "name": "medium-electric-pole",
                        "type": "electric-pole",
                        "position": {"x": -24.5, "y": -2.5},
                    }
                ],
            },
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "iron-plate",
                        "energy": 3.2,
                        "categories": ["smelting"],
                        "ingredients": [{"name": "iron-ore", "amount": 1}],
                        "products": [{"name": "iron-plate", "amount": 1}],
                    },
                    {
                        "name": "copper-plate",
                        "energy": 3.2,
                        "categories": ["smelting"],
                        "ingredients": [{"name": "copper-ore", "amount": 1}],
                        "products": [{"name": "copper-plate", "amount": 1}],
                    },
                ],
                "machines": [
                    {
                        "name": "stone-furnace",
                        "item": "stone-furnace",
                        "crafting_speed": 1,
                        "categories": ["smelting"],
                        "entity_type": "furnace",
                    }
                ],
                "items": [
                    {"name": name, "stack_size": 50}
                    for name in (
                        "stone-furnace",
                        "steel-chest",
                        "transport-belt",
                        "inserter",
                        "medium-electric-pole",
                    )
                ],
                "entities": [
                    {"name": "stone-furnace", "type": "furnace"},
                    {"name": "steel-chest", "type": "container"},
                    {"name": "transport-belt", "type": "transport-belt"},
                    {"name": "inserter", "type": "inserter"},
                    {
                        "name": "medium-electric-pole",
                        "type": "electric-pole",
                        "max_wire_distance": 9,
                    },
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            smelting_capability,
            (),
        )
        planner = SmeltingCapabilityPlanner(
            mission,
            stage,
            smelting_snapshot,
            catalog,
        )
        supported, reasons = planner.supports(sketch, smelting_capability)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, smelting_capability)
        self.assertEqual(len(plan.work_packages), 2)
        self.assertEqual(plan.verification.domain, "smelting-outputs")
        register_actions = [
            action
            for action in plan.actions
            if action.type == "register_input"
        ]
        self.assertEqual(len(register_actions), 10)
        self.assertEqual(
            {
                item: sum(
                    float(action.payload["rate_per_minute"])
                    for action in register_actions
                    if action.payload["item"] == item
                )
                for item in ("iron-plate", "copper-plate")
            },
            {"iron-plate": 330, "copper-plate": 90},
        )
        self.assertTrue(
            all(
                float(action.payload["rate_per_minute"]) <= 45
                for action in register_actions
            )
        )
        self.assertEqual(
            {endpoint.item for endpoint in plan.input_endpoints},
            {"iron-ore", "copper-ore", "coal"},
        )
        build_tiles = {
            (
                math.floor(
                    Position.from_dict(action.payload["position"]).x
                ),
                math.floor(
                    Position.from_dict(action.payload["position"]).y
                ),
            )
            for action in plan.actions
            if action.type == "build"
        }
        world_blocker_tiles = {
            (
                math.floor(
                    Position.from_dict(value["position"]).x
                ),
                math.floor(
                    Position.from_dict(value["position"]).y
                ),
            )
            for value in (
                *smelting_snapshot.site_context["blockers"],
                *smelting_snapshot.site_context["power_poles"],
            )
        }
        for action in plan.actions:
            if action.type != "register_input":
                continue
            chest = Position.from_dict(action.payload["position"])
            egress_inserter = Position.from_dict(
                action.payload["egress_inserter_position"]
            )
            egress_belt = Position.from_dict(
                action.payload["egress_belt_position"]
            )
            self.assertEqual(action.payload["egress_direction"], Direction.SOUTH)
            self.assertEqual(egress_inserter, chest.offset(0, 1))
            self.assertEqual(egress_belt, chest.offset(0, 2))
            self.assertNotIn(
                (math.floor(egress_inserter.x), math.floor(egress_inserter.y)),
                build_tiles,
            )
            self.assertNotIn(
                (math.floor(egress_belt.x), math.floor(egress_belt.y)),
                build_tiles,
            )
            self.assertNotIn(
                (
                    math.floor(egress_inserter.x),
                    math.floor(egress_inserter.y),
                ),
                world_blocker_tiles,
            )
            self.assertNotIn(
                (math.floor(egress_belt.x), math.floor(egress_belt.y)),
                world_blocker_tiles,
            )
        self.assertNotIn(
            (-25, -3),
            {
                (
                    math.floor(
                        Position.from_dict(action.payload["position"]).x
                    ),
                    math.floor(
                        Position.from_dict(action.payload["position"]).y
                    ),
                )
                for action in plan.actions
                if action.type == "build"
            },
        )
        powered_positions = [Position(-64.5, 0.5)]
        protected_endpoint_egress = {
            (
                math.floor(endpoint["position"]["x"]) + offset_x,
                math.floor(endpoint["position"]["y"]) + offset_y,
            )
            for endpoint in endpoints
            for axis_x, axis_y in (
                (1, 0),
                (-1, 0),
                (0, 1),
                (0, -1),
            )
            for distance in (1, 2)
            for offset_x, offset_y in (
                (axis_x * distance, axis_y * distance),
            )
        }
        for action in plan.actions:
            if (
                action.type == "build"
                and action.payload.get("entity") == "medium-electric-pole"
            ):
                position = Position.from_dict(action.payload["position"])
                self.assertNotIn(
                    (math.floor(position.x), math.floor(position.y)),
                    protected_endpoint_egress,
                )
                self.assertLessEqual(
                    min(
                        (position.x - pole.x) ** 2
                        + (position.y - pole.y) ** 2
                        for pole in powered_positions
                    ),
                    8.5**2,
                )
                powered_positions.append(position)
        inserter_positions = [
            Position.from_dict(action.payload["position"])
            for action in plan.actions
            if action.type == "build"
            and action.payload.get("entity") == "inserter"
        ]
        self.assertGreater(len(inserter_positions), 23)
        for position in inserter_positions:
            self.assertTrue(
                any(
                    abs(position.x - pole.x) <= 2.5
                    and abs(position.y - pole.y) <= 2.5
                    for pole in powered_positions
                ),
                f"inserter at {position} has no planned pole coverage",
            )
        belts_by_tile = {}
        for action in plan.actions:
            if (
                action.type != "build"
                or action.payload.get("entity") != "transport-belt"
            ):
                continue
            role = action.description.rsplit(" for ", 1)[-1].rstrip(".")
            item = role.split(":", 1)[-1]
            position = Position.from_dict(action.payload["position"])
            belts_by_tile[
                (math.floor(position.x), math.floor(position.y))
            ] = item
        for tile, item in belts_by_tile.items():
            for neighbor in (
                (tile[0] + 1, tile[1]),
                (tile[0] - 1, tile[1]),
                (tile[0], tile[1] + 1),
                (tile[0], tile[1] - 1),
            ):
                neighbor_item = belts_by_tile.get(neighbor)
                self.assertIn(
                    neighbor_item,
                    (None, item),
                    f"{item} belt at {tile} touches {neighbor_item} at {neighbor}",
                )

        mixed_rows: dict[int, list[int]] = {}
        for action in plan.actions:
            if (
                action.type != "build"
                or action.payload.get("entity") != "transport-belt"
                or "mixed-input:" not in action.description
            ):
                continue
            position = Position.from_dict(action.payload["position"])
            mixed_rows.setdefault(math.floor(position.y), []).append(
                math.floor(position.x)
            )
        retry_blockers = [
            {
                "name": "rock-huge",
                "type": "simple-entity",
                "position": {
                    "x": min(columns) + 2.5,
                    "y": row_y + offset + 0.5,
                },
            }
            for row_y, columns in sorted(mixed_rows.items())
            for offset in (-1, 1)
        ]
        retry_context = dict(smelting_snapshot.site_context)
        retry_context["blockers"] = [
            *retry_context["blockers"],
            *retry_blockers,
        ]
        retry_plan = SmeltingCapabilityPlanner(
            mission,
            stage,
            replace(smelting_snapshot, site_context=retry_context),
            catalog,
        ).compile(sketch, smelting_capability)
        initial_furnace_rows = {
            math.floor(Position.from_dict(action.payload["position"]).y)
            for action in plan.actions
            if action.type == "build"
            and action.payload.get("entity") == "stone-furnace"
        }
        retry_furnace_rows = {
            math.floor(Position.from_dict(action.payload["position"]).y)
            for action in retry_plan.actions
            if action.type == "build"
            and action.payload.get("entity") == "stone-furnace"
        }
        self.assertNotEqual(retry_furnace_rows, initial_furnace_rows)

    def test_secondary_smelting_sizes_live_steel_and_brick_recipes(self):
        spec = MissionSpec(
            "mission-secondary-smelting",
            "Smelt steel and brick.",
            "Secondary smelting",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -64,
                    "left_top_y": -64,
                    "right_bottom_x": 128,
                    "right_bottom_y": 128,
                },
            ),
        )
        stage = MissionStage(
            "secondary-smelting",
            spec.id,
            1,
            "construction",
            "Smelt steel and brick.",
            verification={
                "domain": "smelting",
                "output_rates": {
                    "steel-plate": 60,
                    "stone-brick": 30,
                },
            },
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "steel-plate",
                        "energy": 16,
                        "categories": ["smelting"],
                        "ingredients": [{"name": "iron-plate", "amount": 5}],
                        "products": [{"name": "steel-plate", "amount": 1}],
                    },
                    {
                        "name": "stone-brick",
                        "energy": 3.2,
                        "categories": ["smelting"],
                        "ingredients": [{"name": "stone", "amount": 2}],
                        "products": [{"name": "stone-brick", "amount": 1}],
                    },
                ],
                "machines": [
                    {
                        "name": "stone-furnace",
                        "item": "stone-furnace",
                        "crafting_speed": 1,
                        "categories": ["smelting"],
                        "entity_type": "furnace",
                    }
                ],
            }
        )
        planner = SmeltingCapabilityPlanner(
            MissionState(spec, envelope, (stage,)),
            stage,
            snapshot(),
            catalog,
        )
        requirements = planner._input_requirements("stone-furnace")
        self.assertEqual(requirements["iron-plate"], 300)
        self.assertEqual(requirements["stone"], 60)
        self.assertAlmostEqual(requirements["coal"], 24.3)

    def test_fluid_compiler_uses_live_ports_and_registers_precursors(self):
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            recipes=[
                "basic-oil-processing",
                "plastic-bar",
                "sulfur",
            ],
            machines=["oil-refinery", "chemical-plant"],
            entities=[
                "pumpjack",
                "oil-refinery",
                "chemical-plant",
                "offshore-pump",
                "pipe",
                "transport-belt",
                "inserter",
                "steel-chest",
                "medium-electric-pole",
            ],
            surfaces=["nauvis"],
        )
        spec = MissionSpec(
            "mission-fluid",
            "Make chemical precursors.",
            "Fluid chemistry",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -256,
                    "left_top_y": -256,
                    "right_bottom_x": 256,
                    "right_bottom_y": 256,
                },
            ),
            material_budget={
                "pumpjack": 20,
                "oil-refinery": 20,
                "chemical-plant": 20,
                "offshore-pump": 5,
                "pipe": 2000,
                "transport-belt": 1000,
                "inserter": 100,
                "steel-chest": 100,
                "medium-electric-pole": 500,
            },
            power_budget_kw=10000,
            area_budget_tiles=250000,
        )
        stage = MissionStage(
            "fluid-chemistry",
            spec.id,
            1,
            "construction",
            "Produce plastic and sulfur.",
            verification={
                "domain": "fluids-chemistry",
                "output_rates": {"plastic-bar": 180, "sulfur": 30},
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        coal_endpoint = {
            "id": "coal-output",
            "item": "coal",
            "rate_per_minute": 120,
            "unit_number": 101,
            "position": {"x": -180.5, "y": 80.5},
            "direction": 4,
            "force": "player",
            "surface": "nauvis",
            "owner_player": 1,
            "egress_direction": Direction.EAST,
            "egress_inserter_position": {"x": -179.5, "y": 80.5},
            "egress_belt_position": {"x": -178.5, "y": 80.5},
        }
        exhausted_coal_endpoint = {
            **coal_endpoint,
            "id": "coal-exhausted",
            "unit_number": 100,
            "position": {"x": -220.5, "y": 80.5},
            "available_rate_per_minute": 0,
            "egress_direction": Direction.EAST,
            "egress_inserter_position": {"x": -219.5, "y": 80.5},
            "egress_belt_position": {"x": -218.5, "y": 80.5},
        }
        fluid_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=[exhausted_coal_endpoint, coal_endpoint],
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -200.5, "y": -100.5},
                    }
                ],
                "resource_samples_by_name": {
                    "crude-oil": [
                        {
                            "position": {
                                "x": -180.5 + (index % 5) * 8,
                                "y": -72.5 + (index // 5) * 8,
                            }
                        }
                        for index in range(10)
                    ]
                },
                "offshore_pump_placements": [
                    {
                        "position": {"x": -210.5, "y": -124.5},
                        "direction": 0,
                    }
                ],
                "blockers": [
                    {
                        "name": "steel-chest",
                        "type": "container",
                        "position": coal_endpoint["position"],
                    },
                    {
                        "name": "electric-mining-drill",
                        "type": "mining-drill",
                        "position": {"x": -176.5, "y": 80.5},
                        "bounding_box": {
                            "left_top": {"x": -177.9, "y": 79.1},
                            "right_bottom": {
                                "x": -175.1,
                                "y": 81.9,
                            },
                        },
                    },
                    {
                        "name": "steel-chest",
                        "type": "container",
                        "position": exhausted_coal_endpoint["position"],
                    },
                    *[
                        {
                            "name": "transport-belt",
                            "type": "transport-belt",
                            "position": {
                                "x": -220.5 + offset_x,
                                "y": 80.5 + offset_y,
                            },
                        }
                        for offset_x, offset_y in (
                            (1, 0),
                            (2, 0),
                            (-1, 0),
                            (-2, 0),
                            (0, 1),
                            (0, 2),
                            (0, -1),
                            (0, -2),
                        )
                    ],
                ],
            },
        )
        chemical_input_one = {
            "positions": [
                {"x": -1, "y": -1},
                {"x": 1, "y": -1},
                {"x": 1, "y": 1},
                {"x": -1, "y": 1},
            ],
            "direction": 0,
        }
        chemical_input_two = {
            "positions": [
                {"x": 1, "y": -1},
                {"x": 1, "y": 1},
                {"x": -1, "y": 1},
                {"x": -1, "y": -1},
            ],
            "direction": 0,
        }
        refinery_input_one = {
            "positions": [
                {"x": -1, "y": 2},
                {"x": -2, "y": -1},
                {"x": 1, "y": -2},
                {"x": 2, "y": 1},
            ],
            "direction": 8,
        }
        refinery_input_two = {
            "positions": [
                {"x": 1, "y": 2},
                {"x": -2, "y": 1},
                {"x": -1, "y": -2},
                {"x": 2, "y": -1},
            ],
            "direction": 8,
        }
        refinery_output_one = {
            "positions": [
                {"x": -2, "y": -2},
                {"x": 2, "y": -2},
                {"x": 2, "y": 2},
                {"x": -2, "y": 2},
            ],
            "direction": 0,
        }
        refinery_output_two = {
            "positions": [
                {"x": 0, "y": -2},
                {"x": 2, "y": 0},
                {"x": 0, "y": 2},
                {"x": -2, "y": 0},
            ],
            "direction": 0,
        }
        refinery_output_three = {
            "positions": [
                {"x": 2, "y": -2},
                {"x": 2, "y": 2},
                {"x": -2, "y": 2},
                {"x": -2, "y": -2},
            ],
            "direction": 0,
        }
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "basic-oil-processing",
                        "energy": 5,
                        "categories": ["oil-processing"],
                        "ingredients": [
                            {
                                "name": "crude-oil",
                                "amount": 100,
                                "type": "fluid",
                                "fluidbox_index": 2,
                            }
                        ],
                        "products": [
                            {
                                "name": "petroleum-gas",
                                "amount": 45,
                                "type": "fluid",
                                "fluidbox_index": 3,
                            }
                        ],
                    },
                    {
                        "name": "plastic-bar",
                        "energy": 1,
                        "categories": ["chemistry"],
                        "ingredients": [
                            {"name": "coal", "amount": 1},
                            {
                                "name": "petroleum-gas",
                                "amount": 20,
                                "type": "fluid",
                            },
                        ],
                        "products": [{"name": "plastic-bar", "amount": 2}],
                    },
                    {
                        "name": "sulfur",
                        "energy": 1,
                        "categories": ["chemistry"],
                        "ingredients": [
                            {"name": "water", "amount": 30, "type": "fluid"},
                            {
                                "name": "petroleum-gas",
                                "amount": 30,
                                "type": "fluid",
                            },
                        ],
                        "products": [{"name": "sulfur", "amount": 2}],
                    },
                ],
                "machines": [
                    {
                        "name": "oil-refinery",
                        "item": "oil-refinery",
                        "crafting_speed": 1,
                        "categories": ["oil-processing"],
                        "entity_type": "assembling-machine",
                        "collision_box": {
                            "left_top": {"x": -2.4, "y": -2.4},
                            "right_bottom": {"x": 2.4, "y": 2.4},
                        },
                        "energy_usage_kw": 420,
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "input",
                                "pipe_connections": [refinery_input_one],
                            },
                            {
                                "index": 2,
                                "production_type": "input",
                                "pipe_connections": [refinery_input_two],
                            },
                            {
                                "index": 3,
                                "production_type": "output",
                                "pipe_connections": [refinery_output_one],
                            },
                            {
                                "index": 4,
                                "production_type": "output",
                                "pipe_connections": [refinery_output_two],
                            },
                            {
                                "index": 5,
                                "production_type": "output",
                                "pipe_connections": [refinery_output_three],
                            },
                        ],
                    },
                    {
                        "name": "chemical-plant",
                        "item": "chemical-plant",
                        "crafting_speed": 1,
                        "categories": ["chemistry"],
                        "energy_usage_kw": 210,
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "input",
                                "pipe_connections": [chemical_input_one],
                            },
                            {
                                "index": 2,
                                "production_type": "input",
                                "pipe_connections": [chemical_input_two],
                            },
                        ],
                    },
                ],
                "items": [
                    {"name": name, "stack_size": 50}
                    for name in (
                        "pumpjack",
                        "oil-refinery",
                        "chemical-plant",
                        "offshore-pump",
                        "pipe",
                        "transport-belt",
                        "inserter",
                        "steel-chest",
                        "medium-electric-pole",
                    )
                ],
                "entities": [
                    {
                        "name": "pumpjack",
                        "type": "mining-drill",
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "output",
                                "pipe_connections": [
                                    {
                                        "positions": [
                                            {"x": 1, "y": -1},
                                            {"x": 1, "y": -1},
                                            {"x": -1, "y": 1},
                                            {"x": -1, "y": 1},
                                        ],
                                        "direction": 0,
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "name": "offshore-pump",
                        "type": "offshore-pump",
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "output",
                                "pipe_connections": [
                                    {
                                        "positions": [
                                            {"x": 0, "y": 0},
                                            {"x": 0, "y": 0},
                                            {"x": 0, "y": 0},
                                            {"x": 0, "y": 0},
                                        ],
                                        "direction": 8,
                                    }
                                ],
                            }
                        ],
                    },
                    {"name": "oil-refinery", "type": "assembling-machine"},
                    {"name": "chemical-plant", "type": "assembling-machine"},
                    {"name": "pipe", "type": "pipe"},
                    {"name": "transport-belt", "type": "transport-belt"},
                    {"name": "inserter", "type": "inserter"},
                    {"name": "steel-chest", "type": "container"},
                    {
                        "name": "medium-electric-pole",
                        "type": "electric-pole",
                        "supply_area_distance": 3.5,
                        "max_wire_distance": 9,
                    },
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )
        planner = FluidChemistryCapabilityPlanner(
            mission,
            stage,
            fluid_snapshot,
            catalog,
        )
        refinery = catalog.machines["oil-refinery"]
        refinery_recipe = catalog.recipes["basic-oil-processing"]
        self.assertEqual(
            planner._recipe_fluid_connection(
                refinery,
                refinery_recipe,
                "crude-oil",
                Position(0.5, 0.5),
                production_type="input",
                prefer="west",
                direction=Direction.EAST,
            )[0],
            Position(-2.5, 1.5),
        )
        self.assertEqual(
            planner._recipe_fluid_connection(
                refinery,
                refinery_recipe,
                "petroleum-gas",
                Position(0.5, 0.5),
                production_type="output",
                prefer="east",
                direction=Direction.EAST,
            )[0],
            Position(3.5, 2.5),
        )
        supported, reasons = planner.supports(sketch, capabilities)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(
            {endpoint.id for endpoint in plan.input_endpoints},
            {"coal-output"},
        )
        coal_source = next(
            action
            for action in plan.actions
            if action.payload.get("block_id") == "source-coal-output"
        )
        self.assertEqual(
            coal_source.payload["position"],
            coal_endpoint["egress_inserter_position"],
        )
        self.assertEqual(
            coal_source.payload["direction"],
            Direction.WEST,
        )
        self.assertEqual(plan.verification.domain, "fluid-chemistry-outputs")
        self.assertEqual(
            {
                action.payload["item"]
                for action in plan.actions
                if action.type == "register_input"
            },
            {"plastic-bar", "sulfur"},
        )
        self.assertEqual(plan.required_items["oil-refinery"], 5)
        self.assertEqual(plan.required_items["chemical-plant"], 3)
        self.assertEqual(plan.required_items["pumpjack"], 9)
        self.assertEqual(len(plan.work_packages), 2)
        pipe_fluids = {
            action.payload["fluid"]
            for action in plan.actions
            if action.payload.get("entity") == "pipe"
        }
        self.assertEqual(
            pipe_fluids,
            {"crude-oil", "petroleum-gas", "water"},
        )
        coal_trunk = [
            action
            for action in plan.actions
            if action.payload.get("block_id") == "chemistry-input-coal"
            and action.payload.get("entity") == "transport-belt"
        ]
        self.assertGreater(len(coal_trunk), 1)
        self.assertEqual(
            {action.payload["direction"] for action in coal_trunk},
            {Direction.NORTH},
        )
        pole_positions = [
            Position(-200.5, -100.5),
            *(
                Position.from_dict(action.payload["position"])
                for action in plan.actions
                if action.payload.get("entity") == "medium-electric-pole"
            ),
        ]
        for action in plan.actions:
            if not str(action.payload.get("entity", "")).endswith("inserter"):
                continue
            position = Position.from_dict(action.payload["position"])
            self.assertTrue(
                any(
                    abs(position.x - pole.x) <= 3.5
                    and abs(position.y - pole.y) <= 3.5
                    for pole in pole_positions
                ),
                action.id,
            )
        action_by_id = {action.id: action for action in plan.actions}
        for route in plan.verification.contracts["fluid_routes"]:
            positions = [
                Position.from_dict(
                    action_by_id[action_id].payload["position"]
                )
                for action_id in route["action_ids"]
            ]
            for left, right in zip(positions, positions[1:]):
                self.assertEqual(
                    abs(left.x - right.x) + abs(left.y - right.y),
                    1,
                    route["id"],
                )
        self.assertEqual(
            [action.to_dict() for action in plan.actions],
            [
                action.to_dict()
                for action in planner.compile(sketch, capabilities).actions
            ],
        )

    def test_water_fed_assembly_compiles_concrete_from_live_contracts(self):
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            recipes=["concrete"],
            machines=["assembling-machine-2"],
            entities=[
                "assembling-machine-2",
                "offshore-pump",
                "pipe",
                "pipe-to-ground",
                "transport-belt",
                "fast-inserter",
                "long-handed-inserter",
                "steel-chest",
                "medium-electric-pole",
            ],
            surfaces=["nauvis"],
        )
        spec = MissionSpec(
            "mission-concrete",
            "Produce concrete.",
            "Concrete",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -160,
                    "left_top_y": -160,
                    "right_bottom_x": 256,
                    "right_bottom_y": 160,
                },
            ),
            material_budget={
                "assembling-machine-2": 20,
                "offshore-pump": 5,
                "pipe": 1000,
                "pipe-to-ground": 100,
                "transport-belt": 1000,
                "fast-inserter": 100,
                "long-handed-inserter": 100,
                "steel-chest": 40,
                "medium-electric-pole": 200,
            },
            power_budget_kw=10000,
            area_budget_tiles=100000,
        )
        stage = MissionStage(
            "concrete",
            spec.id,
            1,
            "construction",
            "Produce 60 concrete per minute.",
            verification={
                "domain": "water-fed-assembly",
                "output_rates": {"concrete": 60.0},
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        endpoints = [
            {
                "id": "iron-ore-input",
                "item": "iron-ore",
                "rate_per_minute": 120,
                "unit_number": 101,
                "position": {"x": -48.5, "y": 0.5},
                "direction": 4,
                "force": "player",
                "surface": "nauvis",
                "owner_player": 1,
            },
            {
                "id": "brick-input",
                "item": "stone-brick",
                "rate_per_minute": 120,
                "unit_number": 102,
                "position": {"x": -48.5, "y": 32.5},
                "direction": 4,
                "force": "player",
                "surface": "nauvis",
                "owner_player": 1,
            },
        ]
        concrete_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -72.5, "y": -48.5},
                    }
                ],
                "blockers": [
                    {
                        "name": "steel-chest",
                        "type": "container",
                        "position": endpoint["position"],
                    }
                    for endpoint in endpoints
                ],
                "water_samples": [
                    {"x": -112, "y": -96, "tile": "water"}
                ],
                "offshore_pump_placements": [
                    {
                        "name": "offshore-pump",
                        "position": {"x": -108.5, "y": -92.5},
                        "direction": Direction.SOUTH,
                    }
                ],
            },
        )
        machine_input = {
            "positions": [
                {"x": 0, "y": -1},
                {"x": 1, "y": 0},
                {"x": 0, "y": 1},
                {"x": -1, "y": 0},
            ],
            "direction": Direction.NORTH,
        }
        offshore_output = {
            "positions": [
                {"x": 0, "y": 0},
                {"x": 0, "y": 0},
                {"x": 0, "y": 0},
                {"x": 0, "y": 0},
            ],
            "direction": Direction.SOUTH,
        }
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "concrete",
                        "energy": 10,
                        "categories": ["crafting-with-fluid"],
                        "ingredients": [
                            {"name": "iron-ore", "amount": 1},
                            {"name": "stone-brick", "amount": 5},
                            {"name": "water", "amount": 100, "type": "fluid"},
                        ],
                        "products": [{"name": "concrete", "amount": 10}],
                    }
                ],
                "machines": [
                    {
                        "name": "assembling-machine-2",
                        "item": "assembling-machine-2",
                        "crafting_speed": 0.75,
                        "categories": ["crafting-with-fluid"],
                        "energy_usage_kw": 150,
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "input",
                                "pipe_connections": [machine_input],
                            }
                        ],
                    }
                ],
                "items": [
                    {"name": name, "stack_size": 50}
                    for name in capabilities.entities
                ],
                "entities": [
                    {
                        "name": "assembling-machine-2",
                        "item": "assembling-machine-2",
                        "type": "assembling-machine",
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "input",
                                "pipe_connections": [machine_input],
                            }
                        ],
                    },
                    {
                        "name": "offshore-pump",
                        "type": "offshore-pump",
                        "fluidboxes": [
                            {
                                "index": 1,
                                "production_type": "output",
                                "pipe_connections": [offshore_output],
                            }
                        ],
                    },
                    {"name": "pipe", "type": "pipe"},
                    {"name": "pipe-to-ground", "type": "pipe-to-ground"},
                    {"name": "transport-belt", "type": "transport-belt"},
                    {"name": "fast-inserter", "type": "inserter"},
                    {"name": "steel-chest", "type": "container"},
                    {
                        "name": "medium-electric-pole",
                        "type": "electric-pole",
                        "supply_area_distance": 3.5,
                        "max_wire_distance": 9,
                    },
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )
        planner = WaterFedAssemblyCapabilityPlanner(
            mission,
            stage,
            concrete_snapshot,
            catalog,
        )
        supported, reasons = planner.supports(sketch, capabilities)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(plan.verification.domain, "water-fed-assembly-outputs")
        self.assertEqual(
            {
                action.payload["item"]
                for action in plan.actions
                if action.type == "register_input"
            },
            {"concrete"},
        )
        self.assertEqual(
            {
                endpoint.item
                for endpoint in plan.input_endpoints
            },
            {"iron-ore", "stone-brick"},
        )
        self.assertEqual(
            {
                action.payload.get("fluid")
                for action in plan.actions
                if action.payload.get("entity") in {"pipe", "pipe-to-ground"}
            },
            {"water"},
        )
        self.assertEqual(len(plan.work_packages), 2)

    def test_science_lab_compiler_uses_current_poles_and_registered_outputs(self):
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            entities=[
                "lab",
                "transport-belt",
                "inserter",
                "small-electric-pole",
            ],
            surfaces=["nauvis"],
        )
        spec = MissionSpec("mission-5", "Run research.", "Labs", 1, "player")
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone",
                    "surface": "nauvis",
                    "left_top_x": -128,
                    "left_top_y": -128,
                    "right_bottom_x": 256,
                    "right_bottom_y": 128,
                },
            ),
            material_budget={
                "lab": 20,
                "transport-belt": 2000,
                "inserter": 200,
                "small-electric-pole": 200,
            },
            power_budget_kw=10000,
            area_budget_tiles=100000,
        )
        stage = MissionStage(
            "science-labs",
            spec.id,
            1,
            "construction",
            "Feed automation science to labs.",
            verification={
                "domain": "science-labs",
                "science_items": ("automation-science-pack",),
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        endpoint = {
            "id": "automation-output",
            "item": "automation-science-pack",
            "rate_per_minute": 60,
            "unit_number": 101,
            "position": {"x": -48.5, "y": 0.5},
            "direction": 4,
            "force": "player",
            "surface": "nauvis",
            "owner_player": 1,
        }
        lab_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=[endpoint],
            site_context={
                "power_poles": [
                    {
                        "name": "small-electric-pole",
                        "position": {"x": -64.5, "y": -32.5},
                    }
                ],
                "blockers": [
                    {
                        "name": "steel-chest",
                        "type": "container",
                        "position": endpoint["position"],
                    }
                ],
            },
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "items": [
                    {"name": name, "stack_size": 50}
                    for name in (
                        "lab",
                        "transport-belt",
                        "inserter",
                        "small-electric-pole",
                    )
                ],
                "entities": [
                    {"name": "lab", "type": "lab"},
                    {"name": "transport-belt", "type": "transport-belt"},
                    {"name": "inserter", "type": "inserter"},
                    {
                        "name": "small-electric-pole",
                        "type": "electric-pole",
                        "supply_area_distance": 2.5,
                        "max_wire_distance": 7.5,
                    },
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )
        planner = ScienceLabCapabilityPlanner(
            mission,
            stage,
            lab_snapshot,
            catalog,
        )
        supported, reasons = planner.supports(sketch, capabilities)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(
            len(
                [
                    action
                    for action in plan.actions
                    if action.payload.get("entity") == "lab"
                ]
            ),
            8,
        )
        self.assertEqual(len(plan.work_packages), 2)
        self.assertEqual(plan.verification.domain, "science-labs")
        self.assertEqual(
            {endpoint.item for endpoint in plan.input_endpoints},
            {"automation-science-pack"},
        )

    def test_rocket_launch_plan_binds_existing_silo_identity(self):
        spec = MissionSpec(
            "rocket-mission",
            "Launch one rocket.",
            "Rocket launch",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "launch-zone",
                    "surface": "nauvis",
                    "left_top_x": -64,
                    "left_top_y": -64,
                    "right_bottom_x": 128,
                    "right_bottom_y": 128,
                },
            ),
            material_budget={},
            power_budget_kw=1000,
            area_budget_tiles=10000,
        )
        stage = MissionStage(
            "rocket-launch",
            spec.id,
            1,
            "construction",
            "Launch one rocket.",
            verification={"domain": "rocket-launch"},
        )
        mission = MissionState(spec, envelope, (stage,))
        live_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            site_context={
                "blockers": [
                    {
                        "name": "rocket-silo",
                        "type": "rocket-silo",
                        "unit_number": 4242,
                        "force": "player",
                        "position": {"x": 24, "y": 0},
                    }
                ]
            },
        )
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            surfaces=["nauvis"],
            technologies=["rocket-silo"],
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )
        planner = RocketLaunchCapabilityPlanner(
            mission,
            stage,
            live_snapshot,
            PrototypeCatalog.from_dict({}),
        )
        supported, reasons = planner.supports(sketch, capabilities)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(len(plan.actions), 1)
        self.assertEqual(plan.actions[0].type, "launch_rocket")
        self.assertEqual(plan.actions[0].payload["unit_number"], 4242)
        self.assertEqual(plan.verification.domain, "rocket-launch")
        self.assertEqual(plan.verification.contracts["silo_unit_number"], 4242)
        self.assertEqual(plan.work_packages[0].action_ids, ("launch-rocket-0001",))
        self.assertEqual(plan.required_items, {})

    def test_rocket_construction_compiles_live_recipe_and_supply_handoff(self):
        spec = MissionSpec(
            "rocket-construction-mission",
            "Build and charge a rocket silo.",
            "Rocket construction",
            1,
            "player",
        )
        envelope = MissionEnvelope(
            spec.id,
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "rocket-zone",
                    "surface": "nauvis",
                    "left_top_x": -256,
                    "left_top_y": -192,
                    "right_bottom_x": 256,
                    "right_bottom_y": 192,
                },
            ),
            material_budget={
                "rocket-silo": 1,
                "transport-belt": 2000,
                "fast-inserter": 100,
                "medium-electric-pole": 300,
            },
            power_budget_kw=10000,
            area_budget_tiles=200000,
        )
        stage = MissionStage(
            "rocket-construction",
            spec.id,
            1,
            "construction",
            "Build and charge a rocket silo.",
            verification={
                "domain": "rocket-construction",
                "rocket_part_rate_per_minute": 10,
            },
        )
        mission = MissionState(spec, envelope, (stage,))
        endpoints = [
            {
                "id": f"{item}-output",
                "item": item,
                "rate_per_minute": rate,
                "unit_number": 200 + index,
                "position": {"x": -112.5, "y": -72.5 + index * 28},
                "direction": Direction.EAST,
                "force": "player",
                "surface": "nauvis",
                "owner_player": 1,
            }
            for index, (item, rate) in enumerate(
                (
                    ("processing-unit", 20),
                    ("low-density-structure", 15),
                    ("rocket-fuel", 10),
                    ("rocket-silo", 0.1),
                )
            )
        ]
        live_snapshot = WorldSnapshot(
            10,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
            input_endpoints=endpoints,
            site_context={
                "power_poles": [
                    {
                        "name": "medium-electric-pole",
                        "position": {"x": -96.5, "y": -112.5},
                    }
                ],
                "blockers": [
                    {
                        "name": "steel-chest",
                        "type": "container",
                        "position": endpoint["position"],
                    }
                    for endpoint in endpoints
                ],
            },
        )
        capabilities = CapabilitySnapshot.create(
            "player",
            10,
            recipes=["rocket-part"],
            machines=["rocket-silo"],
            entities=[
                "rocket-silo",
                "transport-belt",
                "fast-inserter",
                "medium-electric-pole",
            ],
            surfaces=["nauvis"],
            technologies=["rocket-silo"],
        )
        catalog = PrototypeCatalog.from_dict(
            {
                "recipes": [
                    {
                        "name": "rocket-part",
                        "energy": 3,
                        "categories": ["rocket-building"],
                        "ingredients": [
                            {"name": "processing-unit", "amount": 1},
                            {
                                "name": "low-density-structure",
                                "amount": 1,
                            },
                            {"name": "rocket-fuel", "amount": 1},
                        ],
                        "products": [
                            {"name": "rocket-part", "amount": 1}
                        ],
                    }
                ],
                "machines": [
                    {
                        "name": "rocket-silo",
                        "item": "rocket-silo",
                        "crafting_speed": 1,
                        "categories": ["rocket-building"],
                        "energy_usage_kw": 250,
                        "entity_type": "rocket-silo",
                        "collision_box": {
                            "left_top": {"x": -4.4, "y": -4.4},
                            "right_bottom": {"x": 4.4, "y": 4.4},
                        },
                        "rocket_parts_required": 100,
                    }
                ],
                "items": [
                    {"name": "rocket-silo", "stack_size": 1},
                    {"name": "transport-belt", "stack_size": 100},
                    {"name": "fast-inserter", "stack_size": 50},
                    {
                        "name": "medium-electric-pole",
                        "stack_size": 50,
                    },
                ],
                "entities": [
                    {
                        "name": "rocket-silo",
                        "item": "rocket-silo",
                        "type": "rocket-silo",
                    },
                    {
                        "name": "transport-belt",
                        "item": "transport-belt",
                        "type": "transport-belt",
                    },
                    {
                        "name": "fast-inserter",
                        "item": "fast-inserter",
                        "type": "inserter",
                    },
                    {
                        "name": "medium-electric-pole",
                        "item": "medium-electric-pole",
                        "type": "electric-pole",
                        "supply_area_distance": 3.5,
                        "max_wire_distance": 9,
                    },
                ],
            }
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            stage,
            capabilities,
            (),
        )
        planner = RocketConstructionCapabilityPlanner(
            mission,
            stage,
            live_snapshot,
            catalog,
        )
        supported, reasons = planner.supports(sketch, capabilities)
        self.assertTrue(supported, reasons)
        plan = planner.compile(sketch, capabilities)
        self.assertEqual(plan.verification.domain, "rocket-construction")
        self.assertEqual(
            plan.verification.contracts["required_parts"],
            100,
        )
        self.assertEqual(
            {flow.item for flow in plan.material_flows},
            {
                "processing-unit",
                "low-density-structure",
                "rocket-fuel",
            },
        )
        self.assertEqual(len(plan.production_blocks), 1)
        self.assertEqual(
            plan.production_blocks[0].recipe,
            "rocket-part",
        )
        self.assertEqual(
            {endpoint.item for endpoint in plan.input_endpoints},
            {
                "processing-unit",
                "low-density-structure",
                "rocket-fuel",
                "rocket-silo",
            },
        )
        silo_action = next(
            action
            for action in plan.actions
            if action.payload.get("entity") == "rocket-silo"
        )
        self.assertEqual(silo_action.payload["recipe"], "rocket-part")
        self.assertEqual(plan.required_items["rocket-silo"], 1)
        self.assertEqual(len(plan.work_packages), 2)
        self.assertIn(
            (silo_action.id,),
            {
                batch
                for package in plan.work_packages
                for batch in package.supply_batches
            },
        )
        self.assertEqual(
            planner.compile(sketch, capabilities).revision_hash,
            plan.revision_hash,
        )


if __name__ == "__main__":
    unittest.main()
