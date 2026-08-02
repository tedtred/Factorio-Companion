import json
import unittest

from factorio_companion.models import BridgeEvent, WorldSnapshot
from factorio_companion.reasoners import (
    ResilientReasoner,
    RuleBasedReasoner,
    _extract_output_json,
)


class ReasonerTests(unittest.TestCase):
    def test_rule_based_reasoner_creates_task_decision(self):
        event = BridgeEvent.from_dict(
            {"id": 1, "type": "user_order", "tick": 1, "text": "defend the base", "player_index": 1}
        )
        decision = RuleBasedReasoner().decide(event, WorldSnapshot(tick=1, players=[]), [])
        self.assertEqual(decision.intent, "create_task")
        self.assertEqual(decision.skill, "defend_base")

    def test_extract_output_json_handles_responses_shape(self):
        payload = {"intent": "reply", "reply": "hi", "skill": "", "title": "", "confidence": 1}
        response = {"output": [{"content": [{"type": "output_text", "text": json.dumps(payload)}]}]}
        self.assertEqual(_extract_output_json(response), payload)

    def test_extract_output_json_handles_function_call_shape(self):
        response = {
            "output": [
                {
                    "type": "function_call",
                    "name": "create_task",
                    "arguments": json.dumps(
                        {
                            "reply": "I'll handle power.",
                            "skill": "fix_power",
                            "title": "Fix power",
                            "confidence": 0.9,
                        }
                    ),
                }
            ]
        }
        decision = _extract_output_json(response)
        self.assertEqual(decision["intent"], "create_task")
        self.assertEqual(decision["skill"], "fix_power")

    def test_resilient_reasoner_uses_offline_fallback(self):
        class BrokenReasoner:
            def decide(self, *_):
                raise RuntimeError("offline")

            def interpret_order(self, *_):
                raise RuntimeError("offline")

        event = BridgeEvent.from_dict(
            {"id": 2, "type": "user_order", "tick": 1, "text": "defend the base", "player_index": 1}
        )
        decision = ResilientReasoner(BrokenReasoner()).decide(
            event,
            WorldSnapshot(tick=1, players=[]),
            [],
        )
        self.assertEqual(decision.skill, "defend_base")


if __name__ == "__main__":
    unittest.main()
