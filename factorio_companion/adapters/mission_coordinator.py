from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from factorio_companion.contracts.models.topology import (
    PlanSketch,
)
from factorio_companion.domain.enums import (
    FactoryArchitecture,
    MissionStatus,
)
from factorio_companion.domain.factory import (
    ArchitectureQuote,
    CatalogProfile,
    ModuleTemplate,
)
from factorio_companion.domain.mission import (
    MissionStage,
    MissionState,
)
from factorio_companion.domain.planning import (
    PlanRevision,
)
from factorio_companion.domain.technology import (
    CapabilitySnapshot,
    ResearchPlan,
    TechnologySpec,
)

from ..contracts.errors import (
    MissionEngineError,
    MissionStrategyRequired,
    TopologyValidationError,
)
from ..factory_architecture import default_module_templates
from ..legacy_catalog import LegacyCatalog
from ..mission_blueprint import MissionBlueprintCompiler
from ..mission_planner import ResearchPlanError
from ..mission_strategy import MissionStrategist, RuleBasedMissionStrategist
from ..models import BridgeEvent, WorldSnapshot
from ..persistence.store import CompanionStateStore
from ..planning.kernel import ProceduralPlanner
from ..planning.types import MissingInputError
from ..reasoners import ReasonerDecision
from .mission_services import (
    CompileMissionStage,
    DecorateMissionPlan,
    PlanCatalogBatch,
    StageCompiledMissionPlan,
)

MISSION_EVENT_TYPES = {
    "mission_approved",
    "mission_architecture_requested",
    "mission_catalog_batch_complete",
    "mission_capabilities_changed",
    "mission_research_queued",
    "mission_stage_blocked",
    "mission_stage_complete",
    "research_started",
    "research_finished",
    "research_cancelled",
    "research_reversed",
    "research_moved",
    "rocket_launch_ordered",
    "rocket_launched",
    "rail_delivery",
    "task_completed",
}


_PLANNED_ENTITY = re.compile(r"\b[a-z]+-build-\d+-([a-z0-9][a-z0-9-]*)")


def readable_blocker(blocker: str) -> str:
    """A blocker in the player's words: no internal action ids, no full stop."""

    def named(match: re.Match[str]) -> str:
        return f"a planned {match.group(1).replace('-', ' ')}"

    text = _PLANNED_ENTITY.sub(named, blocker.strip())
    text = text.replace("worker could not path to", "I could not walk to")
    text = text.replace(
        "after exhausting physical approaches: no physical path found",
        "because nothing I can walk on leads there",
    )
    return text.rstrip(". ")


def depot_shortages(
    plan: PlanRevision,
    supply_chests: Mapping[str, Any],
    force: str,
    surfaces: set[str],
) -> dict[str, tuple[int, int]]:
    """Items a plan needs more of than the supply depot holds: (needs, holds).

    A plan whose work packages all draw on the bootstrap allowance takes
    nothing from the depot, so it is never short.
    """

    packages = plan.work_packages
    if packages and all(package.supply_mode == "bootstrap" for package in packages):
        return {}
    held: dict[str, int] = {}
    for chest in supply_chests.get(force, []) or []:
        if surfaces and str(chest.get("surface", "")) not in surfaces:
            continue
        for name, count in (chest.get("inventory") or {}).items():
            held[str(name)] = held.get(str(name), 0) + int(count)
    short = {
        str(name): (int(need), held.get(str(name), 0))
        for name, need in plan.required_items.items()
        if int(need) > held.get(str(name), 0)
    }
    return dict(
        sorted(short.items(), key=lambda value: (value[1][1] - value[1][0], value[0]))
    )


def _brief(reason: str, limit: int = 2) -> str:
    """Keep the first few of a long list of ``;``-separated reasons."""

    parts = [part.strip().rstrip(".") for part in reason.split(";") if part.strip()]
    if len(parts) <= limit:
        return "; ".join(parts)
    return "; ".join(parts[:limit]) + f"; and {len(parts) - limit} more like it"


