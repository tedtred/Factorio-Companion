from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from typing import Any

from factorio_companion.claude_reasoner import (
    ASSISTANT_TURN,
    ClaudeTransport,
    build_request,
    parse_response,
)
from factorio_companion.foreman_tools import ResponsesToolLoop
from factorio_companion.reasoners import (
    ClaudeReasoner,
    ResilientReasoner,
    create_reasoner,
)

TOOLS = [
    {
        "type": "function",
        "name": "search_catalog",
        "description": "Search prototypes.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
        "strict": True,
    },
    {
        "type": "function",
        "name": "reply",
        "description": "Reply.",
        "parameters": {"type": "object", "properties": {"reply": {"type": "string"}}},
        "strict": True,
    },
]


def message(*blocks: dict[str, Any], stop_reason: str = "tool_use") -> dict[str, Any]:
    return {
        "id": "msg_1",
        "model": "claude-opus-5-5",
        "stop_reason": stop_reason,
        "content": list(blocks),
        "usage": {
            "input_tokens": 10,
            "cache_read_input_tokens": 90,
            "output_tokens": 7,
        },
    }


def tool_use(call_id: str, name: str, **arguments: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}


class FakeClient:
    def __init__(self, *responses: dict[str, Any]) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **request: Any) -> dict[str, Any]:
        self.requests.append(json.loads(json.dumps(request)))
        return self.responses.pop(0)


class BuildRequestTests(unittest.TestCase):
    def test_translates_system_tools_and_effort(self) -> None:
        request = build_request(
            {
                "model": "claude-opus-5-5",
                "input": [
                    {"role": "system", "content": "Be a foreman."},
                    {"role": "assistant", "content": "dropped leading reply"},
                    {"role": "user", "content": "hello"},
                ],
                "tools": TOOLS,
                "tool_choice": "required",
                "store": False,
                "reasoning": {"effort": "medium", "context": "current_turn"},
            }
        )
        self.assertTrue(request["system"].startswith("Be a foreman."))
        self.assertEqual(request["messages"], [{"role": "user", "content": "hello"}])
        self.assertEqual(
            request["tools"][0],
            {
                "name": "search_catalog",
                "description": "Search prototypes.",
                "input_schema": TOOLS[0]["parameters"],
            },
        )
        self.assertEqual(request["output_config"], {"effort": "medium"})
        for absent in ("tool_choice", "store", "reasoning", "thinking"):
            self.assertNotIn(absent, request)

    def test_replays_the_assistant_turn_and_answers_every_tool_use(self) -> None:
        thinking = {"type": "thinking", "thinking": "", "signature": "sig"}
        blocks = [
            thinking,
            tool_use("a", "search_catalog", query="motor"),
            tool_use("b", "reply", reply="early"),
        ]
        request = build_request(
            {
                "input": [
                    {"role": "user", "content": "what makes a motor?"},
                    {"type": ASSISTANT_TURN, "blocks": blocks},
                    {"type": "function_call", "call_id": "a", "name": "search_catalog"},
                    {"type": "function_call", "call_id": "b", "name": "reply"},
                    {"type": "function_call_output", "call_id": "a", "output": "{}"},
                ],
                "tools": TOOLS,
            }
        )
        self.assertEqual(request["messages"][1], {"role": "assistant", "content": blocks})
        results = request["messages"][2]["content"]
        self.assertEqual([r["tool_use_id"] for r in results], ["a", "b"])
        self.assertEqual(results[0]["content"], "{}")
        self.assertEqual(len(request["messages"]), 3)


class ParseResponseTests(unittest.TestCase):
    def test_tool_use_becomes_a_function_call(self) -> None:
        parsed = parse_response(
            message(tool_use("a", "reply", reply="hi")), tool_names={"reply"}
        )
        self.assertEqual(parsed["output"][0]["type"], ASSISTANT_TURN)
        self.assertEqual(parsed["output"][1]["name"], "reply")
        self.assertEqual(json.loads(parsed["output"][1]["arguments"]), {"reply": "hi"})
        self.assertEqual(parsed["usage"]["input_tokens"], 100)
        self.assertEqual(parsed["usage"]["output_tokens"], 7)

    def test_plain_text_becomes_a_reply(self) -> None:
        parsed = parse_response(
            message({"type": "text", "text": "Hello."}, stop_reason="end_turn"),
            tool_names={"reply"},
        )
        self.assertEqual(
            json.loads(parsed["output"][1]["arguments"]), {"reply": "Hello."}
        )

    def test_refusal_and_truncation_raise(self) -> None:
        for stop_reason in ("refusal", "max_tokens"):
            with self.assertRaises(RuntimeError):
                parse_response(message(stop_reason=stop_reason), tool_names={"reply"})


class LoopTests(unittest.TestCase):
    def test_tool_loop_runs_an_inspection_then_decides(self) -> None:
        client = FakeClient(
            message(tool_use("a", "search_catalog", query="motor")),
            message(tool_use("b", "reply", reply="A motor needs iron.")),
        )
        transport = ClaudeTransport(client=client)
        executed: list[tuple[str, dict[str, Any]]] = []

        def execute(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            executed.append((name, arguments))
            return {"ok": True}

        raw = ResponsesToolLoop(
            post_response=transport.post,
            tools=TOOLS,
            executable_tool_names=("search_catalog",),
            execute_tool=execute,
            max_rounds=4,
        ).run({"input": [{"role": "user", "content": "motor?"}], "tools": TOOLS})

        self.assertEqual(executed, [("search_catalog", {"query": "motor"})])
        self.assertEqual(raw["output"][1]["name"], "reply")
        second = client.requests[1]["messages"]
        self.assertEqual([m["role"] for m in second], ["user", "assistant", "user"])
        self.assertEqual(second[2]["content"][0]["tool_use_id"], "a")

    def test_factory_builds_a_resilient_claude_reasoner(self) -> None:
        reasoner = create_reasoner("claude", anthropic_api_key="test-key")
        self.assertIsInstance(reasoner, ResilientReasoner)
        self.assertIsInstance(reasoner.primary, ClaudeReasoner)
        self.assertEqual(reasoner.primary.model, "claude-opus-5-5")


if __name__ == "__main__":
    unittest.main()
