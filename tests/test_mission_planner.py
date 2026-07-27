import unittest

from factorio_companion.copilot_models import (
    CapabilitySnapshot,
    MissionEnvelope,
    MissionSpec,
    MissionState,
    PlanSketch,
    RiskAssessment,
    RiskLevel,
    StrategyCandidate,
    TechnologySpec,
)
from factorio_companion.mission_planner import (
    ResearchPlanError,
    SketchValidationError,
    TechnologyGraph,
    check_envelope,
    derive_capability_snapshot,
    should_replan,
    validate_plan_sketch,
)


class MissionPlannerTests(unittest.TestCase):
    def test_researched_target_is_a_satisfied_boundary(self):
        graph = TechnologyGraph(
            (
                TechnologySpec(
                    "trigger-prerequisite",
                    False,
                    True,
                    research_trigger={"type": "craft-item"},
                ),
                TechnologySpec(
                    "already-researched",
                    True,
                    True,
                    prerequisites=("trigger-prerequisite",),
                ),
            )
        )
        plan = graph.make_research_plan(
            "mission",
            ("already-researched",),
            "fingerprint",
        )
        self.assertEqual(plan.technologies, ())
        self.assertEqual(plan.science_requirements, {})

    def capabilities(self) -> CapabilitySnapshot:
        return CapabilitySnapshot.create(
            "player",
            100,
            recipes=["iron-gear-wheel", "automation-science-pack"],
            machines=["assembling-machine-2"],
            entities=["transport-belt", "inserter"],
            surfaces=["nauvis"],
            technologies=["automation"],
        )

    def envelope(self) -> MissionEnvelope:
        return MissionEnvelope(
            "mission-1",
            1,
            "player",
            ("nauvis",),
            (
                {
                    "id": "zone-1",
                    "surface": "nauvis",
                    "left_top_x": -32,
                    "left_top_y": -32,
                    "right_bottom_x": 64,
                    "right_bottom_y": 64,
                },
            ),
            material_budget={"transport-belt": 100},
            power_budget_kw=1000,
            area_budget_tiles=1000,
        )

    def sketch(self) -> PlanSketch:
        return PlanSketch(
            "sketch-1",
            "mission-1",
            "stage-1",
            "Build red science.",
            ("nauvis",),
            zones=({"id": "zone-1"},),
            blocks=(
                {
                    "id": "gears",
                    "recipe": "iron-gear-wheel",
                    "machine": "assembling-machine-2",
                },
                {
                    "id": "science",
                    "recipe": "automation-science-pack",
                    "machine": "assembling-machine-2",
                },
            ),
            flows=(
                {
                    "id": "gear-flow",
                    "item": "iron-gear-wheel",
                    "source_block": "gears",
                    "target_block": "science",
                },
            ),
            dependencies=("gear-flow",),
            capability_fingerprint=self.capabilities().fingerprint,
        )

    def test_envelope_hash_is_stable_and_binds_budget(self):
        envelope = self.envelope()
        self.assertEqual(
            envelope.envelope_hash,
            MissionEnvelope.from_dict(envelope.to_dict()).envelope_hash,
        )
        changed = MissionEnvelope(
            **{
                **envelope.__dict__,
                "material_budget": {"transport-belt": 101},
            }
        )
        self.assertNotEqual(envelope.envelope_hash, changed.envelope_hash)

    def test_capability_fingerprint_is_order_independent(self):
        left = self.capabilities()
        right = CapabilitySnapshot.create(
            "player",
            200,
            recipes=list(reversed(left.recipes)),
            machines=left.machines,
            entities=list(reversed(left.entities)),
            surfaces=left.surfaces,
            technologies=left.technologies,
        )
        self.assertEqual(left.fingerprint, right.fingerprint)

    def test_research_closure_is_legal_topological_order(self):
        graph = TechnologyGraph(
            (
                TechnologySpec("automation", True, True),
                TechnologySpec(
                    "logistics",
                    False,
                    True,
                    prerequisites=("automation",),
                    science_ingredients={"automation-science-pack": 1},
                    unit_count=20,
                ),
                TechnologySpec(
                    "logistic-science-pack",
                    False,
                    True,
                    prerequisites=("logistics",),
                    science_ingredients={"automation-science-pack": 1},
                    unit_count=75,
                ),
            )
        )
        plan = graph.make_research_plan(
            "mission-1",
            ("logistic-science-pack",),
            self.capabilities().fingerprint,
        )
        self.assertEqual(
            plan.technologies,
            ("logistics", "logistic-science-pack"),
        )
        self.assertEqual(plan.science_requirements, {"automation-science-pack": 95})
        graph.validate_append(plan, ())

    def test_military_research_requires_explicit_envelope_permission(self):
        graph = TechnologyGraph(
            (
                TechnologySpec(
                    "military",
                    False,
                    True,
                    military=True,
                    science_ingredients={"automation-science-pack": 1},
                    unit_count=10,
                ),
            )
        )
        with self.assertRaises(ResearchPlanError):
            graph.make_research_plan(
                "mission-1",
                ("military",),
                self.capabilities().fingerprint,
            )

    def test_world_trigger_technology_is_never_queued(self):
        graph = TechnologyGraph(
            (
                TechnologySpec(
                    "steam-power",
                    False,
                    True,
                    research_trigger={"type": "craft-item", "item": "steam-engine"},
                ),
            )
        )
        with self.assertRaisesRegex(ResearchPlanError, "world research trigger"):
            graph.make_research_plan(
                "mission-1",
                ("steam-power",),
                self.capabilities().fingerprint,
            )

    def test_sketch_rejects_coordinates_and_unavailable_prototypes(self):
        validate_plan_sketch(self.sketch(), self.capabilities(), self.envelope())
        positioned = PlanSketch.from_dict(
            {
                **self.sketch().to_dict(),
                "blocks": [
                    {
                        "id": "gears",
                        "recipe": "iron-gear-wheel",
                        "position": {"x": 1, "y": 2},
                    }
                ],
                "flows": [],
                "dependencies": [],
            }
        )
        with self.assertRaises(SketchValidationError):
            validate_plan_sketch(positioned, self.capabilities(), self.envelope())

    def test_envelope_tolerance_and_unlock_replanning_thresholds(self):
        current = StrategyCandidate(
            "current",
            "solid",
            "sketch-1",
            True,
            {"transport-belt": 100},
            power_kw=500,
            area_tiles=500,
            throughput_headroom=1,
        )
        quote = StrategyCandidate(
            "quote",
            "solid",
            "sketch-1",
            True,
            {"transport-belt": 110},
            power_kw=1100,
            area_tiles=1100,
        )
        mission = MissionState(
            MissionSpec("mission-1", "Launch a rocket.", "Rocket", 1, "player"),
            self.envelope(),
        )
        self.assertTrue(
            check_envelope(quote, self.sketch(), self.envelope(), mission).allowed
        )
        improved = StrategyCandidate(
            "improved",
            "solid",
            "sketch-1",
            True,
            {"transport-belt": 79},
            power_kw=500,
            area_tiles=500,
            throughput_headroom=1,
            risk=RiskAssessment(RiskLevel.LOW),
        )
        self.assertTrue(should_replan(current, improved))
        riskier = StrategyCandidate(
            **{
                **improved.__dict__,
                "risk": RiskAssessment(RiskLevel.HIGH),
            }
        )
        self.assertFalse(should_replan(current, riskier))


if __name__ == "__main__":
    unittest.main()