class MissionBridge(Protocol):
    def capabilities(self, force: str = "player") -> CapabilitySnapshot: ...

    def technologies(
        self,
        force: str = "player",
        page_size: int = 100,
    ) -> list[TechnologySpec]: ...

    def missions(
        self,
        *,
        player_index: int | None = None,
        force: str = "",
        status: str = "",
    ) -> list[MissionState]: ...

    def stage_mission(
        self,
        mission: MissionState,
        research_plans: tuple[ResearchPlan, ...] | list[ResearchPlan] = (),
        *,
        catalog_profile: CatalogProfile | None = None,
        module_templates: tuple[ModuleTemplate, ...] | list[ModuleTemplate] = (),
    ) -> dict[str, Any]: ...

    def mission_step(self, mission_id: str) -> dict[str, Any]: ...

    def queue_research(
        self,
        mission_id: str,
        stage_id: str,
        plan: ResearchPlan,
        capability_fingerprint: str,
    ) -> dict[str, Any]: ...

    def snapshot(self) -> WorldSnapshot: ...

    def prototype_catalog(self, force: str = "player") -> dict[str, Any]: ...

    def validate_plan(self, plan: PlanRevision) -> dict[str, Any]: ...

    def stage_plan(self, plan: PlanRevision) -> dict[str, Any]: ...

    def say(
        self,
        message: str,
        player_index: int | None = None,
        idempotency_key: str = "",
    ) -> dict[str, Any]: ...


