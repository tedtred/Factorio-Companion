from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ToolPermission(StrEnum):
    READ = "read"
    ANALYZE = "analyze"
    PROPOSE = "propose"
    MISSION_CONTROL = "mission_control"


@dataclass(frozen=True)
class ToolContext:
    player_index: int = 0
    force: str = "player"
    surface: str = "nauvis"
    mission_id: str = ""
    stage_id: str = ""
    capability_fingerprint: str = ""
    session_kind: str = "conversation"
    allowed_permissions: frozenset[ToolPermission] = field(
        default_factory=lambda: frozenset(
            {
                ToolPermission.READ,
                ToolPermission.ANALYZE,
                ToolPermission.PROPOSE,
                ToolPermission.MISSION_CONTROL,
            }
        )
    )

    def defaults(self) -> dict[str, Any]:
        return {
            "player_index": self.player_index,
            "force": self.force,
            "surface": self.surface,
            "mission_id": self.mission_id,
            "stage_id": self.stage_id,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.defaults(),
            "capability_fingerprint": self.capability_fingerprint,
            "session_kind": self.session_kind,
            "allowed_permissions": sorted(
                permission.value for permission in self.allowed_permissions
            ),
        }


@dataclass(frozen=True)
class ForemanToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    permission: ToolPermission = ToolPermission.READ
    group: str = "inspection"
    max_result_bytes: int = 64 * 1024
    requires_capability_fingerprint: bool = False
    strict: bool = True

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "parameters": dict(self.parameters),
            "strict": self.strict,
        }

    @classmethod
    def from_openai_schema(
        cls,
        schema: dict[str, Any],
        *,
        permission: ToolPermission = ToolPermission.READ,
        group: str = "inspection",
        max_result_bytes: int = 64 * 1024,
        requires_capability_fingerprint: bool = False,
    ) -> ForemanToolSpec:
        return cls(
            name=str(schema["name"]),
            description=str(schema.get("description", "")),
            parameters=dict(schema.get("parameters") or {}),
            permission=permission,
            group=group,
            max_result_bytes=max_result_bytes,
            requires_capability_fingerprint=requires_capability_fingerprint,
            strict=bool(schema.get("strict", True)),
        )


ToolHandler = Callable[[dict[str, Any], ToolContext], dict[str, Any]]


class ForemanToolRegistry:
    """Protocol-neutral registry for model-visible, bounded foreman tools."""

    def __init__(self, state_store: Any | None = None):
        self.state_store = state_store
        self._specs: dict[str, ForemanToolSpec] = {}
        self._handlers: dict[str, ToolHandler] = {}

    def register(self, spec: ForemanToolSpec, handler: ToolHandler) -> None:
        if not spec.name:
            raise ValueError("tool name is required")
        if spec.name in self._specs:
            raise ValueError(f"duplicate foreman tool: {spec.name}")
        self._specs[spec.name] = spec
        self._handlers[spec.name] = handler

    def register_legacy(
        self,
        schemas: Iterable[dict[str, Any]],
        executor: Callable[[str, dict[str, Any]], dict[str, Any]],
        *,
        permission: ToolPermission = ToolPermission.READ,
        group: str = "inspection",
    ) -> None:
        for schema in schemas:
            spec = ForemanToolSpec.from_openai_schema(
                schema,
                permission=permission,
                group=group,
            )
            self.register(
                spec,
                lambda arguments, _context, name=spec.name: executor(name, arguments),
            )

    def spec(self, name: str) -> ForemanToolSpec:
        try:
            return self._specs[name]
        except KeyError as exc:
            raise KeyError(f"unknown foreman tool: {name}") from exc

    def names(
        self,
        *,
        permissions: Iterable[ToolPermission] | None = None,
        groups: Iterable[str] | None = None,
    ) -> tuple[str, ...]:
        allowed_permissions = set(permissions) if permissions is not None else None
        allowed_groups = set(groups) if groups is not None else None
        return tuple(
            name
            for name, spec in sorted(self._specs.items())
            if (
                allowed_permissions is None
                or spec.permission in allowed_permissions
            )
            and (allowed_groups is None or spec.group in allowed_groups)
        )

    def schemas(
        self,
        names: Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        selected = tuple(names) if names is not None else self.names()
        return [self.spec(name).openai_schema() for name in selected]

    def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        context: ToolContext,
    ) -> dict[str, Any]:
        spec = self.spec(name)
        if spec.permission not in context.allowed_permissions:
            raise PermissionError(
                f"tool {name} requires {spec.permission.value} permission"
            )
        if (
            spec.requires_capability_fingerprint
            and not context.capability_fingerprint
        ):
            raise ValueError(f"tool {name} requires a capability fingerprint")

        normalized = dict(arguments)
        for key, value in context.defaults().items():
            if value not in {"", 0, None}:
                normalized.setdefault(key, value)

        result: dict[str, Any] | None = None
        error = ""
        try:
            result = dict(self._handlers[name](normalized, context))
            if context.capability_fingerprint:
                result.setdefault(
                    "capability_fingerprint",
                    context.capability_fingerprint,
                )
            result = _bounded_result(result, spec.max_result_bytes)
            return result
        except Exception as exc:
            error = str(exc)
            raise
        finally:
            if self.state_store is not None:
                record = getattr(self.state_store, "record_tool_trace", None)
                if callable(record):
                    record(
                        name,
                        spec.permission.value,
                        context.to_dict(),
                        normalized,
                        result,
                        error,
                    )


