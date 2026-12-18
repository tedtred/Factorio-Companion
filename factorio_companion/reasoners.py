from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .claude_reasoner import DEFAULT_CLAUDE_MODEL, ClaudeTransport
from .domain.orders import choose_skill, parse_site_order
from .foreman_tools import (
    ForemanToolRegistry,
    ResponsesToolLoop,
    ToolContext,
    ToolPermission,
)
from .models import BridgeEvent, BuildIntent, WorldSnapshot
from .persistence.store import CompanionStateStore
from .toolbox.operations import (
    COMPOSE_OPERATIONS_TOOL,
    KEEP_STOCKED_TOOL,
    REFUSE_TOOL,
)

LOGGER = logging.getLogger("factorio_companion.reasoners")


OPENAI_DECISION_TOOLS = [
    {
        "type": "function",
        "name": "reply",
        "description": "Reply conversationally without creating a new task.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"reply": {"type": "string"}},
            "required": ["reply"],
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "ask_clarifying_question",
        "description": "Ask one short question when the factory goal is ambiguous.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"question": {"type": "string"}},
            "required": ["question"],
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "create_goal",
        "description": "Draft an approval-gated procedural factory goal after gathering enough evidence.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "reply": {"type": "string"},
                "title": {"type": "string"},
                "goal": {"type": "string"},
                "target_item": {"type": "string"},
                "target_rate": {"type": "number"},
                "constraints": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "preserve_existing": {"type": "boolean"},
                        "allow_deconstruction": {"type": "boolean"},
                        "cross_surface": {"type": "boolean"},
                        "preferred_direction": {"type": "string"},
                    },
                    "required": [
                        "preserve_existing",
                        "allow_deconstruction",
                        "cross_surface",
                        "preferred_direction",
                    ],
                },
                "confidence": {"type": "number"},
            },
            "required": [
                "reply",
                "title",
                "goal",
                "target_item",
                "target_rate",
                "constraints",
                "confidence",
            ],
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "create_mission",
        "description": (
            "Draft a long-lived mission when the player asks for a multi-stage outcome "
            "that requires technology progression, several factories, or ongoing replanning. "
            "Use fresh_start when nothing is built yet (no supply depot) and the "
            "player wants the game started for them: start a base, mine or smelt "
            "the first ore by hand, place the first burner drills and furnaces, "
            "or set up the first steam power. It surveys on foot, mines and "
            "crafts by hand, satisfies the plate-crafting research triggers, and "
            "builds steam power, a lab, a supply depot, electric mining and "
            "smelting; it works in the base game only and needs no depot. "
            "Only rocket_launch, rail_outpost, legacy_catalog_campaign and "
            "fresh_start expand into several stages. Every other kind builds exactly one production line for "
            "completion_target at completion_amount per minute, so never promise "
            "more than that in the reply."
        ),
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "reply": {"type": "string"},
                "title": {"type": "string"},
                "objective": {"type": "string"},
                "mission_kind": {
                    "type": "string",
                    "enum": [
                        "rocket_launch",
                        "technology_progression",
                        "factory_campaign",
                        "production_campaign",
                        "rail_outpost",
                        "legacy_catalog_campaign",
                        "fresh_start",
                    ],
                },
                "architecture": {
                    "type": "string",
                    "enum": [
                        "auto",
                        "hybrid-rail",
                        "rail-city-block",
                        "main-bus",
                    ],
                },
                "completion_target": {"type": "string"},
                "completion_amount": {"type": "number"},
                "surface": {"type": "string"},
                "allow_research": {"type": "boolean"},
                "confidence": {"type": "number"},
            },
            "required": [
                "reply",
                "title",
                "objective",
                "mission_kind",
                "architecture",
                "completion_target",
                "completion_amount",
                "surface",
                "allow_research",
                "confidence",
            ],
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "site_work",
        "description": (
            "Change entities that already exist near the player: remove them, "
            "upgrade them in place to a better tier, repair damage, load "
            "ammunition from the depot into turrets (load_ammo), or put fuel "
            "from the depot into vehicles such as cars, tanks, modded vehicles "
            "and locomotives (refuel). The "
            "deterministic planner picks the exact entities and the player "
            "approves the marked preview. Removal always needs its own approval."
        ),
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "reply": {"type": "string"},
                "operation": {
                    "type": "string",
                    "enum": ["remove", "upgrade", "repair", "load_ammo", "refuel"],
                },
                "target": {
                    "type": "string",
                    "description": (
                        "Entity name, prototype type, or plain word such as "
                        "belts or haulers; empty for everything in range."
                    ),
                },
                "radius": {
                    "type": "number",
                    "description": "Tiles around the player; 0 for the default.",
                },
                "upgrade_to": {
                    "type": "string",
                    "description": "Upgrade target name; empty for the next tier.",
                },
            },
            "required": ["reply", "operation", "target", "radius", "upgrade_to"],
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "update_task",
        "description": "Acknowledge a requested update to an existing task. Validation and plan revision happen separately.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"reply": {"type": "string"}, "task_id": {"type": "string"}},
            "required": ["reply", "task_id"],
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "revise_plan",
        "description": "Request a new immutable revision of an existing unexecuted plan.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "reply": {"type": "string"},
                "plan_id": {"type": "string"},
                "change_request": {"type": "string"},
            },
            "required": ["reply", "plan_id", "change_request"],
        },
        "strict": True,
    },
    COMPOSE_OPERATIONS_TOOL,
    KEEP_STOCKED_TOOL,
    REFUSE_TOOL,
    {
        "type": "function",
        "name": "several_requests",
        "description": (
            "Split one message that holds several separate jobs when no single "
            "decision tool call carries all of them: two site_work jobs, two "
            "production lines, or a site_work job next to a build. Each entry "
            "of requests is then handled in order exactly as if the player had "
            "sent it alone, so write each one as a complete stand-alone request "
            "in the player's words with every detail that job needs. Leave out "
            "the parts you settle yourself: answers to questions, and parts you "
            "refuse or need a clarifying question for, go in reply. Never use "
            "this for a single job, or for steps one compose_operations chain "
            "or one keep_stocked list covers. One job that names several "
            "materials is still one job: a rail outpost for iron and copper "
            "ore is a single rail_outpost mission, never one request per ore."
        ),
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "reply": {
                    "type": "string",
                    "description": (
                        "What you say about the parts that are not in "
                        "requests; empty when every part is a request."
                    ),
                },
                "requests": {
                    "type": "array",
                    "description": "Two to four stand-alone requests.",
                    "items": {"type": "string"},
                },
            },
            "required": ["reply", "requests"],
        },
        "strict": True,
    },
]

