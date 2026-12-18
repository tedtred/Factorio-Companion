"""Runs the fresh-world bootstrap as a mission a player can ask for.

``scripts/run_headless_fresh_campaign.py`` certifies the bootstrap: survey,
hand mining, hand crafting, temporary furnaces, steam power, the first depot,
electric mining and smelting. This module carries the same phases out from
inside the service, so "start a base" in a brand-new game reaches them.

The work is one long sequence with many waits. It is written as a generator
that yields wherever the script slept, and the runtime resumes it once per
cycle. Finished phases and the plan in flight are saved, so a restarted
service carries on where the last one stopped.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

from factorio_companion.bootstrap.application import (
    bootstrap_worker_supply_targets,
    starter_plan,
)
from factorio_companion.bootstrap.inventory import (
    inventory_preparation_plan,
    temporary_furnace_positions,
)
from factorio_companion.bootstrap.mission import bootstrap_mission
from factorio_companion.bootstrap.power import (
    compile_power_fuel_buffer,
    compile_power_fuel_delivery,
    compile_power_layout,
    power_plan_has_fuel_buffer,
)
from factorio_companion.bootstrap.survey import (
    select_bootstrap_site,
    site_reaches_water,
    survey_plan,
    survey_requirements_met,
    survey_sector_centers,
)
from factorio_companion.bootstrap.types import (
    BOOTSTRAP_RADIUS,
    BootstrapSite,
    FreshBootstrapError,
)
from factorio_companion.bridge import BridgeError
from factorio_companion.capabilities.mining import MiningCapabilityPlanner
from factorio_companion.capabilities.smelting import SmeltingCapabilityPlanner
from factorio_companion.contracts import execution_id_for_plan
from factorio_companion.contracts.errors import MissionEngineError
from factorio_companion.contracts.models.topology import PlanSketch
from factorio_companion.domain.enums import MissionStatus
from factorio_companion.domain.events import DurableEvent
from factorio_companion.domain.execution import (
    ExecutionPhase,
    ExecutionState,
    PackageStatus,
)
from factorio_companion.domain.mission import MissionStage, MissionState
from factorio_companion.domain.planning import PlanRevision
from factorio_companion.mission_planner import TechnologyGraph
from factorio_companion.models import (
    BridgeEvent,
    PlayerSnapshot,
    Position,
    WorldSnapshot,
)
from factorio_companion.persistence.store import CompanionStateStore
from factorio_companion.planning.catalog import PrototypeCatalog
from factorio_companion.reasoners import ReasonerDecision

LOGGER = logging.getLogger(__name__)

MISSION_KIND = "fresh_start"
MISSION_PREFIX = "fc-fresh-bootstrap-"
PHASES = (
    "survey",
    "starter",
    "power-stock",
    "power",
    "research",
    "supply",
    "fuel",
    "mining",
    "smelting-stock",
    "plates",
)
STARTER_TRIGGER_TECHNOLOGIES = ("electronics", "steam-power")
MISSION_RESEARCH_TECHNOLOGIES = ("automation", "electric-mining-drill")
# Researched on top of the certified opening when the start comes from a
# request. Without underground belts nothing built later can cross the long
# belt lines the opening lays, so the base it leaves could not be extended.
EXTRA_RESEARCH_TECHNOLOGIES = ("logistics",)
MINING_RATES = {"iron-ore": 60.0, "copper-ore": 30.0, "coal": 30.0, "stone": 15.0}
PLATE_RATES = {"iron-plate": 60.0, "copper-plate": 30.0}
# Game ticks a technology or the power network may take to settle before the
# start is reported as stuck. Ticks, not seconds, so game speed does not matter.
SETTLE_TICKS = 60 * 60 * 20
REPLENISH_ROUNDS = 3
PHASE_NOTES = {
    "survey": "I've walked the area and picked a spot with ore and water.",
    "starter": (
        "The first plates are smelted by hand, which unlocked electronics and "
        "steam power."
    ),
    "power": "Steam power is running, with a lab and the first supply depot.",
    "research": "Automation and electric mining drills are researched.",
    "mining": "Electric drills are mining iron, copper, coal and stone.",
}


# Mod sets whose first hour is the base game's: burner drills, stone furnaces,
# plates crafted for electronics and steam power, then a boiler and engines.
KNOWN_OPENING_MODS = frozenset({"base"})


class FreshStartBlocked(RuntimeError):
    """The start cannot go on; the message is for the player."""


def is_fresh_start_mission(mission_id: str) -> bool:
    return str(mission_id).startswith(MISSION_PREFIX)


class FreshStartProgressStore:
    """Finished phases and saved plans of each start, kept in the state file."""

    def __init__(self, store: CompanionStateStore) -> None:
        self._connection = store.connection
        self._connection.execute(
            "CREATE TABLE IF NOT EXISTS fresh_start_progress ("
            "mission_id TEXT PRIMARY KEY, progress_json TEXT NOT NULL)"
        )
        self._connection.commit()

    def load(self, mission_id: str) -> dict[str, Any]:
        row = self._connection.execute(
            "SELECT progress_json FROM fresh_start_progress WHERE mission_id = ?",
            (mission_id,),
        ).fetchone()
        return dict(json.loads(row[0])) if row else {}

    def save(self, mission_id: str, progress: dict[str, Any]) -> None:
        self._connection.execute(
            "INSERT INTO fresh_start_progress (mission_id, progress_json) "
            "VALUES (?, ?) ON CONFLICT(mission_id) DO UPDATE SET "
            "progress_json = excluded.progress_json",
            (mission_id, json.dumps(progress, sort_keys=True, default=_json_default)),
        )
        self._connection.commit()


def _json_default(value: object) -> object:
    if hasattr(value, "items"):
        return dict(value)  # type: ignore[call-overload]
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


class FreshStartCampaign:
    """One fresh start, from the approved mission to measured plates."""

    def __init__(
        self,
        bridge: Any,
        progress_store: FreshStartProgressStore,
        mission: MissionState,
        say: Callable[[str, str], None],
    ) -> None:
        self.bridge = bridge
        self._progress_store = progress_store
        self.mission_id = mission.spec.id
        self.owner = int(mission.spec.owner_player)
        self.force = mission.spec.force
        self.surface = (
            mission.envelope.approved_surfaces[0]
            if mission.envelope.approved_surfaces
            else "nauvis"
        )
        self._say = say
        self.progress = progress_store.load(self.mission_id)
        self.progress.setdefault("phase", "")
        self.progress.setdefault("plans", {})

    # -- persistence ------------------------------------------------------

    def _save(self) -> None:
        self._progress_store.save(self.mission_id, self.progress)

    def _done(self, phase: str) -> bool:
        current = str(self.progress.get("phase", ""))
        return current in PHASES and PHASES.index(current) >= PHASES.index(phase)

    def _finish(self, phase: str) -> None:
        self.progress["phase"] = phase
        self._save()
        note = PHASE_NOTES.get(phase)
        if note:
            self._say(note, f"fresh-start:{self.mission_id}:phase:{phase}")
        if self.progress.get("stop_after") == phase:
            raise FreshStartPaused(phase)

    # -- live state -------------------------------------------------------

    def _mission(self) -> MissionState:
        mission = next(
            (
                value
                for value in self.bridge.missions()
                if value.spec.id == self.mission_id
            ),
            None,
        )
        if mission is None:
            raise FreshStartBlocked("the mission is no longer in the save")
        return replace(
            mission,
            capability_fingerprint=self.bridge.capabilities(self.force).fingerprint,
        )

    def _bootstrap(self) -> Any:
        state = self.bridge.bootstrap_status(self.owner, self.surface, self.force)
        if state is None:
            raise FreshStartBlocked("the save holds no bootstrap state")
        return state

    def _inventory(self) -> dict[str, int]:
        return dict(self._bootstrap().inventory_ledger.current)

    def _catalog(self) -> PrototypeCatalog:
        return PrototypeCatalog.from_dict(
            self.bridge.prototype_catalog(self.force, page_size=200)
        )

    def _researched(self) -> set[str]:
        return {
            value.name
            for value in self.bridge.technologies(self.force)
            if value.researched
        }

    def _tick(self) -> int:
        return int(self.bridge.ping()["tick"])

    def _advance_stage(self) -> None:
        response = self.bridge.mission_step(self.mission_id)
        if not response.get("ok", True):
            raise FreshStartBlocked(f"the mission stage did not advance: {response}")

    def _planning_context(
        self,
        observed: dict[str, Any],
        center: Position,
        radius: int = 96,
    ) -> dict[str, Any]:
        local = self.bridge.site_context(
            self.surface,
            self.force,
            center.to_dict(),
            radius,
            resource_sample_limit=512,
        )
        return {
            **observed,
            "center": center.to_dict(),
            "radius": radius,
            "resource_patches_by_name": self._patches_by_name(),
            "blockers": local.get("blockers", []),
            "blockers_total": local.get("blockers_total", 0),
            "blockers_truncated": local.get("blockers_truncated", False),
            "water_rows": observed.get("water_rows", []),
            "water_samples": observed.get("water_samples", []),
            "offshore_pump_placements": observed.get("offshore_pump_placements", []),
        }

    def _patches_by_name(self) -> dict[str, list[dict[str, Any]]]:
        patches: dict[str, list[dict[str, Any]]] = {}
        for patch in sorted(
            self.bridge.resource_patches(surface=self.surface, force=self.force),
            key=lambda value: (value.resource, value.id),
        ):
            patches.setdefault(patch.resource, []).append(patch.to_dict())
        return patches

    # -- plans ------------------------------------------------------------

    def _saved_plan(self, key: str) -> PlanRevision | None:
        saved = self.progress["plans"].get(key)
        return PlanRevision.from_dict(saved) if saved else None

    def _keep_plan(self, key: str, plan: PlanRevision) -> None:
        self.progress["plans"][key] = plan.to_dict()
        self._save()

    def _execution(self, execution_id: str) -> ExecutionState | None:
        return next(
            (value for value in self.bridge.executions() if value.id == execution_id),
            None,
        )

    def _run_plan(
        self,
        key: str,
        build: Callable[[], PlanRevision],
    ) -> Iterator[None]:
        """Build a plan once, stage it once, and drive it to completion.

        The plan is saved before it is staged. After a restart the saved plan
        is driven on instead of a fresh one being compiled from an inventory
        the half-finished plan has already changed.
        """

        plan = self._saved_plan(key)
        if plan is None:
            plan = build()
            self._keep_plan(key, plan)
        if not plan.actions:
            return
        execution_id = execution_id_for_plan(plan.to_dict())
        if self._execution(execution_id) is None:
            validation = self.bridge.validate_plan(plan)
            if str(validation.get("status", "")) != "valid":
                errors = validation.get("errors") or validation
                raise FreshStartBlocked(f"Factorio rejected the {key} plan: {errors}")
            staged = self.bridge.stage_plan(plan)
            if str(staged.get("status", "approved")) not in {"approved", ""}:
                raise FreshStartBlocked(f"the {key} plan could not be staged: {staged}")
        yield from self._drive(execution_id, key)

    def _drive(self, execution_id: str, label: str) -> Iterator[None]:
        while True:
            execution = self._execution(execution_id)
            if execution is None:
                raise FreshStartBlocked(f"the {label} work vanished from the save")
            if execution.phase == ExecutionPhase.COMPLETE:
                return
            if execution.phase in {ExecutionPhase.BLOCKED, ExecutionPhase.CANCELLED}:
                raise FreshStartBlocked(
                    f"the {label} work {execution.phase.value}: "
                    f"{execution.blocker or execution.progress_note}"
                )
            active = [
                package
                for package in execution.packages
                if package.status
                not in {
                    PackageStatus.COMPLETE,
                    PackageStatus.CANCELLED,
                    PackageStatus.BLOCKED,
                }
            ]
            for package in active or list(execution.packages[:1]):
                response = self.bridge.bootstrap_step(
                    self.owner,
                    self.surface,
                    self.force,
                    execution_id=execution.id,
                    package_id=package.id,
                    compact=True,
                    max_actions=16,
                )
                if response.get("status") == "blocked":
                    detail = (
                        response.get("error")
                        or (response.get("execution") or {}).get("blocker")
                        or "unknown blocker"
                    )
                    raise FreshStartBlocked(f"the {label} work is blocked: {detail}")
            yield

    def _wait_for_technologies(
        self, names: tuple[str, ...], label: str
    ) -> Iterator[None]:
        deadline = self._tick() + SETTLE_TICKS
        while True:
            missing = [name for name in names if name not in self._researched()]
            if not missing:
                return
            if self._tick() > deadline:
                raise FreshStartBlocked(f"{label} did not unlock {', '.join(missing)}")
            yield

    def _inventory_plan(
        self,
        mission: MissionState,
        site: BootstrapSite,
        context: dict[str, Any],
        **options: Any,
    ) -> PlanRevision:
        bootstrap = self._bootstrap()
        plan, _projection = inventory_preparation_plan(
            mission,
            bootstrap.id,
            dict(bootstrap.inventory_ledger.current),
            site,
            context,
            self._catalog(),
            world_profile_fingerprint=str(self.progress["profile_fingerprint"]),
            seed=int(self.progress["seed"]),
            **options,
        )
        return plan

    # -- the sequence -----------------------------------------------------

    def run(self) -> Iterator[None]:
        mission = self._mission()
        bootstrap = self.bridge.bootstrap_start(
            self.owner,
            self.surface,
            self.force,
            self.mission_id,
            mission.envelope.envelope_hash,
            origin={"x": 0, "y": 0},
        )
        if "seed" not in self.progress:
            profile = self.bridge.world_profile(self.surface, self.force)
            self.progress["seed"] = int(profile.seed)
            self.progress["profile_fingerprint"] = profile.profile_fingerprint
            self._save()
        steam_blocks = int(mission.spec.constraints.get("steam_blocks", 1))
        engines = steam_blocks * 2

        if not self._done("survey"):
            yield from self._survey(mission, bootstrap.id)
        observed, site = self._site()

        if self.progress.get("gather"):
            yield from self._gather(site, observed)

        if not self._done("starter"):

            def build_starter() -> PlanRevision:
                current = self._mission()
                plan, _projection = starter_plan(
                    current,
                    bootstrap.id,
                    self._inventory(),
                    site,
                    self._planning_context(observed, site.center),
                    self._catalog(),
                    world_profile_fingerprint=str(self.progress["profile_fingerprint"]),
                    seed=int(self.progress["seed"]),
                )
                self.progress["temporary_furnaces"] = [
                    value.to_dict() for value in temporary_furnace_positions(plan)
                ]
                return plan

            yield from self._run_plan("starter", build_starter)
            yield from self._wait_for_technologies(
                STARTER_TRIGGER_TECHNOLOGIES, "the first plates"
            )
            self._advance_stage()
            self._finish("starter")

        furnaces = tuple(
            Position.from_dict(value)
            for value in self.progress.get("temporary_furnaces", [])
        )
        power = self._saved_plan("power")
        if power is None:
            power = compile_power_layout(
                self._mission(),
                bootstrap.id,
                site,
                self._planning_context(observed, site.center),
                self._catalog(),
                world_profile_fingerprint=str(self.progress["profile_fingerprint"]),
                seed=int(self.progress["seed"]),
                depot_stock={},
                include_lab=True,
                clear_wrecks=False,
                steam_blocks=steam_blocks,
            )
            self._keep_plan("power", power)

        if not self._done("power-stock"):

            def build_power_stock() -> PlanRevision:
                targets = bootstrap_worker_supply_targets(power)
                if "automation-science-pack" not in self._researched():
                    targets["lab"] = max(
                        targets.get("lab", 0), self._inventory().get("lab", 0) + 1
                    )
                return self._inventory_plan(
                    self._mission(),
                    site,
                    self._planning_context(observed, site.center),
                    stage_suffix="power",
                    plan_suffix=f"power-stock-{power.revision_hash[:12]}",
                    targets=targets,
                    furnace_positions=furnaces,
                    clear_plan=power,
                    clear_wrecks=False,
                    title="Physical compact-power construction stock",
                    summary=(
                        "Reuse the temporary furnace bank to craft the exact "
                        "steam, lab, and starter-depot construction stock."
                    ),
                )

            yield from self._run_plan("power-stock", build_power_stock)
            yield from self._wait_for_technologies(
                ("automation-science-pack",), "crafting the lab"
            )
            self._finish("power-stock")

        if not self._done("power"):
            yield from self._run_plan("power", lambda: power)
            yield from self._power_gate(site, engines)
            self._advance_stage()
            self._finish("power")

        if not self._done("research"):
            yield from self._research(site, observed, power, furnaces)

        if not self._done("supply"):
            yield from self._supply(site, observed, furnaces)

        if not self._done("fuel"):
            if not power_plan_has_fuel_buffer(power):
                yield from self._fuel_buffer(site, observed, power, furnaces)
            yield from self._power_gate(site, engines)
            self._finish("fuel")

        if not self._done("mining"):
            mining = self._saved_plan("mining") or self._domain_plan(
                "mining", site, MINING_RATES
            )
            self._keep_plan("mining", mining)
            yield from self._replenish("mining", mining, site, observed, furnaces)
            yield from self._run_plan("mining", lambda: mining)
            self._finish("mining")

        if not self._done("smelting-stock"):
            smelting = self._saved_plan("smelting") or self._domain_plan(
                "smelting", site, PLATE_RATES
            )
            self._keep_plan("smelting", smelting)
            yield from self._replenish("smelting", smelting, site, observed, furnaces)
            self._finish("smelting-stock")

        if not self._done("plates"):
            yield from self._fuel_delivery(site, observed, power)
            yield from self._power_gate(site, engines)
            smelting = self._saved_plan("smelting")
            if smelting is None:
                raise FreshStartBlocked("the smelting plan was not saved")
            yield from self._run_plan("smelting", lambda: smelting)
            yield from self._power_gate(site, engines)
            kit = replace(smelting, required_items=dict(STARTER_KIT))
            yield from self._replenish("kit", kit, site, observed, furnaces)
            self._say(
                "The depot now holds a starter kit of belts, inserters, poles "
                "and assemblers for your first builds.",
                f"fresh-start:{self.mission_id}:kit",
            )
            yield from self._finalize(bootstrap.id)
            self._finish("plates")

    def _gather(self, site: BootstrapSite, observed: dict[str, Any]) -> Iterator[None]:
        """Hand-gather the asked raw items on top of what the worker holds."""

        wanted = {
            str(name): int(count)
            for name, count in dict(self.progress["gather"]).items()
            if int(count) > 0
        }
        number = int(self.progress.get("gather_count", 0)) + 1
        reached = str(self.progress.get("phase", ""))
        suffix = GATHER_STAGE.get(reached, "plates")

        def build() -> PlanRevision:
            held = self._inventory()
            return self._inventory_plan(
                self._mission(),
                site,
                self._planning_context(observed, site.center),
                stage_suffix=suffix,
                plan_suffix=f"gather-{number}",
                targets={
                    name: held.get(name, 0) + count for name, count in wanted.items()
                },
                title="Gather by hand",
                summary="Physically hand-gather the asked raw materials.",
            )

        yield from self._run_plan(f"gather-{number}", build)
        self.progress["gather_count"] = number
        self.progress["gather"] = {}
        self._save()
        listed = ", ".join(f"{count} {name}" for name, count in sorted(wanted.items()))
        self._say(
            f"Gathered {listed} by hand. I am holding it.",
            f"fresh-start:{self.mission_id}:gather:{number}",
        )
        if self.progress.get("stop_after") == "gather":
            raise FreshStartPaused("gather")

    def _survey(self, mission: MissionState, bootstrap_id: str) -> Iterator[None]:
        centers = survey_sector_centers()
        for ring in range(5):
            ring_centers = tuple(
                value
                for value in centers
                if int(max(abs(value.x), abs(value.y)) / 96) == ring
            )
            surveyed = {
                (value.center.x, value.center.y)
                for value in self.bridge.survey_sectors(
                    surface=self.surface, force=self.force
                )
                if value.status == "complete"
            }
            pending = tuple(
                value for value in ring_centers if (value.x, value.y) not in surveyed
            )
            if pending or self._saved_plan(f"survey-{ring + 1}") is not None:

                def build(
                    ring: int = ring, pending: tuple[Position, ...] = pending
                ) -> PlanRevision:
                    return survey_plan(
                        mission,
                        bootstrap_id,
                        pending,
                        batch_index=ring + 1,
                        world_profile_fingerprint=str(
                            self.progress["profile_fingerprint"]
                        ),
                        seed=int(self.progress["seed"]),
                    )

                yield from self._run_plan(f"survey-{ring + 1}", build)
            sectors = self.bridge.survey_sectors(surface=self.surface, force=self.force)
            patches = self.bridge.resource_patches(
                surface=self.surface, force=self.force
            )
            if not survey_requirements_met(sectors, patches):
                continue
            radius = _observed_radius(sectors)
            context = self.bridge.site_context(
                self.surface,
                self.force,
                {"x": 0, "y": 0},
                radius,
                resource_sample_limit=512,
            )
            try:
                site = select_bootstrap_site(context, patches)
            except FreshBootstrapError:
                if ring < 4:
                    continue
                raise
            if ring < 4 and not site_reaches_water(site):
                continue
            self.progress["selected_site"] = site.to_dict()
            self.progress["observed_radius"] = radius
            self._advance_stage()
            self._finish("survey")
            return
        raise FreshStartBlocked(
            "I walked 384 tiles out and did not find iron, copper, coal, stone "
            "and water close enough together to start a base"
        )

    def _site(self) -> tuple[dict[str, Any], BootstrapSite]:
        data = dict(self.progress.get("selected_site") or {})
        if not data:
            raise FreshStartBlocked("the survey did not record a site")
        observed = self.bridge.site_context(
            self.surface,
            self.force,
            {"x": 0, "y": 0},
            int(self.progress.get("observed_radius", 192)),
            resource_sample_limit=512,
        )
        score = tuple(data.get("score") or ())
        site = BootstrapSite(
            Position.from_dict(data.get("center")),
            {str(name): float(value) for name, value in data["bounds"].items()},
            dict(data.get("offshore_pump") or {}),
            tuple(str(value) for value in data.get("resource_patch_ids", [])),
            score,  # type: ignore[arg-type]
        )
        return observed, site

    def _power_gate(self, site: BootstrapSite, engines: int) -> Iterator[None]:
        deadline = self._tick() + SETTLE_TICKS
        while True:
            context = self.bridge.site_context(
                self.surface, self.force, site.center.to_dict(), 96
            )
            built = [
                value
                for value in context.get("power_producers", [])
                if str(value.get("name", "")) == "steam-engine"
            ]
            networks = {int(value.get("electric_network_id") or 0) for value in built}
            observation = self.bridge.observe(
                "power",
                player_index=self.owner,
                force=self.force,
                surface=self.surface,
                radius=192,
            )
            status = dict(observation.data.get("machine_status") or {})
            power = dict(observation.data.get("power") or {})
            capacity = max(1, len(built)) * 900_000
            reserve = (capacity - float(power.get("generated_watts", 0))) / capacity
            if (
                len(built) == engines
                and len(networks) == 1
                and 0 not in networks
                and not int(status.get("no_power", 0))
                and not int(status.get("low_power", 0))
                and reserve + 1e-9 >= 0.20
            ):
                return
            if self._tick() > deadline:
                raise FreshStartBlocked(
                    f"steam power did not settle: {len(built)} of {engines} engines "
                    f"running, {int(status.get('no_power', 0))} machines unpowered"
                )
            yield

    def _research(
        self,
        site: BootstrapSite,
        observed: dict[str, Any],
        power: PlanRevision,
        furnaces: tuple[Position, ...],
    ) -> Iterator[None]:
        lab = _entity_position(power, "lab")
        graph = TechnologyGraph(self.bridge.technologies(self.force))
        capabilities = self.bridge.capabilities(self.force)
        wanted = tuple(
            str(name)
            for name in self._mission().spec.constraints.get(
                "allowed_technologies", MISSION_RESEARCH_TECHNOLOGIES
            )
        )
        research = graph.make_research_plan(
            self.mission_id, wanted, capabilities.fingerprint
        )
        packs = {
            str(name): int(count)
            for name, count in research.science_requirements.items()
            if int(count) > 0
        }

        def build() -> PlanRevision:
            return self._inventory_plan(
                self._mission(),
                site,
                self._planning_context(observed, site.center),
                stage_suffix="research",
                plan_suffix="research-science",
                targets=packs,
                furnace_positions=furnaces,
                terminal_transfers=(
                    {
                        "description": (
                            "Load the exact mission science bill into the "
                            "powered bootstrap lab."
                        ),
                        "destination_entity": "lab",
                        "destination_position": lab.to_dict(),
                        "destination_inventory": "lab-input",
                        "items": packs,
                    },
                ),
                title="Physical bootstrap research science",
                summary=(
                    "Craft and load the exact science bill needed for legal "
                    "automation and electric-mining research."
                ),
            )

        if packs:
            yield from self._run_plan("research-science", build)
        mission = self._mission()
        stage = next(
            value for value in mission.stages if value.id.endswith("-research")
        )
        queued = self.bridge.queue_research(
            self.mission_id, stage.id, research, capabilities.fingerprint
        )
        if str(queued.get("status", "")) not in {"queued", "already_researched"}:
            raise FreshStartBlocked(f"the research queue was rejected: {queued}")
        yield from self._wait_for_technologies(wanted, "the first research")
        self._advance_stage()
        self._finish("research")

    def _depot(self) -> tuple[str, Position]:
        bootstrap = self._bootstrap()
        if not bootstrap.depot:
            raise FreshStartBlocked("the power stage left no supply depot")
        return (
            str(bootstrap.depot.get("entity", "wooden-chest")),
            Position.from_dict(bootstrap.depot.get("position")),
        )

    def _supply(
        self,
        site: BootstrapSite,
        observed: dict[str, Any],
        furnaces: tuple[Position, ...],
    ) -> Iterator[None]:
        mining = self._saved_plan("mining") or self._domain_plan(
            "mining", site, MINING_RATES
        )
        self._keep_plan("mining", mining)
        stock = dict(mining.required_items)
        entity, position = self._depot()

        def build() -> PlanRevision:
            return self._inventory_plan(
                self._mission(),
                site,
                self._planning_context(observed, site.center),
                stage_suffix="supply",
                plan_suffix="supply-stock",
                targets=stock,
                furnace_positions=furnaces,
                terminal_transfers=(
                    {
                        "description": (
                            "Atomically stock the registered construction "
                            "depot from physical worker inventory."
                        ),
                        "destination_entity": entity,
                        "destination_position": position.to_dict(),
                        "destination_inventory": "chest",
                        "items": stock,
                    },
                ),
                title="Post-unlock construction supply",
                summary=(
                    "Use the live unlocked catalog to craft and stock the "
                    "exact deterministic local-buffer mining manifest."
                ),
            )

        yield from self._run_plan("supply-stock", build)
        self._advance_stage()
        self._finish("supply")

    def _fuel_buffer(
        self,
        site: BootstrapSite,
        observed: dict[str, Any],
        power: PlanRevision,
        furnaces: tuple[Position, ...],
    ) -> Iterator[None]:
        bootstrap = self._bootstrap()
        buffer = self._saved_plan("fuel-buffer")
        if buffer is None:
            buffer = compile_power_fuel_buffer(
                self._mission(),
                bootstrap.id,
                power,
                site,
                self._planning_context(observed, site.center),
                self._catalog(),
                world_profile_fingerprint=str(self.progress["profile_fingerprint"]),
                seed=int(self.progress["seed"]),
            )
            self._keep_plan("fuel-buffer", buffer)
        fuel_buffer = buffer

        def build() -> PlanRevision:
            return self._inventory_plan(
                self._mission(),
                site,
                self._planning_context(observed, site.center),
                stage_suffix="plates",
                plan_suffix="power-fuel-buffer-stock",
                targets=bootstrap_worker_supply_targets(fuel_buffer),
                furnace_positions=furnaces,
                clear_plan=fuel_buffer,
                title="Persistent steam-fuel reserve stock",
                summary=(
                    "Physically gather and craft the exact stock for the "
                    "stored power plan's fuel-buffer retrofit."
                ),
            )

        yield from self._run_plan("fuel-buffer-stock", build)
        yield from self._run_plan("fuel-buffer", lambda: fuel_buffer)

    def _domain_plan(
        self,
        domain: str,
        site: BootstrapSite,
        rates: dict[str, float],
    ) -> PlanRevision:
        mission = self._mission()
        stage = next(value for value in mission.stages if value.id.endswith("-plates"))
        capabilities = self.bridge.capabilities(self.force)
        context = self.bridge.site_context(
            self.surface,
            self.force,
            site.center.to_dict(),
            BOOTSTRAP_RADIUS,
            resource_sample_limit=512,
        )
        context["resource_patches_by_name"] = self._patches_by_name()
        snapshot = WorldSnapshot(
            tick=self._tick(),
            players=[
                PlayerSnapshot(
                    self.owner,
                    "fresh-start-owner",
                    self.force,
                    self.surface,
                    site.center,
                )
            ],
            surfaces=[self.surface],
            input_endpoints=[
                value.to_dict()
                for value in self.bridge.inputs(self.force, self.surface, self.owner)
            ],
            fluid_endpoints=[
                value.to_dict()
                for value in self.bridge.fluid_inputs(
                    self.force, self.surface, self.owner
                )
            ],
            site_context=context,
        )
        configured: MissionStage = replace(
            stage, verification={"domain": domain, "output_rates": dict(rates)}
        )
        bounds = dict(site.bounds)
        if domain == "smelting":
            # The 96x96 site holds the power block and the depot. One more
            # district beside it lets the smelting rows route around them.
            bounds = {
                "left": float(site.bounds["left"]) - 16,
                "top": float(site.bounds["top"]) - 32,
                "right": float(site.bounds["right"]) + 96,
                "bottom": float(site.bounds["bottom"]) + 32,
            }
        local = replace(
            mission,
            spec=replace(
                mission.spec,
                constraints={
                    **mission.spec.constraints,
                    "planning_center": site.center.to_dict(),
                    "planning_bounds": bounds,
                },
            ),
        )
        sketch = PlanSketch(
            f"fresh-{domain}",
            mission.spec.id,
            stage.id,
            configured.objective,
            (self.surface,),
            zones=mission.envelope.expansion_zones,
            strategy_preferences={
                "domain": domain,
                "output_chest": "wooden-chest",
                "allow_natural_obstacle_clearing": domain == "smelting",
                "source_aligned_rows": domain == "smelting",
                "compact_direct_outputs": False,
                "local_output_buffers": domain == "mining",
                "preferred_resource_patch_ids": (
                    list(site.resource_patch_ids) if domain == "mining" else []
                ),
            },
            acceptance_metrics=dict(rates),
            capability_fingerprint=capabilities.fingerprint,
        )
        planner: Any = (
            MiningCapabilityPlanner(local, configured, snapshot, self._catalog())
            if domain == "mining"
            else SmeltingCapabilityPlanner(local, configured, snapshot, self._catalog())
        )
        supported, reasons = planner.supports(sketch, capabilities)
        if not supported:
            raise FreshStartBlocked(
                f"{domain} cannot be planned here: {'; '.join(reasons)}"
            )
        try:
            plan = planner.compile(sketch, capabilities)
        except (MissionEngineError, ValueError) as exc:
            raise FreshStartBlocked(f"{domain} cannot be planned here: {exc}") from exc
        return replace(
            plan,
            plan_id=f"{plan.plan_id}-{domain}",
            goal=replace(
                plan.goal,
                id=f"{plan.goal.id}-{domain}",
                created_event_id=900_000_001 if domain == "mining" else 900_000_002,
            ),
        )

    def _supply_deficits(self, plan: PlanRevision) -> dict[str, int]:
        available: dict[str, int] = {}
        for chest in self.bridge.snapshot().supply_chests.get(self.force, []):
            for item, count in (chest.get("inventory") or {}).items():
                available[str(item)] = available.get(str(item), 0) + int(count)
        return {
            item: count - available.get(item, 0)
            for item, count in plan.required_items.items()
            if available.get(item, 0) < count
        }

    def _replenish(
        self,
        domain: str,
        plan: PlanRevision,
        site: BootstrapSite,
        observed: dict[str, Any],
        furnaces: tuple[Position, ...],
    ) -> Iterator[None]:
        entity, position = self._depot()
        # Building the earlier stages can draw on the same depot, so one
        # round does not always close the gap. Each round is its own plan.
        for attempt in range(1, REPLENISH_ROUNDS + 1):
            key = f"{domain}-replenishment-{attempt}"
            short = self._supply_deficits(plan)
            LOGGER.info("Fresh start %s round %d short of %s", domain, attempt, short)
            if self._saved_plan(key) is None and not short:
                return

            def build() -> PlanRevision:
                missing = self._supply_deficits(plan)
                inventory = self._inventory()
                fingerprint = hashlib.sha256(
                    json.dumps(
                        {
                            "construction_revision_hash": plan.revision_hash,
                            "inventory": inventory,
                            "missing": missing,
                        },
                        separators=(",", ":"),
                        sort_keys=True,
                    ).encode("utf-8")
                ).hexdigest()[:12]
                sources = tuple(
                    {
                        "id": endpoint.id,
                        "item": endpoint.item,
                        "entity": "wooden-chest",
                        "position": endpoint.position.to_dict(),
                        "rate_per_minute": endpoint.rate_per_minute,
                        "unit_number": endpoint.unit_number,
                    }
                    for endpoint in self.bridge.inputs(
                        self.force, self.surface, self.owner
                    )
                    if endpoint.id.startswith("fc-mission-input-")
                )
                return self._inventory_plan(
                    self._mission(),
                    site,
                    self._planning_context(
                        observed, site.center, radius=_plan_radius(plan, site.center)
                    ),
                    stage_suffix="plates",
                    plan_suffix=(
                        f"{domain}-replenishment-v3-{plan.revision_hash[:12]}-{fingerprint}"
                    ),
                    targets=missing,
                    furnace_positions=furnaces,
                    clear_plan=plan,
                    material_sources=sources,
                    terminal_transfers=(
                        {
                            "description": (
                                f"Atomically replenish the approved {domain} "
                                "construction deficit."
                            ),
                            "destination_entity": entity,
                            "destination_position": position.to_dict(),
                            "destination_inventory": "chest",
                            "items": missing,
                        },
                    )
                    if missing
                    else (),
                    title=f"Physical {domain} construction replenishment",
                    summary=(
                        "Gather and hand-craft the exact live depot deficit from "
                        "the deterministic domain quote."
                    ),
                )

            yield from self._run_plan(key, build)
        missing = self._supply_deficits(plan)
        if missing:
            raise FreshStartBlocked(f"the depot is still short for {domain}: {missing}")

    def _fuel_delivery(
        self,
        site: BootstrapSite,
        observed: dict[str, Any],
        power: PlanRevision,
    ) -> Iterator[None]:
        def build() -> PlanRevision:
            endpoints = sorted(
                (
                    endpoint
                    for endpoint in self.bridge.inputs(
                        self.force, self.surface, self.owner
                    )
                    if endpoint.item == "coal"
                    and endpoint.id.startswith(f"fc-mission-input-{self.mission_id}-")
                ),
                key=lambda endpoint: (
                    endpoint.position.y,
                    endpoint.position.x,
                    endpoint.id,
                ),
            )
            if not endpoints:
                raise FreshStartBlocked("mining left no coal output to fuel the boiler")
            return compile_power_fuel_delivery(
                self._mission(),
                self._bootstrap().id,
                power,
                endpoints[0],
                site,
                self._planning_context(observed, site.center),
                self._catalog(),
                world_profile_fingerprint=str(self.progress["profile_fingerprint"]),
                seed=int(self.progress["seed"]),
            )

        yield from self._run_plan("fuel-delivery", build)

    def _finalize(self, bootstrap_id: str) -> Iterator[None]:
        mission = self._mission()
        for _ in range(3):
            if mission.status == MissionStatus.COMPLETE:
                break
            self._advance_stage()
            yield
            mission = self._mission()
        if mission.status != MissionStatus.COMPLETE:
            raise FreshStartBlocked(
                f"the plates were built but the mission is {mission.status.value}: "
                f"{mission.blocker}"
            )
        response = self.bridge.bootstrap_step(
            self.owner,
            self.surface,
            self.force,
            finalize=True,
            bootstrap_id=bootstrap_id,
            mission_id=self.mission_id,
            envelope_hash=mission.envelope.envelope_hash,
        )
        if not response.get("ok", True) or response.get("status") != "complete":
            raise FreshStartBlocked(f"the start could not be closed out: {response}")


def _observed_radius(sectors: list[Any]) -> int:
    if not sectors:
        return 0
    return min(
        BOOTSTRAP_RADIUS,
        int(
            max(
                max(abs(value.center.x), abs(value.center.y)) + value.radius
                for value in sectors
            )
        ),
    )


def _entity_position(plan: PlanRevision, entity: str) -> Position:
    action = next(
        (
            value
            for value in plan.actions
            if value.type == "build" and value.payload.get("entity") == entity
        ),
        None,
    )
    if action is None:
        raise FreshStartBlocked(f"the power plan places no {entity}")
    return Position.from_dict(action.payload.get("position"))


def _plan_radius(plan: PlanRevision, center: Position) -> int:
    positions = [
        Position.from_dict(preview.get("position"))
        for preview in plan.entity_previews
        if preview.get("position")
    ]
    if not positions:
        return 96
    extent = max(
        max(abs(position.x - center.x), abs(position.y - center.y))
        for position in positions
    )
    return min(BOOTSTRAP_RADIUS, max(96, int(math.ceil(extent + 8))))


# Building stock left in the depot when the start ends. A new base has no
# mall, so without this every later build waits on belts and inserters that
# nothing makes. It covers a first science line or a first mall.
STARTER_KIT = {
    "transport-belt": 400,
    "underground-belt": 80,
    "inserter": 30,
    "long-handed-inserter": 10,
    "iron-chest": 4,
    "small-electric-pole": 100,
    "assembling-machine-1": 8,
    "wooden-chest": 6,
}

STOP_PHASES = frozenset({"starter", "power", "research", "gather"})
# Technologies the opening researches on its way; asking for one of these on
# an empty world is the opening run up to its research phase.
OPENING_RESEARCH = ("automation", "electric mining drill", "electric-mining-drill")
GATHERABLE = frozenset({"iron-ore", "copper-ore", "coal", "stone", "wood"})
# The mission stage a gathering plan belongs to, by the phase reached.
GATHER_STAGE = {
    "": "starter",
    "survey": "starter",
    "starter": "power",
    "power-stock": "power",
    "power": "research",
    "research": "supply",
}
PAUSE_NOTES = {
    "starter": (
        "That is done: a burner drill and stone furnaces are on the ore and the "
        "first plates are smelted. I am holding the plates and the starting "
        "tools. Say 'start a base' and I will carry on to steam power and a "
        "depot."
    ),
    "power": (
        "Steam power is running. Say 'start a base' and I will carry on with "
        "the depot, electric mining and smelting."
    ),
    "research": (
        "That research is done, with steam power and a lab running. Say "
        "'start a base' and I will carry on with the depot, electric mining "
        "and smelting."
    ),
    "gather": (
        "Say 'start a base' and I will carry on with the first plates, steam "
        "power and a depot."
    ),
}


class FreshStartPaused(Exception):
    """The start reached the phase the player asked it to stop after."""


START_HINT = (
    "Say 'start a base' and I will set up power, a depot, mining and smelting, "
    "then ask again"
)


class FreshStartSupervisor:
    """Mission lifecycle that also stages and runs fresh starts.

    Wraps the ordinary mission supervisor. A decision of kind ``fresh_start``
    stages the bootstrap mission. Once the player approves it, the campaign
    is resumed a little on every runtime cycle. Everything else is passed on.
    """

    def __init__(
        self,
        bridge: Any,
        store: CompanionStateStore,
        inner: Any,
        *,
        budget_seconds: float = 0.15,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._bridge = bridge
        self._progress = FreshStartProgressStore(store)
        self._inner = inner
        self._budget = budget_seconds
        self._clock = clock
        self._running: dict[str, Iterator[None]] = {}
        self._stopped: set[str] = set()
        self._known = False

    # -- staging ----------------------------------------------------------

    def _unstarted(self, event: BridgeEvent, snapshot: WorldSnapshot) -> bool:
        """True when the player's force has no supply depot yet."""

        player = snapshot.player_for_event(event)
        if player is None:
            return False
        try:
            return not self._bridge.snapshot().supply_chests.get(player.force)
        except Exception:  # noqa: BLE001 - a hint must never break staging
            return False

    def _stage_other(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        decision: ReasonerDecision,
    ) -> Any:
        """Stage an ordinary mission, pointing an unstarted base at its start.

        Everything the companion builds draws on a depot. Without one, the
        planner's own reason ("recipe is not currently available", a survey
        that never ends) hides the real next step, so name it.
        """

        if decision.mission_kind == "rocket_launch" and self._unstarted(
            event, snapshot
        ):
            raise MissionEngineError(
                "a rocket needs a working base first and nothing is built here "
                f"yet. {START_HINT}"
            )
        wanted = str(event.payload.get("text", "")).lower()
        if (
            ("research" in wanted or "unlock" in wanted)
            and any(name in wanted for name in OPENING_RESEARCH)
            and self._unstarted(event, snapshot)
        ):
            return self.stage_from_decision(
                event,
                snapshot,
                replace(
                    decision,
                    mission_kind=MISSION_KIND,
                    completion_target="research",
                    completion_amount=0.0,
                ),
            )
        try:
            return self._inner.stage_from_decision(event, snapshot, decision)
        except (MissionEngineError, LookupError, ValueError) as exc:
            if not self._unstarted(event, snapshot):
                raise
            raise MissionEngineError(
                f"{exc}. Nothing is built here yet. {START_HINT}"
            ) from exc

    def stage_from_decision(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        decision: ReasonerDecision,
    ) -> MissionState:
        if decision.mission_kind != MISSION_KIND:
            return self._stage_other(event, snapshot, decision)
        player = snapshot.player_for_event(event)
        if player is None:
            raise MissionEngineError("cannot start a base without a player")
        stop_after, gather = _stop_request(decision)
        for mission in self._bridge.missions():
            if is_fresh_start_mission(mission.spec.id) and mission.status not in {
                MissionStatus.COMPLETE,
                MissionStatus.CANCELLED,
            }:
                if mission.grant is not None and mission.spec.id in self._stopped:
                    return self._resume(mission, stop_after, gather)
                raise MissionEngineError(
                    f"a base start is already {mission.status.value} "
                    f"({mission.spec.id}); approve or cancel it in the Missions tab"
                )
        existing = self._bridge.snapshot()
        if existing.supply_chests.get(player.force):
            raise MissionEngineError(
                "this base already has a supply depot, so there is nothing to "
                "start from scratch; ask for what you want built next"
            )
        profile = self._bridge.world_profile(player.surface, player.force)
        other_mods = sorted(
            str(name)
            for name in profile.active_mods
            if str(name) not in KNOWN_OPENING_MODS
            and not str(name).startswith("factorio-companion")
        )
        if other_mods:
            raise MissionEngineError(
                "the start I can carry out is the base game's burner and steam "
                f"opening, and this save runs {', '.join(other_mods[:4])}"
                + (" and more" if len(other_mods) > 4 else "")
                + ", which may change it. Starting a base in a modded game is "
                "not something I can do yet"
            )
        capabilities = self._bridge.capabilities(player.force)
        mission = bootstrap_mission(
            str(event.id),
            capabilities.fingerprint,
            owner_player=player.index,
            force=player.force,
            surface=player.surface,
        )
        mission = replace(
            mission,
            spec=replace(
                mission.spec,
                title="Start a base",
                constraints={
                    **mission.spec.constraints,
                    "mission_kind": MISSION_KIND,
                    "allowed_technologies": [
                        *mission.spec.constraints.get(
                            "allowed_technologies", MISSION_RESEARCH_TECHNOLOGIES
                        ),
                        *EXTRA_RESEARCH_TECHNOLOGIES,
                    ],
                },
            ),
        )
        response = self._bridge.stage_mission(mission)
        if str(response.get("status", "")) != "awaiting_approval":
            raise MissionEngineError(f"the base start could not be staged: {response}")
        if stop_after:
            self._progress.save(
                mission.spec.id, {"stop_after": stop_after, "gather": gather}
            )
        return MissionState.from_dict(
            dict(response.get("mission") or mission.to_dict())
        )

    def _resume(
        self, mission: MissionState, stop_after: str, gather: dict[str, int]
    ) -> MissionState:
        """Carry a start that stopped on, up to the newly asked phase."""

        progress = self._progress.load(mission.spec.id)
        reached = str(progress.get("phase", ""))
        progress["gather"] = gather
        if (
            stop_after in PHASES
            and reached in PHASES
            and PHASES.index(reached) >= PHASES.index(stop_after)
        ):
            raise MissionEngineError(
                "that part of the start is already done; say 'start a base' "
                "to carry on with the rest"
            )
        progress["stop_after"] = stop_after
        self._progress.save(mission.spec.id, progress)
        self._stopped.discard(mission.spec.id)
        self._known = False
        self._tell(
            mission.spec.id,
            "Carrying on with the base from where I stopped. It is already "
            "approved, so there is nothing new to approve.",
            f"resume:{reached}:{stop_after}",
        )
        return mission

    # -- lifecycle --------------------------------------------------------

    def on_event(self, event: DurableEvent) -> None:
        if is_fresh_start_mission(event.mission_id):
            self._known = False
            return
        self._inner.on_event(event)

    def reconcile(self, limit: int = 100) -> int:
        self._known = False
        return int(self._inner.reconcile(limit))

    def tick(self) -> None:
        """Resume every running start for a short slice of time."""

        if not self._known:
            self._adopt()
        for mission_id in tuple(self._running):
            campaign = self._running[mission_id]
            deadline = self._clock() + self._budget
            try:
                while True:
                    next(campaign)
                    if self._clock() >= deadline:
                        break
            except StopIteration:
                self._running.pop(mission_id, None)
                self._stopped.add(mission_id)
                self._tell(
                    mission_id,
                    "Your base is started: steam power, a supply depot, electric "
                    "mining and smelting are running, and iron and copper plates "
                    "are registered as inputs. Ask me for what you want next.",
                    "done",
                )
            except FreshStartPaused as paused:
                self._running.pop(mission_id, None)
                self._stopped.add(mission_id)
                self._tell(mission_id, PAUSE_NOTES[str(paused)], f"paused:{paused}")
            except (FreshStartBlocked, FreshBootstrapError, MissionEngineError) as exc:
                self._stop(mission_id, str(exc))
            except BridgeError as exc:
                if isinstance(exc.__cause__, OSError):
                    raise  # Factorio went away; the service waits and resumes.
                self._stop(mission_id, str(exc))

    def _adopt(self) -> None:
        self._known = True
        for mission in self._bridge.missions():
            mission_id = mission.spec.id
            if not is_fresh_start_mission(mission_id):
                continue
            if mission.status in {MissionStatus.CANCELLED, MissionStatus.COMPLETE}:
                self._running.pop(mission_id, None)
                continue
            if (
                mission_id in self._running
                or mission_id in self._stopped
                or mission.grant is None
                or mission.status
                not in {MissionStatus.ACTIVE, MissionStatus.PAUSED_STRATEGY}
            ):
                continue
            campaign = FreshStartCampaign(
                self._bridge,
                self._progress,
                mission,
                self._sayer(int(mission.spec.owner_player)),
            )
            held = str(campaign.progress.get("stop_after", ""))
            if (held == "gather" and not campaign.progress.get("gather")) or (
                held in PHASES and campaign._done(held)
            ):
                # Stopped where the player asked, before a service restart.
                self._stopped.add(mission_id)
                continue
            self._running[mission_id] = campaign.run()
            self._tell(
                mission_id,
                "Starting on that. I'll survey on foot first. This takes a "
                "while at normal game speed."
                if held
                else "Starting the base. I'll survey on foot, mine and smelt the "
                "first plates by hand, then build steam power and a depot. This "
                "takes a while at normal game speed.",
                "begin",
            )

    def _sayer(self, owner: int) -> Callable[[str, str], None]:
        def say(text: str, key: str) -> None:
            self._bridge.say(text, player_index=owner, idempotency_key=key)

        return say

    def _stop(self, mission_id: str, reason: str) -> None:
        self._running.pop(mission_id, None)
        self._stopped.add(mission_id)
        LOGGER.warning("Fresh start %s stopped: %s", mission_id, reason)
        self._tell(
            mission_id,
            f"I had to stop starting the base: {reason}. What is built stays. "
            "Cancel the mission in the Missions tab, or fix that and restart the "
            "companion service to carry on.",
            f"stopped:{hashlib.sha256(reason.encode('utf-8')).hexdigest()[:12]}",
        )

    def _tell(self, mission_id: str, text: str, key: str) -> None:
        owner = next(
            (
                mission.spec.owner_player
                for mission in self._bridge.missions()
                if mission.spec.id == mission_id
            ),
            None,
        )
        self._bridge.say(
            text,
            player_index=owner,
            idempotency_key=f"fresh-start:{mission_id}:{key}",
        )


def _stop_request(decision: ReasonerDecision) -> tuple[str, dict[str, int]]:
    """The phase a start should stop after, and what to gather on the way."""

    target = decision.completion_target
    if target.startswith("gather:"):
        item = target.split(":", 1)[1]
        amount = int(decision.completion_amount)
        if item not in GATHERABLE or amount <= 0:
            raise MissionEngineError(f"I cannot gather {item or 'that'} by hand")
        if amount > MAX_GATHER:
            raise MissionEngineError(
                f"{amount} is more than I will mine by hand in one go; ask for "
                f"{MAX_GATHER} or fewer"
            )
        return "gather", {item: amount}
    return (target if target in STOP_PHASES else ""), {}


MAX_GATHER = 400


def owns_execution(execution: ExecutionState) -> bool:
    """Whether a fresh start drives this execution itself."""

    return (
        is_fresh_start_mission(execution.mission_id) or MISSION_PREFIX in execution.id
    )
