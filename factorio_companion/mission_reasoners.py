from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any, Callable

from .copilot_models import (
    CapabilitySnapshot,
    MissionState,
    MissionStage,
    PlanSketch,
    ResearchPlan,
    TechnologySpec,
)
from .mission_engine import (
    MissionStrategist,
    MissionStrategyRequired,
    RuleBasedMissionStrategist,
)
from .mission_planner import ResearchPlanError, TechnologyGraph
from .state_store import CompanionStateStore


LOGGER = logging.getLogger("factorio_companion.mission_reasoners")


def _read_tool(name: str, description: str) -> dict[str, Any]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "mission_id": {"type": "string"},
                "stage_id": {"type": "string"},
                "force": {"type": "string"},
                "surface": {"type": "string"},
            },
            "required": ["mission_id", "stage_id", "force", "surface"],
        },
        "strict": True,
    }


MISSION_READ_TOOLS = [
    _read_tool("inspect_mission", "Inspect authoritative mission stages, grant, budgets, and blockers."),
    _read_tool("inspect_technologies", "Inspect force technologies, prerequisites, unlocks, and science costs."),
    _read_tool("inspect_capabilities", "Inspect the force's current capability fingerprint and unlocked prototypes."),
    _read_tool("inspect_production", "Inspect measured production and science availability."),
    _read_tool("inspect_logistics", "Inspect supplies, depots, workers, and logistics."),
    _read_tool("inspect_resources", "Inspect bounded terrain, resources, water, and existing structures."),
    _read_tool("inspect_verification", "Inspect the latest structural or throughput verification failure."),
]


PLAN_SKETCH_TOOL = {
    "type": "function",
    "name": "propose_plan_sketch",
    "description": (
        "Propose only relative topology and acceptance metrics. Deterministic code "
        "will choose recipes, counts, routes, coordinates, and mutations."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "reply": {"type": "string"},
            "objective": {"type": "string"},
            "surfaces": {"type": "array", "items": {"type": "string"}},
            "zone_ids": {"type": "array", "items": {"type": "string"}},
            "blocks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "id": {"type": "string"},
                        "recipe": {"type": "string"},
                        "machine": {"type": "string"},
                        "purpose": {"type": "string"},
                    },
                    "required": ["id", "recipe", "machine", "purpose"],
                },
            },
            "flows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "id": {"type": "string"},
                        "item": {"type": "string"},
                        "source_block": {"type": "string"},
                        "target_block": {"type": "string"},
                        "target_port": {"type": "string"},
                    },
                    "required": [
                        "id",
                        "item",
                        "source_block",
                        "target_block",
                        "target_port",
                    ],
                },
            },
            "logistics_modes": {
                "type": "array",
                "items": {"type": "string"},
            },
            "domain": {"type": "string"},
            "target_item": {"type": "string"},
            "target_rate_per_minute": {"type": "number"},
            "prefer_compact": {"type": "boolean"},
            "dependencies": {
                "type": "array",
                "items": {"type": "string"},
            },
            "acceptance_metrics": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "item": {"type": "string"},
                        "minimum_rate_per_minute": {"type": "number"},
                    },
                    "required": ["item", "minimum_rate_per_minute"],
                },
            },
        },
        "required": [
            "reply",
            "objective",
            "surfaces",
            "zone_ids",
            "blocks",
            "flows",
            "logistics_modes",
            "domain",
            "target_item",
            "target_rate_per_minute",
            "prefer_compact",
            "dependencies",
            "acceptance_metrics",
        ],
    },
    "strict": True,
}


RESEARCH_OBJECTIVES_TOOL = {
    "type": "function",
    "name": "choose_research_objectives",
    "description": (
        "Choose mission-relevant strategic technology objectives. Deterministic "
        "code computes and validates their prerequisite closure."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "reply": {"type": "string"},
            "technologies": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
        "required": ["reply", "technologies"],
    },
    "strict": True,
}