# Parts of one message handled as requests of their own.
MAX_REQUEST_PARTS = 4


def _observation_tool(name: str, description: str) -> dict[str, Any]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "player_index": {"type": "integer"},
                "force": {"type": "string"},
                "surface": {"type": "string"},
            },
            "required": ["player_index", "force", "surface"],
        },
        "strict": True,
    }


OPENAI_OBSERVATION_TOOLS = [
    _observation_tool(
        "inspect_factory", "Inspect a bounded overview of the player's current factory."
    ),
    _observation_tool(
        "inspect_production", "Inspect recent item and fluid production rates."
    ),
    _observation_tool(
        "inspect_power",
        "Inspect electric-network health, power sources and machine power status.",
    ),
    _observation_tool(
        "inspect_machines",
        "List the machines already built, grouped by recipe: how many, the "
        "status the player sees on them (working, no_power, no ingredients...), "
        "what one machine makes and needs per minute at full speed, and which "
        "power sources exist. Call this before answering or acting on any "
        "request about existing machines.",
    ),
    _observation_tool(
        "inspect_logistics",
        "Inspect companion supplies and logistic-network availability.",
    ),
    _observation_tool(
        "inspect_workers", "Inspect companion workers, assignments, and blockers."
    ),
    _observation_tool(
        "inspect_threats", "Inspect pollution and nearby enemy pressure."
    ),
]


