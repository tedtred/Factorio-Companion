import json
import unittest

from factorio_companion.models import (
    BridgeEvent,
    PlayerSnapshot,
    Position,
    WorldSnapshot,
)
from factorio_companion.reasoners import OpenAIReasoner


class StubOpenAIReasoner(OpenAIReasoner):
    def __init__(self, responses, executor):
        super().__init__("test-key", tool_executor=executor)
        self.responses = list(responses)
        self.requests = []

    def _post_response(self, payload):
        self.requests.append(payload)
        return self.responses.pop(0)


class ReasonerToolLoopTests(unittest.TestCase):
    def test_inspects_before_creating_procedural_goal(self):
        responses = [
            {
                "output": [
                    {
                        "type": "function_call",
                        "name": "inspect_power",
                        "call_id": "call-1",
                        "arguments": json.dumps(
                            {"player_index": 1, "force": "player", "surface": "nauvis"}
                        ),
                    }
                ]
            },
            {
                "output": [
                    {
                        "type": "function_call",
                        "name": "create_goal",
                        "call_id": "call-2",
                        "arguments": json.dumps(
                            {
                                "reply": "I found the deficit and drafted an expansion.",
                                "title": "Expand power",
                                "goal": "restore power satisfaction",
                                "target_item": "",
                                "target_rate": 0,
                                "constraints": {
                                    "preserve_existing": True,
                                    "allow_deconstruction": False,
                                    "cross_surface": False,
                                    "preferred_direction": "east",
                                },
                                "confidence": 0.91,
                            }
                        ),
                    }
                ]
            },
        ]
        calls = []
        reasoner = StubOpenAIReasoner(
            responses,
            lambda name, args: calls.append((name, args)) or {"satisfaction": 0.4},
        )
        event = BridgeEvent.from_dict(
            {"id": 1, "type": "user_order", "player_index": 1, "text": "fix power"}
        )
        snapshot = WorldSnapshot(
            1,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
        )
        decision = reasoner.decide(event, snapshot, [])
        self.assertEqual(calls[0][0], "inspect_power")
        self.assertEqual(decision.intent, "create_goal")
        self.assertEqual(decision.title, "Expand power")
        self.assertEqual(len(reasoner.requests), 2)
        self.assertEqual(reasoner.requests[0]["tool_choice"], "required")
        self.assertFalse(reasoner.requests[0]["store"])
        self.assertTrue(
            any(item.get("type") == "function_call_output" for item in reasoner.requests[1]["input"])
        )

    def test_multiple_inspection_rounds_keep_the_complete_tool_transcript(self):
        responses = [
            {
                "output": [
                    {
                        "type": "function_call",
                        "name": "inspect_power",
                        "call_id": "power-call",
                        "arguments": "{}",
                    }
                ]
            },
            {
                "output": [
                    {
                        "type": "function_call",
                        "name": "inspect_logistics",
                        "call_id": "logistics-call",
                        "arguments": "{}",
                    }
                ]
            },
            {
                "output": [
                    {
                        "type": "function_call",
                        "name": "reply",
                        "call_id": "reply-call",
                        "arguments": json.dumps({"reply": "Power is healthy, but supplies are short."}),
                    }
                ]
            },
        ]
        reasoner = StubOpenAIReasoner(responses, lambda name, args: {"tool": name})
        event = BridgeEvent.from_dict(
            {"id": 2, "type": "user_order", "player_index": 1, "text": "How are we doing?"}
        )
        snapshot = WorldSnapshot(
            1,
            [PlayerSnapshot(1, "ted", "player", "nauvis", Position(0, 0))],
        )

        reasoner.decide(event, snapshot, [])

        output_ids = {
            item.get("call_id")
            for item in reasoner.requests[2]["input"]
            if item.get("type") == "function_call_output"
        }
        self.assertEqual(output_ids, {"power-call", "logistics-call"})


if __name__ == "__main__":
    unittest.main()
