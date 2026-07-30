from __future__ import annotations

import argparse
import logging
import time
from dataclasses import replace

from .alerts import AlertEngine
from .blueprint_ir import (
    DraftsmanBlueprintAdapter,
    PlanBlueprintCompiler,
)
from .bridge import BridgeError, FactorioBridge
from .capability_coverage import classify_capability_coverage
from .config import Settings
from .copilot_models import Observation, PlanRevision, PlanSketch
from .foreman_tools import (
    ForemanToolRegistry,
    ForemanToolSpec,
    ToolPermission,
)
from .generic_production import (
    GenericProductionCompiler,
    validate_generic_topology,
)
from .mission_engine import MissionEngine, RuleBasedMissionStrategist
from .mission_reasoners import (
    MISSION_READ_TOOLS,
    OpenAIMissionStrategist,
    ResilientMissionStrategist,
)
from .planner import BlueSciencePlanner
from .procedural_planner import ProceduralPlanner, PrototypeCatalog
from .rail_planner import RailOutpostCapabilityPlanner
from .rail_network import RailNetworkPlanner, RailServiceRequest
from .reasoners import OPENAI_OBSERVATION_TOOLS, Reasoner, create_reasoner
from .state_store import CompanionStateStore
from .task_engine import TaskEngine

LOGGER = logging.getLogger("factorio_companion")


class CompanionService:
    def __init__(
        self,
        bridge: FactorioBridge,
        reasoner: Reasoner,
        planner: BlueSciencePlanner | None = None,
        procedural_planner: ProceduralPlanner | None = None,
        state_store: CompanionStateStore | None = None,
        alert_engine: AlertEngine | None = None,
        observation_seconds: float = 30.0,
        mission_engine: MissionEngine | None = None,
    ):
        self.bridge = bridge
        self.reasoner = reasoner
        self.planner = planner or BlueSciencePlanner()
        self.procedural_planner = procedural_planner or ProceduralPlanner()
        self.state_store = state_store
        self.alert_engine = alert_engine
        self.observation_seconds = observation_seconds
        self._last_observation_at = 0.0
        mission_capable = all(
            callable(getattr(bridge, name, None))
            for name in (
                "capabilities",
                "technologies",
                "missions",
                "stage_mission",
                "mission_step",
                "queue_research",
            )
        )
        self.mission_engine = mission_engine or (
            MissionEngine(
                bridge=bridge,
                planner=self.procedural_planner,
                state_store=state_store,
            )
            if mission_capable
            else None
        )
        catalog_provider = getattr(bridge, "prototype_catalog", None)
        self.task_engine = TaskEngine(
            bridge=bridge,
            reasoner=reasoner,
            planner=self.procedural_planner,
            state_store=state_store,
            catalog_provider=catalog_provider if callable(catalog_provider) else None,
            mission_engine=self.mission_engine,
        )

    def run_forever(self, poll_seconds: float) -> None:
        LOGGER.info("Factorio Companion service started")
        while True:
            self.run_once()
            time.sleep(poll_seconds)

    def run_once(self) -> None:
        events = self.bridge.poll()
        if not events:
            LOGGER.debug("No bridge events")

        snapshot = None
        for event in events:
            if self.state_store and self.state_store.event_processed(event.id):
                self._ack_event(event.id)
                continue
            LOGGER.info("Handling bridge event %s:%s", event.id, event.type)
            snapshot = self._handle_event(event, snapshot)
            if self.state_store:
                self.state_store.mark_events_processed([event.id])
            self._ack_event(event.id)

        changed = self.task_engine.continue_active_tasks()
        if changed:
            LOGGER.info("Advanced %s active task(s)", len(changed))
        if self.mission_engine:
            advanced_missions = self.mission_engine.continue_active_missions()
            if advanced_missions:
                LOGGER.info("Advanced %s active mission(s)", len(advanced_missions))
        self._observe_and_alert(snapshot)

    def _handle_event(self, event, snapshot):
        if self.mission_engine:
            self.mission_engine.handle_event(event)
        if event.type == "user_order":
            snapshot = snapshot or self.bridge.snapshot()
            task = self.task_engine.handle_user_order(event, snapshot)
            if task:
                LOGGER.info("Drafted task %s: %s", task.id, task.title)
        elif event.type == "task_approved":
            task_id = str(event.payload.get("task_id", ""))
            if task_id:
                self.task_engine.activate_task(task_id)
        elif event.type == "task_cancelled":
            task_id = str(event.payload.get("task_id", ""))
            if task_id:
                self.task_engine.cancel_task(task_id)
        elif event.type == "plan_approved":
            plan_id = str(event.payload.get("plan_id", ""))
            task_id = str(event.payload.get("task_id", ""))
            if task_id:
                self.task_engine.activate_task(task_id)
            elif plan_id and int(event.payload.get("protocol_version", 1)) < 2:
                response = self.bridge.apply(plan_id)
                LOGGER.info("Applied approved plan %s: %s", plan_id, response.get("status"))
        elif event.type == "persona_updated":
            if self.state_store:
                self.state_store.set_memory(
                    int(event.payload.get("player_index", 0)),
                    "persona",
                    str(event.payload.get("persona", "practical teammate")),
                )
        elif event.type in {
            "plan_denied",
            "paused",
            "resumed",
            "plan_applied",
            "plan_blocked",
            "preview_requested",
        }:
            LOGGER.info("Observed %s", event.type)
        else:
            LOGGER.debug("Ignoring event type %s", event.type)
        return snapshot

    def _ack_event(self, event_id: int) -> None:
        ack = getattr(self.bridge, "ack_events", None)
        if callable(ack):
            ack([event_id])

    def _observe_and_alert(self, snapshot) -> None:
        if self.alert_engine is None and self.state_store is None:
            return
        now = time.monotonic()
        if snapshot is None and now - self._last_observation_at < self.observation_seconds:
            return
        snapshot = snapshot or self.bridge.snapshot()
        self._last_observation_at = now
        if self.state_store:
            self.state_store.save_observation(_snapshot_observation(snapshot))
        if self.alert_engine is None:
            return
        for alert in self.alert_engine.evaluate(snapshot):
            publish = getattr(self.bridge, "publish_alert", None)
            if callable(publish):
                publish(
                    alert.fingerprint,
                    alert.message,
                    alert.player_index,
                    alert.severity.value,
                    alert.data,
                    alert.tick,
                )
            else:
                self.bridge.say(alert.message, alert.player_index)