@dataclass(frozen=True)
class ReasonerDecision:
    intent: str
    reply: str
    skill: str
    title: str
    confidence: float = 1.0
    goal: str = ""
    target_item: str = ""
    target_rate: float = 0.0
    constraints: dict[str, Any] | None = None
    plan_id: str = ""
    change_request: str = ""
    mission_kind: str = ""
    mission_objective: str = ""
    completion_target: str = ""
    completion_amount: float = 0.0
    mission_surface: str = ""
    allow_research: bool = True
    mission_architecture: str = "auto"
    site_operation: str = ""
    site_target: str = ""
    site_radius: float = 0.0
    site_upgrade_to: str = ""
    missing_capability: str = ""
    operations: tuple[dict[str, Any], ...] = ()
    stock_targets: tuple[dict[str, Any], ...] = ()
    stock_mall: bool = False
    stock_robots: bool = False
    # Stand-alone requests one message was split into (several_requests).
    parts: tuple[str, ...] = ()
    # More lines for one production mission, as (item, rate per minute),
    # built one after another behind completion_target.
    extra_targets: tuple[tuple[str, float], ...] = ()

    @classmethod
    def from_dict(cls, data: dict) -> ReasonerDecision:
        return cls(
            intent=str(data.get("intent", "create_task")),
            reply=str(data.get("reply", "")),
            skill=str(data.get("skill", "fix_power")),
            title=str(data.get("title", "")),
            confidence=float(data.get("confidence", 0.0)),
            goal=str(data.get("goal", "")),
            target_item=str(data.get("target_item", "")),
            target_rate=float(data.get("target_rate", 0.0)),
            constraints=dict(data.get("constraints") or {}),
            plan_id=str(data.get("plan_id", "")),
            change_request=str(data.get("change_request", "")),
            mission_kind=str(data.get("mission_kind", "")),
            mission_objective=str(data.get("mission_objective", "")),
            completion_target=str(data.get("completion_target", "")),
            completion_amount=float(data.get("completion_amount", 0.0)),
            mission_surface=str(data.get("mission_surface", "")),
            allow_research=bool(data.get("allow_research", True)),
            mission_architecture=str(
                data.get("mission_architecture") or data.get("architecture") or "auto"
            ),
            site_operation=str(data.get("site_operation", "")),
            site_target=str(data.get("site_target", "")),
            site_radius=float(data.get("site_radius", 0.0) or 0.0),
            site_upgrade_to=str(data.get("site_upgrade_to", "")),
            missing_capability=str(data.get("missing_capability", "")),
            operations=tuple(
                dict(value)
                for value in data.get("operations") or ()
                if isinstance(value, dict)
            ),
            stock_targets=tuple(
                dict(value)
                for value in data.get("stock_targets") or ()
                if isinstance(value, dict)
            ),
            stock_mall=bool(data.get("stock_mall", False)),
            stock_robots=bool(data.get("stock_robots", False)),
            parts=tuple(
                str(value).strip()
                for value in data.get("parts") or ()
                if str(value).strip()
            ),
        )


class Reasoner(Protocol):
    def decide(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        active_executions: list,
    ) -> ReasonerDecision: ...

    def interpret_order(
        self, event: BridgeEvent, snapshot: WorldSnapshot
    ) -> BuildIntent: ...


class RuleBasedReasoner:
    """Offline-safe reasoner used for development and tests."""

    def decide(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        active_executions: list | None = None,
    ) -> ReasonerDecision:
        text = str(event.payload.get("text", "")).strip()
        lowered = text.lower()
        if lowered in {"hello", "hi", "hey", "status"}:
            return ReasonerDecision(
                intent="reply",
                reply="I'm here. Give me a factory goal like 'fix power' or 'get green science running'.",
                skill="",
                title="",
            )
        site_order = parse_site_order(text)
        if site_order is not None:
            return ReasonerDecision(
                intent="site_work",
                reply=(
                    "I will look at what is built here and draft "
                    + (
                        "an ammunition plan."
                        if site_order.operation == "load_ammo"
                        else f"a {site_order.operation} plan."
                    )
                ),
                skill="",
                title=text[:64],
                confidence=0.8,
                site_operation=site_order.operation,
                site_target=site_order.target,
                site_radius=site_order.radius,
                site_upgrade_to=site_order.upgrade_to,
            )
        if is_mission_request(lowered):
            target = "rocket-launch" if _mentions_rocket_launch(lowered) else ""
            rail_outpost = _mentions_rail_outpost(lowered)
            legacy_campaign = _mentions_legacy_catalog_campaign(lowered)
            fresh_start = not legacy_campaign and mentions_fresh_start(lowered)
            if fresh_start:
                target = fresh_start_stop(lowered)
                rail_outpost = False
            kind = (
                "legacy_catalog_campaign"
                if legacy_campaign
                else MISSION_KIND_FRESH_START
                if fresh_start
                else "rocket_launch"
                if target
                else "rail_outpost"
                if rail_outpost
                else "technology_progression"
                if "research" in lowered or "unlock" in lowered
                else "factory_campaign"
            )
            return ReasonerDecision(
                intent="create_mission",
                reply=(
                    _FRESH_START_REPLIES[target.split(":")[0]]
                    if fresh_start
                    else "I can manage that as an approval-gated mission. I will plan each "
                    "stage from the force's live capabilities and pause if the strategy "
                    "needs to leave the approved envelope."
                ),
                skill="",
                title=(
                    "Base 1.0 autonomous factory campaign"
                    if legacy_campaign
                    else _FRESH_START_TITLES[target.split(":")[0]]
                    if fresh_start
                    else "Launch a rocket"
                    if target
                    else "North ore rail outpost"
                    if rail_outpost
                    else (text[:64] or "Factory mission")
                ),
                confidence=0.86,
                mission_kind=kind,
                mission_objective=text,
                completion_target=target,
                completion_amount=(
                    float((hand_gather_request(lowered) or ("", 0))[1])
                    if fresh_start
                    else 1.0
                    if target
                    else 0.0
                ),
                allow_research=True,
                mission_architecture=_architecture_from_text(lowered),
            )

        skill = choose_skill(text)
        title = _title_for_skill(skill, text)
        return ReasonerDecision(
            intent="create_task",
            reply=f"I can take that on as a goal-level task: {title}. I will use registered supply chests and normal materials.",
            skill=skill,
            title=title,
            confidence=0.82,
        )

    def interpret_order(
        self, event: BridgeEvent, snapshot: WorldSnapshot
    ) -> BuildIntent:
        decision = self.decide(event, snapshot, [])
        goal = (
            "blue_science"
            if decision.skill == "progress_to_blue_science"
            else decision.skill
        )
        return BuildIntent(
            goal=goal, title=decision.title or "Factory task", rationale=decision.reply
        )


