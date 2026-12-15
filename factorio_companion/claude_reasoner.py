"""Claude reasoner: the same tools, prompt and tool loop as the OpenAI one.

The conversation loop (``ResponsesToolLoop``) and the decision parsing speak
the OpenAI Responses shape. ``ClaudeTransport`` translates one request into
the Claude Messages API and its answer back, so nothing else has to change.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from .foreman_tools import ForemanToolRegistry
from .persistence.store import CompanionStateStore
from .reasoners import OpenAIReasoner

DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
ASSISTANT_TURN = "claude_assistant_turn"
EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
DECISION_RULE = (
    " Finish every turn by calling exactly one decision tool. "
    "Do not answer in plain text."
)
DEFERRED_RESULT = (
    "Not acted on: other tool calls in the same turn were run first. "
    "Read their results, then call one decision tool."
)


class ClaudeTransport:
    """Post a Responses-shaped payload to the Claude Messages API."""

    def __init__(
        self,
        api_key: str = "",
        *,
        timeout: float = 120.0,
        max_tokens: int = 16000,
        client: Any | None = None,
    ) -> None:
        self.api_key = api_key
        self.timeout = timeout
        self.max_tokens = max_tokens
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise RuntimeError(
                    "FC_REASONER=claude needs the anthropic package: "
                    "pip install 'factorio-companion[claude]'"
                ) from exc
            # With no key the SDK resolves ANTHROPIC_API_KEY or an
            # `ant auth login` profile on its own.
            self._client = (
                anthropic.Anthropic(api_key=self.api_key, timeout=self.timeout)
                if self.api_key
                else anthropic.Anthropic(timeout=self.timeout)
            )
        return self._client

    def post(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = build_request(payload, max_tokens=self.max_tokens)
        client = self.client
        try:
            import anthropic
        except ImportError:  # an injected client, as in the unit tests
            message = client.beta.messages.create(**request)
            return self._parse(message, request)
        try:
            message = client.beta.messages.create(**request)
        except anthropic.AuthenticationError as exc:
            raise RuntimeError(
                "Claude Messages API rejected the credentials (401). "
                "Check ANTHROPIC_API_KEY."
            ) from exc
        except anthropic.RateLimitError as exc:
            raise RuntimeError(
                f"Claude Messages API rate limit after retries: {exc.message}"
            ) from exc
        except anthropic.APIStatusError as exc:
            raise RuntimeError(
                f"Claude Messages API error {exc.status_code}: {exc.message}"
            ) from exc
        except anthropic.APIConnectionError as exc:
            raise RuntimeError(f"Claude Messages API unreachable: {exc}") from exc
        return self._parse(message, request)

    @staticmethod
    def _parse(message: Any, request: dict[str, Any]) -> dict[str, Any]:
        data = message if isinstance(message, dict) else message.to_dict(mode="json")
        return parse_response(
            data, tool_names={str(tool["name"]) for tool in request["tools"]}
        )


def build_request(payload: dict[str, Any], *, max_tokens: int = 16000) -> dict[str, Any]:
    system, messages = _messages(list(payload.get("input") or []))
    request: dict[str, Any] = {
        "model": str(payload.get("model") or DEFAULT_CLAUDE_MODEL),
        "max_tokens": max_tokens,
        "system": system + DECISION_RULE,
        "messages": messages,
        "tools": [_tool(tool) for tool in payload.get("tools") or []],
        # Tools and the system prompt repeat on every round of the loop.
        "cache_control": {"type": "ephemeral"},
        # A safety decline is rerouted by the API instead of ending the turn.
        "betas": [FALLBACK_BETA],
        "fallbacks": "default",
    }
    effort = str((payload.get("reasoning") or {}).get("effort") or "").lower()
    if effort in EFFORTS:
        request["output_config"] = {"effort": effort}
    return request


def parse_response(message: dict[str, Any], *, tool_names: set[str]) -> dict[str, Any]:
    if message.get("stop_reason") == "refusal":
        details = message.get("stop_details") or {}
        raise RuntimeError(
            "Claude declined the request"
            + (f" ({details.get('category')})" if details.get("category") else "")
        )
    if message.get("stop_reason") == "max_tokens":
        raise RuntimeError("Claude ran out of output tokens before deciding")
    content = list(message.get("content") or [])
    # The whole turn rides along so thinking blocks are replayed unchanged.
    output: list[dict[str, Any]] = [{"type": ASSISTANT_TURN, "blocks": content}]
    for block in content:
        if block.get("type") == "tool_use":
            output.append(
                {
                    "type": "function_call",
                    "call_id": block.get("id"),
                    "name": block.get("name"),
                    "arguments": json.dumps(
                        block.get("input") or {}, separators=(",", ":")
                    ),
                }
            )
    if len(output) == 1:
        text = "".join(
            str(block.get("text", "")) for block in content if block.get("type") == "text"
        ).strip()
        if not text or "reply" not in tool_names:
            raise RuntimeError("Claude returned no decision tool call")
        output.append(
            {
                "type": "function_call",
                "call_id": "",
                "name": "reply",
                "arguments": json.dumps({"reply": text}),
            }
        )
    usage = message.get("usage") or {}
    return {
        "id": message.get("id"),
        "model": message.get("model"),
        "stop_reason": message.get("stop_reason"),
        "output": output,
        "usage": {
            "input_tokens": int(usage.get("input_tokens") or 0)
            + int(usage.get("cache_read_input_tokens") or 0)
            + int(usage.get("cache_creation_input_tokens") or 0),
            "cache_read_input_tokens": int(usage.get("cache_read_input_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or 0),
        },
    }


def _tool(tool: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": str(tool["name"]),
        "description": str(tool.get("description", "")),
        "input_schema": dict(tool.get("parameters") or {"type": "object"}),
    }


def _messages(items: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    system: list[str] = []
    messages: list[dict[str, Any]] = []
    pending: list[str] = []  # tool_use ids still owed a result
    results: list[dict[str, Any]] = []

    def flush() -> None:
        nonlocal pending, results
        if not pending and not results:
            return
        answered = {str(result["tool_use_id"]) for result in results}
        results.extend(
            {"type": "tool_result", "tool_use_id": call_id, "content": DEFERRED_RESULT}
            for call_id in pending
            if call_id not in answered
        )
        messages.append({"role": "user", "content": results})
        pending, results = [], []

    for item in items:
        kind = item.get("type")
        if kind == ASSISTANT_TURN:
            flush()
            blocks = list(item.get("blocks") or [])
            messages.append({"role": "assistant", "content": blocks})
            pending = [
                str(block.get("id"))
                for block in blocks
                if block.get("type") == "tool_use"
            ]
        elif kind == "function_call":
            continue  # already inside the assistant turn that precedes it
        elif kind == "function_call_output":
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": str(item.get("call_id")),
                    "content": str(item.get("output", "")),
                }
            )
        elif item.get("role") == "system":
            system.append(str(item.get("content", "")))
        elif item.get("role") in {"user", "assistant"}:
            flush()
            if not messages and item["role"] == "assistant":
                continue  # the Messages API must open on a user turn
            messages.append(
                {"role": item["role"], "content": str(item.get("content", ""))}
            )
    flush()
    return "\n\n".join(system), messages


class ClaudeReasoner(OpenAIReasoner):
    """``OpenAIReasoner`` with the model call swapped for Claude."""

    def __init__(
        self,
        api_key: str = "",
        model: str = DEFAULT_CLAUDE_MODEL,
        timeout: float = 120.0,
        reasoning_effort: str = "medium",
        tool_executor: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        tool_registry: ForemanToolRegistry | None = None,
        state_store: CompanionStateStore | None = None,
        max_tool_rounds: int = 6,
        transport: ClaudeTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model or DEFAULT_CLAUDE_MODEL
        self.timeout = timeout
        self.reasoning_effort = reasoning_effort
        self.store_responses = False
        self.tool_executor = tool_executor
        self.tool_registry = tool_registry
        self.state_store = state_store
        self.max_tool_rounds = max_tool_rounds
        self.transport = transport or ClaudeTransport(api_key, timeout=timeout)

    def _post_response(self, payload: dict) -> dict:
        return self.transport.post(payload)