def build_service(settings: Settings) -> CompanionService:
    bridge = FactorioBridge.from_connection(
        settings.rcon_host,
        settings.rcon_port,
        settings.rcon_password,
        secret=settings.bridge_secret,
        snapshot_radius=settings.snapshot_radius,
    )
    state_store = CompanionStateStore(settings.state_path)

    def inspect_world_state(
        player_index: int,
        force: str,
        surface: str,
        *,
        limit: int = 100,
    ) -> dict:
        bounded_limit = max(1, min(200, int(limit)))
        profile = bridge.world_profile(surface, force)
        sectors = bridge.survey_sectors(
            surface=surface,
            force=force,
            page_size=min(100, bounded_limit),
            max_items=bounded_limit,
        )
        patches = bridge.resource_patches(
            surface=surface,
            force=force,
            page_size=min(100, bounded_limit),
            max_items=bounded_limit,
        )
        bootstrap = bridge.bootstrap_state(
            player_index,
            surface,
            force,
        )
        state_store.save_world_profile(profile)
        for sector in sectors:
            state_store.save_survey_sector(
                sector,
                profile.profile_fingerprint,
            )
        if bootstrap is not None:
            state_store.save_bootstrap_state(bootstrap)
        return {
            "ok": True,
            "world_profile": profile.to_dict(),
            "bootstrap_state": (
                bootstrap.to_dict() if bootstrap is not None else None
            ),
            "survey_sectors": [
                sector.to_dict() for sector in sectors
            ],
            "resource_patches": [
                patch.to_dict() for patch in patches
            ],
            "result_limit": bounded_limit,
            "possibly_truncated": (
                len(sectors) >= bounded_limit
                or len(patches) >= bounded_limit
            ),
            "factorio_authoritative": True,
        }

    def execute_observation_tool(name: str, arguments: dict) -> dict:
        result = bridge.execute_observation_tool(name, arguments)
        state_store.save_observation(Observation.from_dict(result))
        return result

    mission_strategist = RuleBasedMissionStrategist()
    def execute_mission_tool(name: str, arguments: dict) -> dict:
        mission_id = str(arguments.get("mission_id", ""))
        force = str(arguments.get("force", "player"))
        surface = str(arguments.get("surface", "nauvis"))
        if name == "inspect_mission":
            mission = next(
                (
                    value
                    for value in bridge.missions(force=force)
                    if value.spec.id == mission_id
                ),
                None,
            )
            return {
                "ok": mission is not None,
                "mission": mission.to_dict() if mission else None,
                "local_summary": state_store.mission_summary(mission_id),
            }
        if name == "inspect_technologies":
            return {
                "ok": True,
                "technologies": [
                    value.to_dict()
                    for value in bridge.technologies(force)
                ],
            }
        if name == "inspect_capabilities":
            return {
                "ok": True,
                "capabilities": bridge.capabilities(force).to_dict(),
            }
        if name == "inspect_catalog":
            mission = next(
                (
                    value
                    for value in bridge.missions(force=force)
                    if value.spec.id == mission_id
                ),
                None,
            )
            if mission is None or not mission.spec.catalog_profile_hash:
                return {
                    "ok": False,
                    "error": "mission has no bound catalog profile",
                }
            profile = bridge.catalog_profile(mission_id=mission_id)
            ledger = bridge.catalog_status(mission_id)
            completed = set(ledger.completed_items)
            pending = [
                target.to_dict()
                for target in ledger.targets
                if (target.catalog_id or target.item) not in completed
            ]
            return {
                "ok": True,
                "profile": {
                    "id": profile.id,
                    "manifest_hash": profile.manifest_hash,
                    "source_game_version": profile.source_game_version,
                    "runtime_game_version": profile.runtime_game_version,
                    "entry_count": len(profile.entries),
                    "finite_technology_count": len(
                        profile.finite_technologies
                    ),
                },
                "ledger": {
                    "status": ledger.status,
                    "completed": len(ledger.completed_items),
                    "total": len(ledger.targets),
                    "launch_count": ledger.launch_count,
                    "next_targets": pending[:50],
                    "truncated": len(pending) > 50,
                },
            }
        if name == "inspect_architecture":
            mission = next(
                (
                    value
                    for value in bridge.missions(force=force)
                    if value.spec.id == mission_id
                ),
                None,
            )
            return {
                "ok": mission is not None,
                "selected": (
                    mission.spec.architecture.value if mission else ""
                ),
                "envelope_hash": (
                    mission.envelope.envelope_hash if mission else ""
                ),
                "quotes": [
                    value.to_dict()
                    for value in bridge.architecture_quotes(mission_id)
                ][:10],
            }
        if name == "inspect_modules":
            mission = next(
                (
                    value
                    for value in bridge.missions(force=force)
                    if value.spec.id == mission_id
                ),
                None,
            )
            return {
                "ok": mission is not None,
                "templates": [
                    value.to_dict()
                    for value in bridge.module_templates()
                ][:50],
                "instances": [
                    value.to_dict()
                    for value in (
                        mission.module_instances if mission else ()
                    )
                ][:100],
                "instances_truncated": bool(
                    mission and len(mission.module_instances) > 100
                ),
            }
        if name in {"inspect_production", "inspect_logistics"}:
            category = (
                "production"
                if name == "inspect_production"
                else "logistics"
            )
            return bridge.observe(
                category,
                force=force,
                surface=surface,
            ).to_dict()
        if name in {"inspect_resources", "inspect_rail_network"}:
            snapshot = bridge.snapshot()
            mission = next(
                (
                    value
                    for value in bridge.missions(force=force)
                    if value.spec.id == mission_id
                ),
                None,
            )
            owner = mission.spec.owner_player if mission else 0
            player = next(
                (value for value in snapshot.players if value.index == owner),
                snapshot.players[0] if snapshot.players else None,
            )
            site_context = bridge.site_context(
                surface,
                force,
                player.position.to_dict() if player else {"x": 0, "y": 0},
                512,
            )
            world_state = inspect_world_state(
                owner,
                force,
                surface,
                limit=100,
            )
            if name == "inspect_rail_network":
                return {
                    "ok": True,
                    "world_state": world_state,
                    "resource_patches": site_context.get(
                        "resource_patches",
                        [],
                    ),
                    "rail_infrastructure": site_context.get(
                        "rail_infrastructure",
                        {},
                    ),
                    "companion_rail_services": bridge.rail_services(
                        force=force,
                        surface=surface,
                        mission_id=mission_id,
                    ),
                    "rail_networks": [
                        value.to_dict()
                        for value in bridge.rail_networks(
                            force=force,
                            surface=surface,
                            mission_id=mission_id,
                        )
                    ][:25],
                    "power_poles": site_context.get("power_poles", []),
                    "blockers_total": site_context.get(
                        "blockers_total",
                        0,
                    ),
                    "blockers_truncated": site_context.get(
                        "blockers_truncated",
                        False,
                    ),
                }
            return {
                "ok": True,
                "site_context": site_context,
                "world_state": world_state,
            }
        if name == "inspect_verification":
            mission = next(
                (
                    value
                    for value in bridge.missions(force=force)
                    if value.spec.id == mission_id
                ),
                None,
            )
            return {
                "ok": mission is not None,
                "blocker": mission.blocker if mission else "mission not found",
                "tasks": [
                    task.to_dict()
                    for task in bridge.tasks()
                    if task.mission_id == mission_id
                ],
            }
        raise BridgeError(f"unsupported mission inspection tool: {name}")

    tool_registry = ForemanToolRegistry(state_store)
    mission_tool_names = {
        str(tool["name"]) for tool in MISSION_READ_TOOLS
    }
    for schema in OPENAI_OBSERVATION_TOOLS:
        name = str(schema["name"])
        group = "shared" if name in mission_tool_names else "conversation"
        tool_registry.register(
            ForemanToolSpec.from_openai_schema(
                schema,
                permission=ToolPermission.READ,
                group=group,
            ),
            lambda arguments, _context, tool_name=name: (
                execute_mission_tool(tool_name, arguments)
                if arguments.get("mission_id") and tool_name in mission_tool_names
                else execute_observation_tool(tool_name, arguments)
            ),
        )
    registered = set(tool_registry.names())
    for schema in MISSION_READ_TOOLS:
        name = str(schema["name"])
        if name in registered:
            continue
        tool_registry.register(
            ForemanToolSpec.from_openai_schema(
                schema,
                permission=ToolPermission.READ,
                group="mission",
            ),
            lambda arguments, _context, tool_name=name: execute_mission_tool(
                tool_name,
                arguments,
            ),
        )

    coverage_cache: dict[str, object] = {}

    def inspect_capability_coverage(arguments: dict, _context) -> dict:
        force = str(arguments.get("force", "player"))
        capabilities = bridge.capabilities(force)
        report = coverage_cache.get(capabilities.fingerprint)
        if report is None:
            report = classify_capability_coverage(
                bridge.prototype_catalog(force),
                bridge.technologies(force),
                capability_fingerprint=capabilities.fingerprint,
            )
            coverage_cache.clear()
            coverage_cache[capabilities.fingerprint] = report
        return report.page(
            int(arguments.get("cursor", 0)),
            int(arguments.get("limit", 100)),
        )

    tool_registry.register(
        ForemanToolSpec(
            "inspect_capability_coverage",
            (
                "Inspect paginated deterministic support classifications for "
                "the force's current recipes and placeable entities."
            ),
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "force": {"type": "string"},
                    "cursor": {"type": "integer"},
                    "limit": {"type": "integer"},
                },
                "required": ["force", "cursor", "limit"],
            },
            permission=ToolPermission.READ,
            group="shared",
            requires_capability_fingerprint=False,
        ),
        inspect_capability_coverage,
    )
    tool_registry.register(
        ForemanToolSpec(
            "inspect_material_sources",
            (
                "Inspect registered item and fluid sources available on the "
                "current force and surface."
            ),
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "player_index": {"type": "integer"},
                    "force": {"type": "string"},
                    "surface": {"type": "string"},
                },
                "required": ["player_index", "force", "surface"],
            },
            permission=ToolPermission.READ,
            group="shared",
        ),
        lambda arguments, _context: {
            "ok": True,
            "items": [
                endpoint.to_dict()
                for endpoint in bridge.inputs(
                    str(arguments.get("force", "")),
                    str(arguments.get("surface", "")),
                    int(arguments.get("player_index", 0)),
                )
            ],
            "fluids": [
                endpoint.to_dict()
                for endpoint in bridge.fluid_inputs(
                    str(arguments.get("force", "")),
                    str(arguments.get("surface", "")),
                    int(arguments.get("player_index", 0)),
                )
            ],
        },
    )
    tool_registry.register(
        ForemanToolSpec(
            "inspect_world_state",
            (
                "Inspect the authoritative map profile, physical/provisional "
                "survey sectors, merged resource patches, and fresh-world "
                "bootstrap checkpoint. Results are bounded and Factorio "
                "remains authoritative."
            ),
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "player_index": {"type": "integer"},
                    "force": {"type": "string"},
                    "surface": {"type": "string"},
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 200,
                    },
                },
                "required": [
                    "player_index",
                    "force",
                    "surface",
                    "limit",
                ],
            },
            permission=ToolPermission.READ,
            group="shared",
            requires_capability_fingerprint=False,
        ),
        lambda arguments, _context: inspect_world_state(
            int(arguments.get("player_index", 0)),
            str(arguments.get("force", "player")),
            str(arguments.get("surface", "nauvis")),
            limit=int(arguments.get("limit", 100)),
        ),
    )

    def inspect_plan_blueprint(arguments: dict, _context) -> dict:
        plan_id = str(arguments.get("plan_id", ""))
        raw_plan = next(
            (
                value
                for value in bridge.plans()
                if str(value.get("id") or value.get("plan_id") or "")
                == plan_id
            ),
            None,
        )
        if raw_plan is None:
            return {"ok": False, "error": f"plan not found: {plan_id}"}
        plan = PlanRevision.from_dict(raw_plan)
        capabilities = bridge.capabilities(plan.goal.force)
        catalog = PrototypeCatalog.from_dict(
            bridge.prototype_catalog(plan.goal.force)
        )
        blueprint_ir = PlanBlueprintCompiler().compile(
            plan,
            catalog,
            capability_fingerprint=capabilities.fingerprint,
            available_entities=(
                *capabilities.entities,
                *capabilities.machines,
            ),
            available_recipes=capabilities.recipes,
        )
        report = blueprint_ir.validate(
            catalog,
            available_entities=(
                *capabilities.entities,
                *capabilities.machines,
            ),
            available_recipes=capabilities.recipes,
        )
        bounds = blueprint_ir.bounds
        draftsman = DraftsmanBlueprintAdapter()
        return {
            "ok": report.valid,
            "plan_id": plan.plan_id,
            "revision_hash": plan.revision_hash,
            "blueprint_ir_fingerprint": blueprint_ir.fingerprint,
            "capability_fingerprint": capabilities.fingerprint,
            "entity_count": len(blueprint_ir.entities),
            "tile_count": len(blueprint_ir.tiles),
            "port_count": len(blueprint_ir.ports),
            "bounds": bounds.to_dict() if bounds is not None else None,
            "validation": report.to_dict(),
            "backends": {
                "native": True,
                "draftsman": draftsman.available,
                "draftsman_version": draftsman.version(),
            },
            "factorio_authoritative": True,
        }

    tool_registry.register(
        ForemanToolSpec(
            "inspect_plan_blueprint",
            (
                "Inspect the deterministic backend-neutral geometry summary "
                "and static validation report for one already compiled plan. "
                "Factorio validation remains authoritative."
            ),
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "plan_id": {"type": "string"},
                },
                "required": ["plan_id"],
            },
            permission=ToolPermission.READ,
            group="shared",
        ),
        inspect_plan_blueprint,
    )

    topology_block_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "id": {"type": "string"},
            "capability": {"type": "string"},
            "objective": {"type": "string"},
            "recipe": {"type": "string"},
            "target_item": {"type": "string"},
            "target_rate_per_minute": {"type": "number"},
            "zone_id": {"type": "string"},
        },
        "required": [
            "id",
            "capability",
            "objective",
            "recipe",
            "target_item",
            "target_rate_per_minute",
            "zone_id",
        ],
    }
    topology_flow_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "id": {"type": "string"},
            "material_kind": {
                "type": "string",
                "enum": ["item", "fluid"],
            },
            "material_name": {"type": "string"},
            "source_id": {"type": "string"},
            "target_id": {"type": "string"},
            "rate_per_minute": {"type": "number"},
            "logistics_modes": {
                "type": "array",
                "items": {"type": "string"},
            },
            "target_port": {"type": "string"},
        },
        "required": [
            "id",
            "material_kind",
            "material_name",
            "source_id",
            "target_id",
            "rate_per_minute",
            "logistics_modes",
            "target_port",
        ],
    }

    def quote_generic_production(arguments: dict, context) -> dict:
        force = str(arguments.get("force", context.force))
        surface = str(arguments.get("surface", context.surface))
        capabilities = bridge.capabilities(force)
        if (
            context.capability_fingerprint
            and capabilities.fingerprint
            != context.capability_fingerprint
        ):
            return {
                "ok": False,
                "issue": {
                    "code": "stale_capabilities",
                    "message": (
                        "The force capability fingerprint changed; inspect "
                        "capabilities before quoting again."
                    ),
                    "repair_options": ["inspect_capabilities"],
                },
            }
        catalog = PrototypeCatalog.from_dict(
            bridge.prototype_catalog(force)
        )
        compiler = GenericProductionCompiler(
            catalog,
            ProceduralPlanner(catalog),
        )
        target = str(arguments.get("target_item", ""))
        rate = float(arguments.get("target_rate_per_minute", 0))
        if rate <= 0:
            recipe = catalog.recipe_for_product(target)
            if recipe is None:
                raise ValueError(
                    f"no currently enabled recipe produces {target}"
                )
            machine = catalog.machine_for_category(
                recipe.category,
                surface,
            )
            product = next(
                (
                    value
                    for value in recipe.products
                    if value.name == target
                ),
                recipe.products[0],
            )
            rate = (
                60
                * machine.crafting_speed
                / recipe.energy
                * product.amount
            )
        item_sources = bridge.inputs(
            force,
            surface,
            int(arguments.get("player_index", context.player_index)),
        )
        fluid_sources = bridge.fluid_inputs(
            force,
            surface,
            int(arguments.get("player_index", context.player_index)),
        )
        graph = compiler.graph(
            target,
            rate,
            surface,
            item_terminals={value.item for value in item_sources},
            fluid_terminals={value.fluid for value in fluid_sources},
        )
        return {
            "ok": True,
            "target_item": target,
            "target_rate_per_minute": rate,
            "item_requirements": graph.item_requirements,
            "fluid_requirements": graph.fluid_requirements,
            "blocks": [
                {
                    "recipe": node.recipe.name,
                    "machine": node.machine.name,
                    "machine_count": node.machine_count,
                    "crafts_per_minute": node.crafts_per_minute,
                }
                for node in graph.nodes
            ],
            "estimated_power_kw": sum(
                node.machine_count * node.machine.energy_usage_kw
                for node in graph.nodes
            ),
        }

    tool_registry.register(
        ForemanToolSpec(
            "quote_generic_production",
            (
                "Compute a deterministic unlocked-recipe graph, source "
                "requirements, machine counts, and power quote without geometry."
            ),
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "mission_id": {"type": "string"},
                    "stage_id": {"type": "string"},
                    "player_index": {"type": "integer"},
                    "force": {"type": "string"},
                    "surface": {"type": "string"},
                    "target_item": {"type": "string"},
                    "target_rate_per_minute": {"type": "number"},
                },
                "required": [
                    "mission_id",
                    "stage_id",
                    "player_index",
                    "force",
                    "surface",
                    "target_item",
                    "target_rate_per_minute",
                ],
            },
            permission=ToolPermission.ANALYZE,
            group="analysis",
            requires_capability_fingerprint=True,
        ),
        quote_generic_production,
    )

    def quote_rail_outpost(arguments: dict, context) -> dict:
        mission_id = str(arguments.get("mission_id", context.mission_id))
        force = str(arguments.get("force", context.force))
        capabilities = bridge.capabilities(force)
        if (
            context.capability_fingerprint
            and capabilities.fingerprint
            != context.capability_fingerprint
        ):
            return {
                "ok": False,
                "issue": {
                    "code": "stale_capabilities",
                    "message": (
                        "The force capability fingerprint changed; inspect "
                        "capabilities before quoting rail service again."
                    ),
                    "repair_options": ["inspect_capabilities"],
                },
            }
        mission = next(
            (
                value
                for value in bridge.missions(force=force)
                if value.spec.id == mission_id
            ),
            None,
        )
        if mission is None:
            raise ValueError(f"mission not found: {mission_id}")
        stage_id = str(arguments.get("stage_id", context.stage_id))
        stage = next(
            (value for value in mission.stages if value.id == stage_id),
            None,
        )
        if stage is None:
            raise ValueError(f"mission stage not found: {stage_id}")
        rates = {
            "iron-ore": max(
                1.0,
                float(arguments.get("iron_rate_per_minute", 900)),
            ),
            "copper-ore": max(
                1.0,
                float(arguments.get("copper_rate_per_minute", 900)),
            ),
        }
        quoted_stage = replace(
            stage,
            verification={
                **stage.verification,
                "domain": "rail-deliveries",
                "output_rates": rates,
            },
        )
        zone = next(
            (
                value
                for value in mission.envelope.expansion_zones
                if str(value.get("surface", context.surface))
                == context.surface
            ),
            mission.envelope.expansion_zones[0],
        )
        bounds = dict(zone.get("area") or zone)
        center = {
            "x": (
                float(bounds["left_top_x"])
                + float(bounds["right_bottom_x"])
            )
            / 2,
            "y": (
                float(bounds["left_top_y"])
                + float(bounds["right_bottom_y"])
            )
            / 2,
        }
        snapshot = replace(
            bridge.snapshot(),
            site_context=bridge.site_context(
                context.surface,
                force,
                center,
                256,
            ),
        )
        catalog = PrototypeCatalog.from_dict(
            bridge.prototype_catalog(force)
        )
        sketch = RuleBasedMissionStrategist().plan_sketch(
            mission,
            quoted_stage,
            capabilities,
            tuple(bridge.technologies(force)),
        )
        planner = RailOutpostCapabilityPlanner(
            mission,
            quoted_stage,
            snapshot,
            catalog,
        )
        supported, reasons = planner.supports(sketch, capabilities)
        if not supported:
            return {
                "ok": False,
                "issues": [
                    {
                        "code": "rail_capability_unavailable",
                        "message": reason,
                        "repair_options": [
                            "inspect_technologies",
                            "inspect_rail_network",
                            "reduce_rate",
                        ],
                    }
                    for reason in reasons
                ],
            }
        quote = planner.quote(sketch, capabilities)
        return {
            "ok": True,
            "planner_id": quote.planner_id,
            "material_quote": quote.material_quote,
            "power_kw": quote.power_kw,
            "area_tiles": quote.area_tiles,
            "throughput_headroom": quote.throughput_headroom,
            "risk": quote.risk.to_dict(),
            "reasons": list(quote.reasons),
            "rates": rates,
            "strategy": "two-dedicated-bidirectional-shuttles",
        }

    tool_registry.register(
        ForemanToolSpec(
            "quote_rail_outpost",
            (
                "Quote deterministic unlocked mining, loading, dedicated rail, "
                "train, unloading, power, and delivery-verification capabilities."
            ),
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "mission_id": {"type": "string"},
                    "stage_id": {"type": "string"},
                    "player_index": {"type": "integer"},
                    "force": {"type": "string"},
                    "surface": {"type": "string"},
                    "iron_rate_per_minute": {"type": "number"},
                    "copper_rate_per_minute": {"type": "number"},
                },
                "required": [
                    "mission_id",
                    "stage_id",
                    "player_index",
                    "force",
                    "surface",
                    "iron_rate_per_minute",
                    "copper_rate_per_minute",
                ],
            },
            permission=ToolPermission.ANALYZE,
            group="analysis",
            requires_capability_fingerprint=True,
        ),
        quote_rail_outpost,
    )

    def quote_rail_service(arguments: dict, _context) -> dict:
        request = RailServiceRequest(
            id=str(arguments.get("service_id", "rail-service")),
            material_kind=str(arguments.get("material_kind", "item")),
            material_name=str(arguments.get("material_name", "")),
            source_id=str(arguments.get("source_id", "")),
            target_id=str(arguments.get("target_id", "")),
            target_rate_per_minute=float(
                arguments.get("target_rate_per_minute", 0)
            ),
            route_distance_tiles=float(
                arguments.get("route_distance_tiles", 0)
            ),
            round_trip_minutes=float(
                arguments.get("round_trip_minutes", 0)
            ),
            stack_size=max(1, int(arguments.get("stack_size", 1))),
            force_rail=bool(arguments.get("force_rail", False)),
        )
        return {
            "ok": True,
            "quote": RailNetworkPlanner().quote(request).to_dict(),
            "standard": {
                "handedness": "right",
                "tracks": 2,
                "signal_spacing": 64,
                "item_train": "1-4",
                "fluid_train": "1-2",
                "mixed_cargo": False,
            },
        }

    tool_registry.register(
        ForemanToolSpec(
            "quote_rail_service",
            (
                "Quote one deterministic long-range item or fluid rail "
                "service using the campaign train and signaling standard."
            ),
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "service_id": {"type": "string"},
                    "material_kind": {
                        "type": "string",
                        "enum": ["item", "fluid"],
                    },
                    "material_name": {"type": "string"},
                    "source_id": {"type": "string"},
                    "target_id": {"type": "string"},
                    "target_rate_per_minute": {"type": "number"},
                    "route_distance_tiles": {"type": "number"},
                    "round_trip_minutes": {"type": "number"},
                    "stack_size": {"type": "integer"},
                    "force_rail": {"type": "boolean"},
                },
                "required": [
                    "service_id",
                    "material_kind",
                    "material_name",
                    "source_id",
                    "target_id",
                    "target_rate_per_minute",
                    "route_distance_tiles",
                    "round_trip_minutes",
                    "stack_size",
                    "force_rail",
                ],
            },
            permission=ToolPermission.ANALYZE,
            group="analysis",
            requires_capability_fingerprint=False,
        ),
        quote_rail_service,
    )

    def validate_topology(arguments: dict, context) -> dict:
        force = str(arguments.get("force", context.force))
        surface = str(arguments.get("surface", context.surface))
        capabilities = bridge.capabilities(force)
        item_sources = bridge.inputs(
            force,
            surface,
            int(arguments.get("player_index", context.player_index)),
        )
        fluid_sources = bridge.fluid_inputs(
            force,
            surface,
            int(arguments.get("player_index", context.player_index)),
        )
        sketch = PlanSketch(
            id="tool-topology-validation",
            mission_id=str(arguments.get("mission_id", "")),
            stage_id=str(arguments.get("stage_id", "")),
            objective=str(arguments.get("objective", "")),
            surfaces=(surface,),
            zones=(
                {"id": str(arguments.get("zone_id", ""))},
            ),
            blocks=tuple(
                dict(value) for value in arguments.get("blocks", [])
            ),
            flows=tuple(
                dict(value) for value in arguments.get("flows", [])
            ),
            logistics_modes=tuple(
                str(value)
                for value in arguments.get("logistics_modes", [])
            ),
            strategy_preferences={
                "domain": GenericProductionCompiler.id,
                "target_item": str(arguments.get("target_item", "")),
                "target_rate_per_minute": float(
                    arguments.get("target_rate_per_minute", 0)
                ),
            },
            capability_fingerprint=context.capability_fingerprint,
            sketch_schema=2,
        )
        issues = validate_generic_topology(
            sketch,
            capabilities,
            bridge.prototype_catalog(force),
            material_source_ids=(
                *[value.id for value in item_sources],
                *[value.id for value in fluid_sources],
            ),
        )
        return {
            "ok": not any(
                issue.severity == "error" for issue in issues
            ),
            "issues": [issue.to_dict() for issue in issues],
        }

    tool_registry.register(
        ForemanToolSpec(
            "validate_topology",
            (
                "Validate a coordinate-free production topology against the "
                "current capability fingerprint and registered material sources."
            ),
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "mission_id": {"type": "string"},
                    "stage_id": {"type": "string"},
                    "player_index": {"type": "integer"},
                    "force": {"type": "string"},
                    "surface": {"type": "string"},
                    "objective": {"type": "string"},
                    "zone_id": {"type": "string"},
                    "target_item": {"type": "string"},
                    "target_rate_per_minute": {"type": "number"},
                    "blocks": {
                        "type": "array",
                        "items": topology_block_schema,
                    },
                    "flows": {
                        "type": "array",
                        "items": topology_flow_schema,
                    },
                    "logistics_modes": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": [
                    "mission_id",
                    "stage_id",
                    "player_index",
                    "force",
                    "surface",
                    "objective",
                    "zone_id",
                    "target_item",
                    "target_rate_per_minute",
                    "blocks",
                    "flows",
                    "logistics_modes",
                ],
            },
            permission=ToolPermission.ANALYZE,
            group="analysis",
            requires_capability_fingerprint=True,
        ),
        validate_topology,
    )

    reasoner = create_reasoner(
        settings.reasoner,
        api_key=settings.openai_api_key,
        model=settings.openai_model,
        reasoning_effort=settings.openai_reasoning_effort,
        store_responses=settings.openai_store,
        tool_executor=execute_observation_tool,
        tool_registry=tool_registry,
        state_store=state_store,
    )
    if settings.reasoner.strip().lower() in {"openai", "responses"}:

        mission_strategist = ResilientMissionStrategist(
            OpenAIMissionStrategist(
                api_key=settings.openai_api_key,
                model=settings.openai_model,
                reasoning_effort=settings.openai_reasoning_effort,
                store_responses=settings.openai_store,
                tool_executor=execute_mission_tool,
                tool_registry=tool_registry,
                state_store=state_store,
            )
        )
    mission_engine = MissionEngine(
        bridge=bridge,
        strategist=mission_strategist,
        planner=ProceduralPlanner(),
        state_store=state_store,
    )
    alert_engine = AlertEngine(state_store, cooldown_seconds=settings.alert_cooldown_seconds)
    return CompanionService(
        bridge=bridge,
        reasoner=reasoner,
        planner=BlueSciencePlanner(),
        procedural_planner=ProceduralPlanner(),
        state_store=state_store,
        alert_engine=alert_engine,
        observation_seconds=settings.observation_seconds,
        mission_engine=mission_engine,
    )


def _snapshot_observation(snapshot) -> Observation:
    return Observation(
        category="overview",
        tick=snapshot.tick,
        force="shared",
        surface="shared",
        player_index=0,
        data={
            "forces": snapshot.forces,
            "surfaces": snapshot.surfaces,
            "planets": snapshot.planets,
            "tasks": snapshot.tasks,
            "workers": snapshot.workers,
            "production": snapshot.production,
            "fluids": snapshot.fluids,
            "power": snapshot.power,
            "logistics": snapshot.logistics,
            "machine_status": snapshot.machine_status,
            "platforms": snapshot.platforms,
        },
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the Factorio Companion service.")
    parser.add_argument("--once", action="store_true", help="Poll and process one batch of bridge events, then exit.")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if not settings.rcon_password:
        raise SystemExit("FACTORIO_RCON_PASSWORD must be set")

    service = build_service(settings)
    try:
        if args.once:
            service.run_once()
        else:
            service.run_forever(settings.poll_seconds)
    except BridgeError as exc:
        LOGGER.error("Bridge error: %s", exc)
        raise SystemExit(1) from exc