class OpenAIReasoner:
    def __init__(
        self,
        api_key: str,
        model: str = "gpt-5.6-terra",
        timeout: float = 30.0,
        reasoning_effort: str = "medium",
        store_responses: bool = False,
        tool_executor: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        tool_registry: ForemanToolRegistry | None = None,
        state_store: CompanionStateStore | None = None,
        max_tool_rounds: int = 4,
    ):
        if not api_key:
            raise ValueError("OPENAI_API_KEY is required for FC_REASONER=openai")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.reasoning_effort = reasoning_effort
        self.store_responses = store_responses
        self.tool_executor = tool_executor
        self.tool_registry = tool_registry
        self.state_store = state_store
        self.max_tool_rounds = max_tool_rounds

    def decide(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        active_executions: list | None = None,
    ) -> ReasonerDecision:
        text = str(event.payload.get("text", ""))
        player_index = int(event.payload.get("player_index", 0))
        player = snapshot.player_for_event(event)
        force = player.force if player else str(event.payload.get("force", "player"))
        surface = (
            player.surface if player else str(event.payload.get("surface", "nauvis"))
        )
        conversation = (
            self.state_store.recent_conversation(player_index, 10)
            if self.state_store
            else []
        )
        if conversation and conversation[-1] == {"role": "user", "content": text}:
            conversation = conversation[:-1]
        memories = self.state_store.memories(player_index) if self.state_store else {}
        observations = (
            [
                item.to_dict()
                for item in self.state_store.latest_observations(player_index, 6)
            ]
            if self.state_store
            else []
        )
        input_items: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "You are Factorio Companion, a practical in-game teammate. "
                    "Use read-only inspection tools before making claims about live factory state. "
                    "Never answer recipe, ingredient, usage or technology questions from memory, "
                    "vanilla included: mods change them. Call search_catalog with the player's words, "
                    "then what_makes, what_uses, what_unlocks or describe_prototype, and name prototypes "
                    "exactly as those tools return them. "
                    "For build requests, gather enough evidence and call create_goal. "
                    "When no production planner fits, such as placing buildings, call compose_operations "
                    "with typed steps. "
                    "For any request about machines that already exist, call inspect_machines "
                    "first and work from what it lists; never ask the player for something an "
                    "inspection tool can tell you. "
                    "A question such as why a machine is idle is answered with reply: name the "
                    "cause you inspected and offer the fix, but start no work the player did not "
                    "ask for. "
                    "To raise the output of something already being made (double it, 50% more), "
                    "call create_goal for that item with only the extra rate, worked out from the "
                    "existing machines' full-speed output; existing machines stay as they are. "
                    "To add a stated number of machines beside existing ones, call "
                    "compose_operations with an add_machines step. "
                    "To give electricity to machines whose status is no_power, call "
                    "compose_operations with a connect_power step; it runs poles from the "
                    "nearest live power source, however far away, so refuse only when "
                    "inspect_machines shows no power source at all. "
                    "To belt an item from the chest the player registered as its input "
                    "into a new chest, call compose_operations with a transfer step; "
                    "it lays the belt, both inserters and their poles. "
                    "To keep a stock of an item ready in the depot, or to set up a mall, "
                    "call keep_stocked. It reads the depot stock itself, so do not refuse "
                    "or build a line by hand because of what the depot holds. "
                    "When one message asks for several separate jobs that no single "
                    "tool call covers, such as two site_work jobs, two production "
                    "lines, or site work next to a build, call several_requests "
                    "with each job as its own stand-alone request. Never do the "
                    "first job and drop the rest, and never claim in a reply a job "
                    "you passed to no tool. "
                    "You never fight: refuse any order to attack, hunt or clear "
                    "enemies, whether it is for you or for the player's vehicles "
                    "and units, and name autonomous combat as the missing ability. "
                    "If the request is ambiguous, call ask_clarifying_question. "
                    "If no tool can carry it out, call refuse and name the missing ability, research "
                    "or material. Never promise work you have no tool for. "
                    "For outcomes requiring multiple technology or construction stages, "
                    "call create_mission instead of create_goal. "
                    "To remove, upgrade, or repair things that are already built, "
                    "to put ammunition in turrets, or to refuel vehicles, call "
                    "site_work. It finds the entities and the depot stock itself. "
                    "The deterministic planner owns recipes, coordinates, routing, validation, risk, and mutations. "
                    "Never emit Lua, coordinates, console commands, or direct world mutations. "
                    "Plans require player approval and must preserve existing structures by default."
                ),
            },
        ]
        input_items.extend(conversation)
        input_items.append(
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "message": text,
                        "player": event.payload.get("player_name"),
                        "player_index": player_index,
                        "force": force,
                        "surface": surface,
                        "active_executions": [
                            _execution_summary(execution)
                            for execution in (active_executions or [])
                        ],
                        "memory": memories,
                        "recent_observations": observations,
                        "snapshot": _snapshot_summary(snapshot, player_index),
                    },
                    separators=(",", ":"),
                ),
            }
        )
        context = ToolContext(
            player_index=player_index,
            force=force,
            surface=surface,
            session_kind="conversation",
            allowed_permissions=frozenset({ToolPermission.READ}),
        )
        if self.tool_registry is not None:
            observation_names = self.tool_registry.names(
                permissions=(ToolPermission.READ,),
                groups=("conversation", "inspection", "shared"),
            )
            observation_tools = self.tool_registry.schemas(observation_names)
        else:
            observation_tools = list(OPENAI_OBSERVATION_TOOLS)
            observation_names = tuple(str(tool["name"]) for tool in observation_tools)

        payload = {
            "model": self.model,
            "input": input_items,
            "tools": observation_tools + OPENAI_DECISION_TOOLS,
            "tool_choice": "required",
            "store": self.store_responses,
            "reasoning": {"effort": self.reasoning_effort, "context": "current_turn"},
        }

        def execute_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            # One read tool that fails must not end the turn: the model would
            # be replaced by the offline fallback, which knows far less. It
            # gets the error and can use another tool or say what it lacks.
            try:
                return run_tool(name, arguments)
            except Exception as exc:
                LOGGER.warning("Tool %s failed: %s", name, exc)
                return {
                    "ok": False,
                    "error": f"{name} failed: {exc}"[:400],
                    "note": (
                        "This tool is unavailable for this request. Use the "
                        "other tools, and do not guess what it would have said."
                    ),
                }

        def run_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            normalized = dict(arguments)
            normalized.setdefault("player_index", player_index)
            normalized.setdefault("force", force)
            normalized.setdefault("surface", surface)
            if player is not None and name in {"inspect_machines", "inspect_power"}:
                # Where the player stood when they spoke. The mod prefers the
                # live player and falls back to this when none is connected.
                normalized.setdefault("center", player.position.to_dict())
            if self.tool_registry is not None:
                return self.tool_registry.execute(name, normalized, context)
            if self.tool_executor is None:
                return {
                    "ok": True,
                    "observation": _snapshot_summary(snapshot, player_index),
                }
            return self.tool_executor(name, normalized)

        raw = ResponsesToolLoop(
            post_response=self._post_response,
            tools=payload["tools"],
            executable_tool_names=observation_names,
            execute_tool=execute_tool,
            max_rounds=self.max_tool_rounds,
            state_store=self.state_store,
            player_index=player_index,
        ).run(payload)
        data = _extract_output_json(raw)
        decision = ReasonerDecision.from_dict(data)
        if decision.intent == "create_task" and not decision.skill:
            return ReasonerDecision(
                "ask_clarifying_question",
                "Which factory goal should I work on?",
                "",
                "",
                0.0,
            )
        return decision

    def interpret_order(
        self, event: BridgeEvent, snapshot: WorldSnapshot
    ) -> BuildIntent:
        decision = self.decide(event, snapshot, [])
        return BuildIntent(
            goal=decision.skill, title=decision.title, rationale=decision.reply
        )

    def _post_response(self, payload: dict) -> dict:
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
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"OpenAI Responses API error {exc.code}: {detail}"
            ) from exc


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
    ):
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


