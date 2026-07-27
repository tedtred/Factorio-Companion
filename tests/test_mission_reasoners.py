import json
import unittest

from factorio_companion.copilot_models import (
    CapabilitySnapshot,
    MissionEnvelope,
    MissionSpec,
    MissionStage,
    MissionState,
    TechnologySpec,
)
from factorio_companion.mission_planner import ResearchPlanError
from factorio_companion.mission_reasoners import OpenAIMissionStrategist


class StubMissionStrategist(OpenAIMissionStrategist):
    def __init__(self, responses, executor=None):
        super().__init__("test-key", tool_executor=executor)
        self.responses = list(responses)
        self.requests = []

    def _post_response(self, payload):
        self.requests.append(payload)
        return self.responses.pop(0)


def context():
    capabilities = CapabilitySnapshot.create(
        "player",
        20,
        recipes=["automation-science-pack"],
        machines=["assembling-machine-2"],
        entities=["transport-belt"],
        surfaces=["nauvis"],
        technologies=["automation"],
    )
    spec = MissionSpec("mission-1", "Build science.", "Science", 1, "player")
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
        material_budget={"transport-belt": 100},
        power_budget_kw=1000,
        area_budget_tiles=1000,
    )
    stage = MissionStage(
        "stage-1",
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
    return MissionState(spec, envelope, (stage,)), stage, capabilities


class MissionReasonerTests(unittest.TestCase):
    def test_plan_sketch_uses_inspection_then_typed_output(self):
        responses = [
            {
                "output": [
                    {
                        "type": "function_call",
                        "name": "inspect_capabilities",
                        "call_id": "read-1",
                        "arguments": "{}",
                    }
                ]
            },
            {
                "output": [
                    {
                        "type": "function_call",
                        "name": "propose_plan_sketch",
                        "call_id": "output-1",
                        "arguments": json.dumps(
                            {
                                "reply": "Use the current solid compiler.",
                                "objective": "Build automation science.",
                                "surfaces": ["nauvis"],
                                "zone_ids": ["zone"],
                                "blocks": [
                                    {
                                        "id": "science",
                                        "recipe": "automation-science-pack",
                                        "machine": "",
                                        "purpose": "final science",
                                    }
                                ],
                                "flows": [],
                                "logistics_modes": ["belt", "inserter"],
                                "domain": "solid-assembly",
                                "target_item": "automation-science-pack",
                                "target_rate_per_minute": 60,
                                "prefer_compact": True,
                                "dependencies": [],
                                "acceptance_metrics": [
                                    {
                                        "item": "automation-science-pack",
                                        "minimum_rate_per_minute": 54,
                                    }
                                ],
                            }
                        ),
                    }
                ]
            },
        ]
        calls = []
        strategist = StubMissionStrategist(
            responses,
            lambda name, args: calls.append((name, args))
            or {"capabilities": "current"},
        )
        mission, stage, capabilities = context()
        sketch = strategist.plan_sketch(mission, stage, capabilities, ())
        self.assertEqual(calls[0][0], "inspect_capabilities")
        self.assertEqual(sketch.strategy_preferences["domain"], "solid-assembly")
        self.assertEqual(sketch.blocks[0]["recipe"], "automation-science-pack")
        self.assertEqual(sketch.acceptance_metrics, {"automation-science-pack": 54})
        self.assertTrue(
            any(
                item.get("type") == "function_call_output"
                for item in strategist.requests[1]["input"]
            )
        )

    def test_research_objective_cannot_escape_stage_closure(self):
        response = {
            "output": [
                {
                    "type": "function_call",
                    "name": "choose_research_objectives",
                    "arguments": json.dumps(
                        {
                            "reply": "Add unrelated military research.",
                            "technologies": ["rocket-silo", "military"],
                        }
                    ),
                }
            ]
        }
        strategist = StubMissionStrategist([response])
        mission, _, capabilities = context()
        stage = MissionStage(
            "research",
            mission.spec.id,
            1,
            "research",
            "Research rocket silo.",
            required_capabilities=("rocket-silo",),
        )
        technologies = (
            TechnologySpec("automation", True, True),
            TechnologySpec(
                "rocket-silo",
                False,
                True,
                prerequisites=("automation",),
            ),
            TechnologySpec("military", False, True, military=True),
        )
        with self.assertRaises(ResearchPlanError):
            strategist.research_plan(
                mission,
                stage,
                capabilities,
                technologies,
            )


if __name__ == "__main__":
    unittest.main()