class OpenAIMissionStrategist:
    def __init__(
        self,
        api_key: str,
        model: str = "gpt-5.6-terra",
        timeout: float = 45.0,
        reasoning_effort: str = "medium",
        store_responses: bool = False,
        tool_executor: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        state_store: CompanionStateStore | None = None,
        max_tool_rounds: int = 6,
    ):
        if not api_key:
            raise ValueError("OPENAI_API_KEY is required for the OpenAI mission strategist")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.reasoning_effort = reasoning_effort
        self.store_responses = store_responses
        self.tool_executor = tool_executor
        self.state_store = state_store
        self.max_tool_rounds = max_tool_rounds

    def plan_sketch(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> PlanSketch:
        arguments = self._run(
            mission,
            stage,
            capabilities,
            technologies,
            PLAN_SKETCH_TOOL,
            (
                "Choose a currently executable strategy for this construction stage. "
                "Use inspection tools as needed, then call propose_plan_sketch. Never "
                "provide coordinates, directions, Lua, RCON, commands, or mutations."
            ),
        )
        blocks = tuple(
            {
                key: value
                for key, value in block.items()
                if value not in {"", None}
            }
            for block in arguments.get("blocks", [])
        )
        flows = tuple(
            {
                key: value
                for key, value in flow.items()
                if value not in {"", None}
            }
            for flow in arguments.get("flows", [])
        )
        return PlanSketch(
            id=f"{mission.spec.id}-{stage.id}-sketch-{capabilities.fingerprint}",
            mission_id=mission.spec.id,
            stage_id=stage.id,
            objective=str(arguments.get("objective", stage.objective)),
            surfaces=tuple(str(value) for value in arguments.get("surfaces", [])),
            zones=tuple(
                {"id": str(value)}
                for value in arguments.get("zone_ids", [])
            ),
            blocks=blocks,
            flows=flows,
            logistics_modes=tuple(
                str(value) for value in arguments.get("logistics_modes", [])
            ),
            strategy_preferences={
                "domain": str(arguments.get("domain", "")),
                "target_item": str(arguments.get("target_item", "")),
                "target_rate_per_minute": float(
                    arguments.get("target_rate_per_minute", 0)
                ),
                "prefer_compact": bool(arguments.get("prefer_compact", False)),
                "preserve_existing": True,
            },
            dependencies=tuple(
                str(value) for value in arguments.get("dependencies", [])
            ),
            acceptance_metrics={
                str(metric.get("item", "")): float(
                    metric.get("minimum_rate_per_minute", 0)
                )
                for metric in arguments.get("acceptance_metrics", [])
                if metric.get("item")
            },
            capability_fingerprint=capabilities.fingerprint,
        )

    def research_plan(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> ResearchPlan:
        arguments = self._run(
            mission,
            stage,
            capabilities,
            technologies,
            RESEARCH_OBJECTIVES_TOOL,
            (
                "Choose only strategic research objectives that advance this exact "
                "mission stage. Deterministic code will compute prerequisites and "
                "reject military, trigger-only, unrelated, or unavailable research."
            ),
        )
        targets = tuple(
            str(value) for value in arguments.get("technologies", [])
        )
        if not targets:
            raise MissionStrategyRequired("the model selected no research objective")
        graph = TechnologyGraph(technologies)
        approved_closure = set(
            graph.prerequisite_closure(stage.required_capabilities)
        )
        if not set(stage.required_capabilities).issubset(set(targets)):
            raise ResearchPlanError(
                "the model omitted the approved stage technology objective"
            )
        unrelated = sorted(set(targets) - approved_closure)
        if unrelated:
            raise ResearchPlanError(
                "model selected research outside the stage closure: "
                + ", ".join(unrelated)
            )
        return graph.make_research_plan(
            mission.spec.id,
            targets,
            capabilities.fingerprint,
            allow_military=mission.envelope.allow_military,
        )

    def _run(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
        output_tool: dict[str, Any],
        instruction: str,
    ) -> dict[str, Any]:
        player_index = mission.spec.owner_player
        context = {
            "mission": mission.to_dict(),
            "stage": stage.to_dict(),
            "capabilities": capabilities.to_dict(),
            "technology_summary": [
                {
                    "name": technology.name,
                    "researched": technology.researched,
                    "enabled": technology.enabled,
                    "prerequisites": list(technology.prerequisites),
                    "science_ingredients": technology.science_ingredients,
                    "research_trigger": technology.research_trigger,
                    "military": technology.military,
                }
                for technology in technologies
            ],
        }
        input_items: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "You are the strategic supervisor for an approval-gated Factorio "
                    "foreman. You may inspect and propose typed strategy only. Factorio "
                    "and deterministic planners own legality, prototypes, quantities, "
                    "coordinates, collision checks, actions, execution, and verification. "
                    + instruction
                ),
            },
            {
                "role": "user",
                "content": json.dumps(context, separators=(",", ":")),
            },
        ]
        tools = [*MISSION_READ_TOOLS, output_tool]
        payload = {
            "model": self.model,
            "input": input_items,
            "tools": tools,
            "tool_choice": "required",
            "store": self.store_responses,
            "reasoning": {
                "effort": self.reasoning_effort,
                "context": "current_turn",
            },
        }
        transcript = list(input_items)
        read_names = {tool["name"] for tool in MISSION_READ_TOOLS}
        for _ in range(self.max_tool_rounds):
            try:
                response = self._post_response(payload)
                if self.state_store:
                    self.state_store.record_model_trace(
                        player_index,
                        payload,
                        response,
                    )
            except Exception as exc:
                if self.state_store:
                    self.state_store.record_model_trace(
                        player_index,
                        payload,
                        None,
                        str(exc),
                    )
                raise
            for item in response.get("output", []):
                if (
                    item.get("type") == "function_call"
                    and item.get("name") == output_tool["name"]
                ):
                    return json.loads(item.get("arguments") or "{}")
            read_calls = [
                item
                for item in response.get("output", [])
                if item.get("type") == "function_call"
                and item.get("name") in read_names
            ]
            if not read_calls:
                raise MissionStrategyRequired(
                    "model did not return a typed mission strategy"
                )
            outputs = []
            for call in read_calls:
                arguments = json.loads(call.get("arguments") or "{}")
                arguments.update(
                    {
                        "mission_id": mission.spec.id,
                        "stage_id": stage.id,
                        "force": mission.spec.force,
                        "surface": mission.envelope.approved_surfaces[0],
                    }
                )
                result = (
                    self.tool_executor(str(call.get("name", "")), arguments)
                    if self.tool_executor
                    else context
                )
                outputs.append(
                    {
                        "type": "function_call_output",
                        "call_id": call.get("call_id"),
                        "output": json.dumps(result, separators=(",", ":")),
                    }
                )
            transcript.extend(response.get("output", []))
            transcript.extend(outputs)
            payload = {**payload, "input": transcript}
        raise MissionStrategyRequired("mission strategy tool loop exceeded its round limit")

    def _post_response(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            "https://api.openai.com/v1/responses",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(
                request,
                timeout=self.timeout,
            ) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"OpenAI Responses API error {exc.code}: {detail}"
            ) from exc


class ResilientMissionStrategist:
    def __init__(
        self,
        primary: MissionStrategist,
        fallback: MissionStrategist | None = None,
    ):
        self.primary = primary
        self.fallback = fallback or RuleBasedMissionStrategist()

    def plan_sketch(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> PlanSketch:
        try:
            return self.primary.plan_sketch(
                mission,
                stage,
                capabilities,
                technologies,
            )
        except Exception as exc:
            LOGGER.warning(
                "Mission strategist failed; using deterministic fallback: %s",
                exc,
            )
            return self.fallback.plan_sketch(
                mission,
                stage,
                capabilities,
                technologies,
            )

    def research_plan(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> ResearchPlan:
        try:
            return self.primary.research_plan(
                mission,
                stage,
                capabilities,
                technologies,
            )
        except Exception as exc:
            LOGGER.warning(
                "Mission strategist failed; using deterministic fallback: %s",
                exc,
            )
            return self.fallback.research_plan(
                mission,
                stage,
                capabilities,
                technologies,
            )