class UnconfiguredExternalReasoner:
    def __init__(self, provider_name: str):
        self.provider_name = provider_name

    def decide(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        active_executions: list | None = None,
    ) -> ReasonerDecision:
        raise RuntimeError(
            f"Reasoner provider '{self.provider_name}' is not configured. "
            "Use FC_REASONER=rule_based, FC_REASONER=openai with OPENAI_API_KEY, "
            "or FC_REASONER=claude with ANTHROPIC_API_KEY."
        )

    def interpret_order(
        self, event: BridgeEvent, snapshot: WorldSnapshot
    ) -> BuildIntent:
        raise RuntimeError(
            f"Reasoner provider '{self.provider_name}' is not configured."
        )


class ResilientReasoner:
    def __init__(self, primary: Reasoner, fallback: Reasoner | None = None):
        self.primary = primary
        self.fallback = fallback or RuleBasedReasoner()

    def decide(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        active_executions: list | None = None,
    ) -> ReasonerDecision:
        try:
            return self.primary.decide(event, snapshot, active_executions or [])
        except Exception as exc:
            LOGGER.warning(
                "Primary reasoner failed; using deterministic fallback: %s", exc
            )
            return self.fallback.decide(event, snapshot, active_executions or [])

    def interpret_order(
        self, event: BridgeEvent, snapshot: WorldSnapshot
    ) -> BuildIntent:
        try:
            return self.primary.interpret_order(event, snapshot)
        except Exception as exc:
            LOGGER.warning(
                "Primary reasoner failed; using deterministic fallback: %s", exc
            )
            return self.fallback.interpret_order(event, snapshot)