class ResponsesToolLoop:
    """Shared bounded inspection loop used by chat and mission supervision."""

    def __init__(
        self,
        *,
        post_response: Callable[[dict[str, Any]], dict[str, Any]],
        tools: Iterable[dict[str, Any]],
        executable_tool_names: Iterable[str],
        execute_tool: Callable[[str, dict[str, Any]], dict[str, Any]],
        max_rounds: int,
        state_store: Any | None = None,
        player_index: int = 0,
    ):
        self.post_response = post_response
        self.tools = list(tools)
        self.executable_tool_names = frozenset(executable_tool_names)
        self.execute_tool = execute_tool
        self.max_rounds = max(1, int(max_rounds))
        self.state_store = state_store
        self.player_index = player_index

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        transcript = list(payload.get("input") or [])
        current_payload = {**payload, "tools": list(self.tools)}
        raw: dict[str, Any] = {}
        for _ in range(self.max_rounds):
            try:
                raw = self.post_response(current_payload)
                if self.state_store is not None:
                    self.state_store.record_model_trace(
                        self.player_index,
                        current_payload,
                        raw,
                    )
            except Exception as exc:
                if self.state_store is not None:
                    self.state_store.record_model_trace(
                        self.player_index,
                        current_payload,
                        None,
                        str(exc),
                    )
                raise

            calls = [
                item
                for item in raw.get("output", [])
                if item.get("type") == "function_call"
                and str(item.get("name", "")) in self.executable_tool_names
            ]
            if not calls:
                return raw

            outputs: list[dict[str, Any]] = []
            for call in calls:
                arguments = json.loads(call.get("arguments") or "{}")
                result = self.execute_tool(
                    str(call.get("name", "")),
                    arguments,
                )
                outputs.append(
                    {
                        "type": "function_call_output",
                        "call_id": call.get("call_id"),
                        "output": json.dumps(
                            result,
                            separators=(",", ":"),
                            sort_keys=True,
                        ),
                    }
                )
            transcript.extend(raw.get("output", []))
            transcript.extend(outputs)
            current_payload = {**current_payload, "input": list(transcript)}
        return raw


def reject_geometry_payload(value: Any, path: str = "") -> None:
    forbidden = {
        "coordinate",
        "coordinates",
        "direction",
        "lua",
        "position",
        "rcon",
        "script",
        "x",
        "y",
    }
    if isinstance(value, dict):
        for key, nested in value.items():
            normalized = str(key).strip().lower().replace("-", "_")
            if normalized in forbidden:
                location = f"{path}.{key}" if path else str(key)
                raise ValueError(
                    f"AI topology cannot contain geometry or commands: {location}"
                )
            reject_geometry_payload(
                nested,
                f"{path}.{key}" if path else str(key),
            )
    elif isinstance(value, (list, tuple)):
        for index, nested in enumerate(value):
            reject_geometry_payload(nested, f"{path}[{index}]")


def _bounded_result(result: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    encoded = json.dumps(
        result,
        separators=(",", ":"),
        sort_keys=True,
        default=str,
    ).encode("utf-8")
    if len(encoded) <= max(1024, int(max_bytes)):
        return result
    return {
        "ok": bool(result.get("ok", True)),
        "truncated": True,
        "error": "tool result exceeded its bounded response size",
        "original_bytes": len(encoded),
        "result_sha256": hashlib.sha256(encoded).hexdigest(),
        "available_keys": sorted(str(key) for key in result),
    }