@dataclass
class MissionCoordinator:
    bridge: MissionBridge
    strategist: MissionStrategist = RuleBasedMissionStrategist()
    planner: ProceduralPlanner = ProceduralPlanner()
    state_store: CompanionStateStore | None = None
    blueprint_compiler: MissionBlueprintCompiler = MissionBlueprintCompiler()

    def stage_from_decision(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        decision: ReasonerDecision,
    ) -> MissionState:
        player = snapshot.player_for_event(event)
        if player is None:
            raise MissionEngineError("cannot stage a mission without a player")
        capabilities = self.bridge.capabilities(player.force)
        technologies = tuple(self.bridge.technologies(player.force))
        catalog = self.bridge.prototype_catalog(player.force)
        mission = self.blueprint_compiler.compile(
            decision,
            event,
            snapshot,
            capabilities,
            technologies,
            catalog,
        )
        campaign_profile: CatalogProfile | None = None
        linked_military: MissionState | None = None
        templates: tuple[ModuleTemplate, ...] = ()
        if mission.envelope.envelope_schema >= 2:
            campaign_profile = (
                LegacyCatalog.load()
                .bind_runtime(
                    catalog,
                    technologies,
                )
                .profile
            )
            templates = default_module_templates()
            linked_military = self.blueprint_compiler.compile_linked_military(
                mission,
                capabilities,
                technologies,
                catalog,
            )
        self._preflight(mission, capabilities, technologies)
        response = self._stage_mission(
            mission,
            catalog_profile=campaign_profile,
            module_templates=templates,
        )
        canonical = MissionState.from_dict(
            dict(response.get("mission") or mission.to_dict())
        )
        if linked_military is not None:
            self._stage_mission(
                linked_military,
                catalog_profile=campaign_profile,
                module_templates=templates,
            )
            self._remember(
                linked_military,
                (
                    "Linked military catalog mission is waiting for its own "
                    "explicit approval."
                ),
            )
        if self.state_store and campaign_profile is not None:
            self.state_store.save_catalog_profile(campaign_profile)
            self.state_store.save_architecture_quotes(
                canonical.spec.id,
                capabilities.fingerprint,
                canonical.architecture_quotes,
            )
            self.state_store.save_catalog_planning(
                canonical.spec.id,
                campaign_profile.manifest_hash,
                {
                    "selected_architecture": (canonical.spec.architecture.value),
                    "linked_military_mission_id": (
                        canonical.spec.linked_military_mission_id
                    ),
                    "catalog_target_count": len(
                        canonical.catalog_ledger.targets
                        if canonical.catalog_ledger is not None
                        else ()
                    ),
                    "finite_research_count": len(
                        canonical.spec.constraints.get(
                            "allowed_technologies",
                            [],
                        )
                    ),
                },
            )
        self._remember(
            canonical,
            "Mission is waiting for its owner to approve the bounded envelope.",
        )
        self._say(
            (
                f"Mission {canonical.spec.id} is ready for review. Its grant covers "
                f"{len(canonical.stages)} stages on "
                f"{', '.join(canonical.envelope.approved_surfaces)} and remains "
                "bounded by the displayed materials, power, area, and risk."
                + (
                    " Its military catalog is a linked, separately approvable "
                    f"mission: {canonical.spec.linked_military_mission_id}."
                    if canonical.spec.linked_military_mission_id
                    else ""
                )
            ),
            canonical.spec.owner_player,
            f"mission:{canonical.spec.id}:staged",
        )
        return canonical

    def _preflight(
        self,
        mission: MissionState,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
    ) -> None:
        """Refuse a mission whose first stage cannot be planned at all.

        Without this the player approves a mission that then pauses forever
        on a reason the planner already knew, such as a fluid ingredient or
        a locked recipe. Nothing is staged or saved here.

        Only single-stage missions are checked. In a longer mission an
        earlier stage (a survey, research) can remove the obstacle.
        """

        if mission.envelope.envelope_schema >= 2 or len(mission.stages) != 1:
            return
        stage = mission.stages[0]
        if stage.kind == "catalog":
            return
        try:
            if stage.kind == "research":
                self.strategist.research_plan(
                    mission, stage, capabilities, technologies
                )
                return
            sketch = self._prefer_existing_supply_stock(
                mission,
                stage,
                self.strategist.plan_sketch(mission, stage, capabilities, technologies),
            )
            compiled = CompileMissionStage(self.bridge, self.planner).execute(
                mission, stage, capabilities, technologies, sketch
            )
            plan = DecorateMissionPlan().execute(
                compiled, mission, stage, sketch, capabilities
            )
            validation = self.bridge.validate_plan(plan)
        except TopologyValidationError as exc:
            if callable(getattr(self.strategist, "repair_plan_sketch", None)):
                return  # a model strategist gets its repair attempts later
            raise MissionEngineError(_brief(str(exc))) from exc
        except (MissionEngineError, ResearchPlanError, ValueError) as exc:
            raise MissionEngineError(_brief(str(exc))) from exc
        if validation.get("status") == "blocked":
            errors = validation.get("errors") or ("Factorio rejected the plan",)
            raise MissionEngineError(_brief("; ".join(str(value) for value in errors)))

    def handle_event(self, event: BridgeEvent) -> None:
        if event.type not in MISSION_EVENT_TYPES:
            return
        mission_id = str(event.payload.get("mission_id", ""))
        if not mission_id:
            return
        if event.type == "mission_architecture_requested":
            architecture = str(event.payload.get("architecture", "auto"))
            self.revise_architecture(mission_id, architecture)
            return
        self.advance_mission(mission_id, reconsider=True)

    def revise_architecture(
        self,
        mission_id: str,
        requested: FactoryArchitecture | str,
    ) -> MissionState:
        requested_architecture = (
            requested
            if isinstance(requested, FactoryArchitecture)
            else FactoryArchitecture(str(requested))
        )
        missions = {mission.spec.id: mission for mission in self.bridge.missions()}
        mission = missions.get(mission_id)
        if mission is None:
            raise MissionEngineError(f"mission not found: {mission_id}")
        if mission.envelope.envelope_schema < 2:
            raise MissionEngineError(
                "architecture revisions require a schema-2 campaign"
            )
        if mission.grant is not None:
            raise MissionEngineError(
                "an approved architecture is immutable; cancel the grant first"
            )
        selected = self._select_architecture_quote(
            mission.architecture_quotes,
            requested_architecture,
        )
        related_ids = {mission_id}
        if mission.spec.linked_military_mission_id:
            related_ids.add(mission.spec.linked_military_mission_id)
        parent = str(mission.spec.constraints.get("parent_mission_id", ""))
        if parent:
            related_ids.add(parent)
        profile = self._campaign_profile(mission)
        canonical: MissionState | None = None
        for related_id in sorted(related_ids):
            related = missions.get(related_id)
            if related is None or related.grant is not None:
                continue
            constraints = {
                **related.spec.constraints,
                "requested_architecture": requested_architecture.value,
            }
            revised = replace(
                related,
                spec=replace(
                    related.spec,
                    architecture=selected,
                    constraints=constraints,
                ),
                envelope=replace(
                    related.envelope,
                    architecture=selected,
                ),
                module_instances=(),
                revision=related.revision + 1,
                status=MissionStatus.DRAFTED,
                blocker="",
            )
            response = self._stage_mission(
                revised,
                catalog_profile=profile,
                module_templates=default_module_templates(),
            )
            staged = MissionState.from_dict(
                dict(response.get("mission") or revised.to_dict())
            )
            if related_id == mission_id:
                canonical = staged
            if self.state_store:
                self.state_store.save_architecture_quotes(
                    staged.spec.id,
                    staged.capability_fingerprint,
                    staged.architecture_quotes,
                )
        if canonical is None:
            raise MissionEngineError("no unapproved campaign mission could be revised")
        self._say(
            (
                f"Mission {canonical.spec.id} now uses "
                f"{canonical.spec.architecture.value}; its envelope hash changed "
                "and requires approval."
            ),
            canonical.spec.owner_player,
            (
                f"mission:{canonical.spec.id}:architecture:"
                f"{canonical.revision}:{canonical.spec.architecture.value}"
            ),
        )
        return canonical

    def continue_active_missions(self) -> list[MissionState]:
        changed: list[MissionState] = []
        for mission in self.bridge.missions():
            if mission.status not in {
                MissionStatus.ACTIVE,
                MissionStatus.PAUSED_STRATEGY,
            }:
                continue
            advanced = self.advance_mission(mission.spec.id)
            if advanced is not None:
                changed.append(advanced)
        return changed

    def advance_mission(
        self,
        mission_id: str,
        *,
        reconsider: bool = False,
    ) -> MissionState | None:
        response = self.bridge.mission_step(mission_id)
        raw = response.get("mission")
        if not isinstance(raw, dict):
            return None
        mission = MissionState.from_dict(raw)
        if mission.status == MissionStatus.PAUSED_STRATEGY:
            mission = self._resolve_strategy(mission, reconsider=reconsider)
        if mission.status == MissionStatus.BLOCKED and mission.blocker:
            self._say_blocked(mission)
        self._remember(
            mission,
            mission.blocker or f"Mission status is {mission.status.value}.",
        )
        return mission

    def _resolve_strategy(
        self,
        mission: MissionState,
        *,
        reconsider: bool,
    ) -> MissionState:
        stage = next(
            (value for value in mission.stages if value.id == mission.current_stage_id),
            None,
        )
        if stage is None:
            return mission
        capabilities = self.bridge.capabilities(mission.spec.force)
        technologies = tuple(self.bridge.technologies(mission.spec.force))
        try:
            if stage.kind == "research":
                research_plan = self.strategist.research_plan(
                    mission,
                    stage,
                    capabilities,
                    technologies,
                )
                self.bridge.queue_research(
                    mission.spec.id,
                    stage.id,
                    research_plan,
                    capabilities.fingerprint,
                )
                return self._canonical_mission(mission.spec.id)
            return self._compile_construction(
                mission,
                stage,
                capabilities,
                technologies,
                reconsider=reconsider,
            )
        except (
            MissionEngineError,
            ResearchPlanError,
            MissingInputError,
            ValueError,
        ) as exc:
            failed = replace(mission, blocker=str(exc))
            self._say(
                (
                    f"Mission {mission.spec.id} is paused at {stage.id}: {exc}. "
                    "Compiled work, monitoring, status, and cancellation remain "
                    "available."
                ),
                mission.spec.owner_player,
                (
                    f"mission:{mission.spec.id}:{stage.id}:strategy:"
                    f"{capabilities.fingerprint}:{type(exc).__name__}"
                ),
            )
            self._remember(failed, str(exc), {"stage_id": stage.id})
            return failed

    def _compile_construction(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
        *,
        reconsider: bool = False,
    ) -> MissionState:
        sketch = (
            PlanCatalogBatch(self.bridge).execute(
                mission,
                stage,
                capabilities,
                technologies,
            )
            if stage.kind == "catalog"
            else self.strategist.plan_sketch(
                mission,
                stage,
                capabilities,
                technologies,
            )
        )
        sketch = self._prefer_existing_supply_stock(
            mission,
            stage,
            sketch,
        )
        repair = getattr(self.strategist, "repair_plan_sketch", None)
        maximum_repairs = 3
        for attempt in range(maximum_repairs + 1):
            try:
                return self._compile_construction_once(
                    mission,
                    stage,
                    capabilities,
                    technologies,
                    sketch,
                    reconsider=reconsider,
                )
            except TopologyValidationError as exc:
                if (
                    attempt >= maximum_repairs
                    or sketch.sketch_schema < 2
                    or not callable(repair)
                ):
                    raise
                sketch = repair(
                    mission,
                    stage,
                    capabilities,
                    technologies,
                    sketch,
                    exc.issues,
                    attempt + 1,
                )
        raise MissionStrategyRequired(
            "topology repair stopped without a compilable proposal"
        )

    def _prefer_existing_supply_stock(
        self,
        mission: MissionState,
        stage: MissionStage,
        sketch: PlanSketch,
    ) -> PlanSketch:
        verification = stage.verification
        if not (
            verification.get("register_supply") and verification.get("batch_production")
        ):
            return sketch
        target_item = str(verification.get("target_item", ""))
        if not target_item:
            return sketch
        minimum_count = max(
            1,
            int(
                verification.get(
                    "minimum_supply_count",
                    math.ceil(
                        float(
                            verification.get(
                                "target_rate_per_minute",
                                0,
                            )
                        )
                    ),
                )
            ),
        )
        snapshot_reader = getattr(self.bridge, "snapshot", None)
        if not callable(snapshot_reader):
            return sketch
        snapshot = snapshot_reader()
        approved_surfaces = set(mission.envelope.approved_surfaces)
        stocked = sum(
            int((chest.get("inventory") or {}).get(target_item, 0))
            for chest in snapshot.supply_chests.get(
                mission.spec.force,
                [],
            )
            if str(chest.get("surface", "")) in approved_surfaces
        )
        if stocked < minimum_count:
            return sketch
        return replace(
            sketch,
            id=f"{sketch.id}:stocked:{target_item}:{minimum_count}",
            blocks=(),
            logistics_modes=("managed-chest",),
            strategy_preferences={
                **sketch.strategy_preferences,
                "domain": "supply-stock",
                "target_item": target_item,
                "minimum_count": minimum_count,
                "observed_count": stocked,
            },
            acceptance_metrics={target_item: float(minimum_count)},
            sketch_schema=max(2, sketch.sketch_schema),
        )

    def _compile_construction_once(
        self,
        mission: MissionState,
        stage: MissionStage,
        capabilities: CapabilitySnapshot,
        technologies: tuple[TechnologySpec, ...],
        sketch: PlanSketch,
        *,
        reconsider: bool = False,
    ) -> MissionState:
        compiled = CompileMissionStage(
            self.bridge,
            self.planner,
            self.state_store,
        ).execute(
            mission,
            stage,
            capabilities,
            technologies,
            sketch,
            reconsider=reconsider,
        )
        plan = DecorateMissionPlan().execute(
            compiled,
            mission,
            stage,
            sketch,
            capabilities,
        )
        StageCompiledMissionPlan(
            self.bridge,
            self.state_store,
        ).execute(plan)
        self._say(
            (
                f"Mission stage {stage.id} compiled as {plan.plan_id} and was "
                "automatically granted because it fits the approved envelope."
            ),
            mission.spec.owner_player,
            f"mission:{mission.spec.id}:{stage.id}:compiled:{plan.revision_hash}",
        )
        self._say_depot_shortage(mission, stage, plan)
        return self._canonical_mission(mission.spec.id)

    def _say_blocked(self, mission: MissionState) -> None:
        """Tell the player once that a mission has stopped and why.

        A blocked mission builds nothing more until someone acts, and the
        player is the only one who can: saying nothing reads as still working.
        """

        title = mission.spec.title or mission.spec.id
        reason = readable_blocker(mission.blocker)
        self._say(
            (
                f"{title} is stuck and has stopped building: {reason}. What "
                "is already built stays in place. Check "
                f"/fc mission status {mission.spec.id} for the details."
            ),
            mission.spec.owner_player,
            f"mission:{mission.spec.id}:blocked:"
            f"{mission.current_stage_id}:{mission.blocker}"[:240],
        )

    def _say_depot_shortage(
        self,
        mission: MissionState,
        stage: MissionStage,
        plan: PlanRevision,
    ) -> None:
        """Tell the player now when the depot cannot supply the granted plan.

        The mod waits for supplies and retries on its own, which is right, but
        a wait nobody hears about looks like a stall.
        """

        snapshot_reader = getattr(self.bridge, "snapshot", None)
        if not callable(snapshot_reader):
            return
        try:
            supply_chests = snapshot_reader().supply_chests
        except Exception:  # noqa: BLE001 - a note must never fail a compile
            return
        short = depot_shortages(
            plan,
            supply_chests,
            mission.spec.force,
            set(mission.envelope.approved_surfaces),
        )
        if not short:
            return
        listing = ", ".join(
            f"{need - have} more {name.replace('-', ' ')} (needs {need}, holds {have})"
            for name, (need, have) in list(short.items())[:5]
        )
        more = len(short) - 5
        self._say(
            (
                f"The supply depot is short for this plan: {listing}"
                + (f", and {more} more items" if more > 0 else "")
                + ". I will start building as soon as the rest is in a supply "
                "chest or the logistic network."
            ),
            mission.spec.owner_player,
            f"mission:{mission.spec.id}:{stage.id}:short:{plan.revision_hash}",
        )

    def _stage_mission(
        self,
        mission: MissionState,
        *,
        catalog_profile: CatalogProfile | None = None,
        module_templates: tuple[ModuleTemplate, ...] = (),
    ) -> dict[str, Any]:
        return self.bridge.stage_mission(
            mission,
            catalog_profile=catalog_profile,
            module_templates=module_templates,
        )

    def _campaign_profile(self, mission: MissionState) -> CatalogProfile:
        if self.state_store is not None:
            profile = self.state_store.load_catalog_profile(
                mission.spec.catalog_profile,
                mission.spec.catalog_profile_hash,
            )
            if profile is not None:
                return profile
        reader = getattr(self.bridge, "catalog_profile", None)
        if callable(reader):
            return reader(
                mission_id=mission.spec.id,
                profile_hash=mission.spec.catalog_profile_hash,
            )
        raise MissionEngineError(
            "the campaign catalog profile is unavailable for revision"
        )

    @staticmethod
    def _select_architecture_quote(
        quotes: Iterable[ArchitectureQuote],
        requested: FactoryArchitecture,
    ) -> FactoryArchitecture:
        feasible = tuple(quote for quote in quotes if quote.feasible)
        if requested != FactoryArchitecture.AUTO:
            if not any(quote.architecture == requested for quote in feasible):
                raise MissionEngineError(
                    f"{requested.value} is not feasible for this campaign"
                )
            return requested
        if not feasible:
            raise MissionEngineError(
                "no quoted architecture is feasible for this campaign"
            )
        tie_break = {
            FactoryArchitecture.HYBRID_RAIL: 0,
            FactoryArchitecture.RAIL_CITY_BLOCK: 1,
            FactoryArchitecture.MAIN_BUS: 2,
        }
        return min(
            feasible,
            key=lambda quote: (
                quote.transport_cost,
                quote.footprint_tiles,
                quote.material_cost,
                -quote.expansion_headroom,
                tie_break[quote.architecture],
            ),
        ).architecture

    def _canonical_mission(self, mission_id: str) -> MissionState:
        for mission in self.bridge.missions():
            if mission.spec.id == mission_id:
                return mission
        raise MissionEngineError(f"mission disappeared after update: {mission_id}")

    def _remember(
        self,
        mission: MissionState,
        summary: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        if self.state_store:
            self.state_store.set_mission_summary(
                mission.spec.id,
                mission.spec.owner_player,
                summary,
                {
                    "status": mission.status.value,
                    "stage_id": mission.current_stage_id,
                    "capability_fingerprint": mission.capability_fingerprint,
                    **(payload or {}),
                },
            )

    def _say(
        self,
        message: str,
        player_index: int,
        idempotency_key: str,
    ) -> None:
        try:
            self.bridge.say(
                message,
                player_index,
                idempotency_key=idempotency_key,
            )
        except TypeError:
            self.bridge.say(message, player_index)