def create_reasoner(
    name: str,
    api_key: str = "",
    model: str = "gpt-5.6-terra",
    reasoning_effort: str = "medium",
    store_responses: bool = False,
    tool_executor: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    tool_registry: ForemanToolRegistry | None = None,
    state_store: CompanionStateStore | None = None,
    wrap_offline: Callable[[Reasoner], Reasoner] | None = None,
    anthropic_api_key: str = "",
    anthropic_model: str = "",
) -> Reasoner:
    """``wrap_offline`` lets the composition root put a catalog-aware
    interpreter in front of the rule-based reasoner."""

    normalized = name.strip().lower()
    offline: Reasoner = RuleBasedReasoner()
    if wrap_offline is not None:
        offline = wrap_offline(offline)
    if normalized in {"", "rule_based", "local", "mock"}:
        return offline
    if normalized in {"openai", "responses"}:
        return ResilientReasoner(
            OpenAIReasoner(
                api_key=api_key or os.getenv("OPENAI_API_KEY", ""),
                model=model,
                reasoning_effort=reasoning_effort,
                store_responses=store_responses,
                tool_executor=tool_executor,
                tool_registry=tool_registry,
                state_store=state_store,
            ),
            offline,
        )
    if normalized in {"claude", "anthropic"}:
        return ResilientReasoner(
            ClaudeReasoner(
                api_key=anthropic_api_key or os.getenv("ANTHROPIC_API_KEY", ""),
                model=anthropic_model or DEFAULT_CLAUDE_MODEL,
                reasoning_effort=reasoning_effort,
                tool_executor=tool_executor,
                tool_registry=tool_registry,
                state_store=state_store,
            ),
            offline,
        )
    return UnconfiguredExternalReasoner(normalized)


def _title_for_skill(skill: str, text: str) -> str:
    if skill == "fix_power":
        return "Fix power"
    if skill == "expand_smelting":
        return "Expand smelting"
    if skill == "start_red_science":
        return "Start red science"
    if skill == "start_green_science":
        return "Start green science"
    if skill == "defend_base":
        return "Defend base"
    if skill == "progress_to_blue_science":
        return "Progress to blue science"
    return text[:64] or "Factory task"


def _extract_output_json(response: dict) -> dict:
    for item in response.get("output", []):
        if item.get("type") == "function_call":
            return _decision_from_tool_call(
                item.get("name", ""), item.get("arguments", "{}")
            )
    if "output_text" in response:
        return json.loads(response["output_text"])
    for item in response.get("output", []):
        for content in item.get("content", []):
            if content.get("type") in {"output_text", "text"} and "text" in content:
                return json.loads(content["text"])
    raise RuntimeError("OpenAI response did not contain structured output text")


def _decision_from_tool_call(name: str, arguments: str) -> dict:
    args = json.loads(arguments or "{}")
    if name == "reply":
        return {
            "intent": "reply",
            "reply": args.get("reply", ""),
            "skill": "",
            "title": "",
            "confidence": 1,
        }
    if name == "site_work":
        return {
            "intent": "site_work",
            "reply": args.get("reply", ""),
            "skill": "",
            "title": "",
            "confidence": 1,
            "site_operation": args.get("operation", ""),
            "site_target": args.get("target", ""),
            "site_radius": args.get("radius", 0),
            "site_upgrade_to": args.get("upgrade_to", ""),
        }
    if name == "ask_clarifying_question":
        return {
            "intent": "ask_clarifying_question",
            "reply": args.get("question", ""),
            "skill": "",
            "title": "",
            "confidence": 1,
        }
    if name == "create_task":
        return {
            "intent": "create_task",
            "reply": args.get("reply", ""),
            "skill": args.get("skill", ""),
            "title": args.get("title", ""),
            "confidence": args.get("confidence", 0),
        }
    if name == "create_goal":
        return {
            "intent": "create_goal",
            "reply": args.get("reply", ""),
            "skill": "procedural",
            "title": args.get("title", ""),
            "goal": args.get("goal", ""),
            "target_item": args.get("target_item", ""),
            "target_rate": args.get("target_rate", 0),
            "constraints": args.get("constraints", {}),
            "confidence": args.get("confidence", 0),
        }
    if name == "create_mission":
        return {
            "intent": "create_mission",
            "reply": args.get("reply", ""),
            "skill": "",
            "title": args.get("title", ""),
            "mission_kind": args.get("mission_kind", ""),
            "mission_objective": args.get("objective", ""),
            "completion_target": args.get("completion_target", ""),
            "completion_amount": args.get("completion_amount", 0),
            "mission_surface": args.get("surface", ""),
            "allow_research": args.get("allow_research", True),
            "mission_architecture": args.get("architecture", "auto"),
            "confidence": args.get("confidence", 0),
        }
    if name == "choose_factory_skill":
        return {
            "intent": "create_task",
            "reply": args.get("reason", ""),
            "skill": args.get("skill", ""),
            "title": args.get("title", ""),
            "confidence": 0.75,
        }
    if name == "refuse":
        return {
            "intent": "refuse",
            "reply": args.get("reply", ""),
            "skill": "",
            "title": "",
            "missing_capability": args.get("missing_capability", ""),
            "confidence": 1,
        }
    if name == "several_requests":
        return {
            "intent": "several_requests",
            "reply": args.get("reply", ""),
            "skill": "",
            "title": "",
            "parts": args.get("requests", []),
            "confidence": 1,
        }
    if name == "keep_stocked":
        return {
            "intent": "keep_stocked",
            "reply": "",
            "skill": "",
            "title": args.get("title", ""),
            "stock_targets": args.get("items", []),
            "stock_mall": args.get("mall", False),
            "stock_robots": args.get("robots", False),
            "confidence": 1,
        }
    if name == "compose_operations":
        return {
            "intent": "create_mission",
            "reply": args.get("reply", ""),
            "skill": "",
            "title": args.get("title", ""),
            "mission_kind": "composed_operations",
            "mission_objective": args.get("title", ""),
            "operations": args.get("operations", []),
            "allow_research": False,
            "confidence": 1,
        }
    if name == "update_task":
        return {
            "intent": "reply",
            "reply": args.get("reply", ""),
            "skill": "",
            "title": "",
            "confidence": 0.5,
        }
    if name == "revise_plan":
        return {
            "intent": "revise_plan",
            "reply": args.get("reply", ""),
            "skill": "procedural",
            "title": "",
            "plan_id": args.get("plan_id", ""),
            "change_request": args.get("change_request", ""),
            "confidence": 1,
        }
    raise RuntimeError(f"Unsupported OpenAI tool call: {name}")


def _snapshot_summary(snapshot: WorldSnapshot, player_index: int) -> dict[str, Any]:
    player = next(
        (value for value in snapshot.players if value.index == player_index), None
    )
    return {
        "tick": snapshot.tick,
        "paused": snapshot.paused,
        "surface": player.surface if player else "",
        "pollution": player.pollution if player else 0,
        "nearby_entities": player.nearby_entities if player else {},
        "nearby_enemies": player.nearby_enemies if player else {},
        "production": snapshot.production,
        "power": snapshot.power,
        "machine_status": snapshot.machine_status,
        "workers": snapshot.workers,
        "execution_count": len(snapshot.executions),
    }


def _execution_summary(execution: Any) -> dict[str, Any]:
    if hasattr(execution, "to_dict"):
        data = execution.to_dict()
    elif isinstance(execution, dict):
        data = execution
    else:
        return {"value": str(execution)}
    return {
        "id": data.get("id"),
        "title": data.get("title"),
        "status": data.get("status"),
        "progress_note": data.get("progress_note"),
        "blocker": data.get("blocker"),
    }


def _mentions_rocket_launch(text: str) -> bool:
    return "rocket" in text and any(
        word in text for word in ("launch", "send", "space", "silo")
    )


def _mentions_rail_outpost(text: str) -> bool:
    rail_terms = ("rail", "railroad", "railway", "train")
    resource_terms = (
        "deposit",
        "mine",
        "mining",
        "ore",
        "copper",
        "iron",
        "outpost",
    )
    delivery_terms = ("collect", "depot", "deliver", "haul", "bring")
    return (
        any(term in text for term in rail_terms)
        and any(term in text for term in resource_terms)
        and any(term in text for term in delivery_terms)
    )


def _mentions_legacy_catalog_campaign(text: str) -> bool:
    catalog_terms = (
        "every craftable item",
        "all craftable items",
        "every item",
        "complete catalog",
        "legacy catalog",
        "factorio 1.0",
        "base 1.0",
    )
    campaign_terms = (
        "complete base",
        "autonomous factory",
        "factory campaign",
        "research every",
        "research all",
    )
    return any(term in text for term in catalog_terms) or (
        "factory" in text and any(term in text for term in campaign_terms)
    )


def _architecture_from_text(text: str) -> str:
    if "city block" in text or "city-block" in text:
        return "rail-city-block"
    if "main bus" in text:
        return "main-bus"
    if "hybrid rail" in text or "hybrid-rail" in text:
        return "hybrid-rail"
    return "auto"


MISSION_KIND_FRESH_START = "fresh_start"
_FRESH_START_TITLES = {
    "": "Start a base",
    "starter": "First plates by hand",
    "power": "Steam power from nothing",
    "gather": "Gather by hand",
}
_FRESH_START_REPLIES = {
    "": (
        "I can start the base from nothing. Approve the mission and I "
        "will survey on foot, mine and smelt the first plates by hand, "
        "then build steam power, a supply depot, electric mining and "
        "smelting."
    ),
    "starter": (
        "I can do that from nothing. Approve the mission and I will survey on "
        "foot, mine by hand, set a burner drill and stone furnaces on the ore "
        "and smelt the first plates, then stop there."
    ),
    "power": (
        "I can do that from nothing. Approve the mission and I will mine and "
        "smelt the first plates by hand, then build a boiler and steam "
        "engines by the water, and stop there."
    ),
    "gather": (
        "I can gather that by hand. Approve the mission and I will find the "
        "nearest patch on foot, mine it and hold what I mined."
    ),
}
_FRESH_START_TERMS = (
    "start a base",
    "start my base",
    "start the base",
    "start a new base",
    "start a factory",
    "start my factory",
    "start from scratch",
    "start from nothing",
    "get me started",
    "get the base started",
    "bootstrap",
    "starter base",
)


# One early job on an empty world is the opening run up to a phase and held
# there. The value is the phase the fresh start stops after.
_FRESH_START_STOPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "power",
        (
            "set up steam power",
            "build steam power",
            "get steam power",
            "steam power going",
            "steam power running",
        ),
    ),
    (
        "starter",
        (
            "set up burner mining drill",
            "place burner mining drill",
            "build burner mining drill",
            "set up a burner mining drill",
            "plates, i have nothing",
            "plates by hand",
            "first plates",
            "plates from scratch",
            "plates from nothing",
        ),
    ),
)


_GATHER_ITEMS = {
    "iron ore": "iron-ore",
    "copper ore": "copper-ore",
    "coal": "coal",
    "stone": "stone",
    "wood": "wood",
}
_GATHER_PATTERN = re.compile(
    r"\b(?:mine|gather|chop|collect)\s+(?:me\s+)?(\d{1,4})\s+"
    r"(?:pieces of\s+)?(iron ore|copper ore|coal|stone|wood)\b"
)


def hand_gather_request(text: str) -> tuple[str, int] | None:
    """A request to hand-gather a count of one raw material, if it is one."""

    match = _GATHER_PATTERN.search(text)
    if match is None:
        return None
    return _GATHER_ITEMS[match.group(2)], int(match.group(1))


def fresh_start_stop(text: str) -> str:
    """The opening phase an early job ends at, or "" for the whole start."""

    gather = hand_gather_request(text)
    if gather is not None:
        return f"gather:{gather[0]}"

    for phase, terms in _FRESH_START_STOPS:
        if any(term in text for term in terms):
            return phase
    return ""


def mentions_fresh_start(text: str) -> bool:
    return any(term in text for term in _FRESH_START_TERMS) or bool(
        fresh_start_stop(text)
    )


def is_mission_request(text: str) -> bool:
    if _mentions_legacy_catalog_campaign(text):
        return True
    if mentions_fresh_start(text):
        return True
    if _mentions_rocket_launch(text):
        return True
    if _mentions_rail_outpost(text):
        return True
    progression_terms = (
        "research all",
        "research to ",
        "unlock ",
        "get to blue science",
        "get to production science",
        "get to utility science",
        "build the whole",
        "build a complete base",
        "manage the factory",
        "take us to ",
    )
    return any(term in text for term in progression_terms)
