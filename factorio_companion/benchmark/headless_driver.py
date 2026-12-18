"""Runs one benchmark task against a real headless Factorio server.

The request enters through the same ``HandleOrder`` use case and runtime loop
the shipped service uses. The only test-only steps are the ones a player would
take by hand: preparing the world and approving what the companion proposes.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from factorio_companion.bridge import FactorioBridge
from factorio_companion.config import Settings
from factorio_companion.headless import ROOT, HeadlessScenario
from factorio_companion.models import BridgeEvent, BuildIntent, WorldSnapshot
from factorio_companion.persistence.store import CompanionStateStore
from factorio_companion.ports.supervisor import PlayerOrder
from factorio_companion.reasoners import Reasoner, ReasonerDecision
from factorio_companion.service import build_runtime

from .model import BenchmarkTask, ModPack, TaskTranscript
from .worlds import expand_setup

HELPER = "factorio_companion_test_helper"
COMPANION_MODS = ("factorio-companion", "factorio-companion-test-helper")
# A fresh world is an ordinary generated map: the marker mod stops the test
# helper from laying its concrete site, depot and input chests.
FRESH_MARKER_MOD = ROOT / "mods" / "factorio-companion-fresh-test-marker_2.0.0"
FRESH_MARKER = "factorio-companion-fresh-test-marker"
FRESH_MAP_GEN_SETTINGS = "map-gen-settings-fresh.json"
BUNDLED_EXPANSION_MODS = ("elevated-rails", "quality", "space-age", "recycler")
ORDER_ID = 900_001
PENDING_MISSION = frozenset({"drafted", "awaiting_approval"})
TERMINAL_MISSION = frozenset({"complete", "blocked", "cancelled"})
TERMINAL_EXECUTION = frozenset({"complete", "blocked", "cancelled"})

ReasonerFactory = Callable[[FactorioBridge, CompanionStateStore, Settings], Reasoner]


class RecordingBridge:
    """Bridge proxy that keeps every message the companion sends a player."""

    def __init__(self, bridge: FactorioBridge) -> None:
        self._bridge = bridge
        self.messages: list[str] = []

    def say(self, message: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.messages.append(str(message))
        return self._bridge.say(message, *args, **kwargs)

    def request(
        self,
        operation: str,
        payload: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        if operation == "say" and payload:
            self.messages.append(str(payload.get("message", "")))
        return self._bridge.request(operation, payload, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._bridge, name)


class RecordingReasoner:
    """Reasoner proxy that keeps each typed decision for outcome scoring."""

    def __init__(self, reasoner: Reasoner) -> None:
        self._reasoner = reasoner
        self.decisions: list[dict[str, Any]] = []

    def decide(
        self,
        event: BridgeEvent,
        snapshot: WorldSnapshot,
        active_executions: list[Any],
    ) -> ReasonerDecision:
        decision = self._reasoner.decide(event, snapshot, active_executions)
        self.decisions.append(decision_record(decision))
        return decision

    def interpret_order(
        self, event: BridgeEvent, snapshot: WorldSnapshot
    ) -> BuildIntent:
        return self._reasoner.interpret_order(event, snapshot)


def decision_record(decision: Any) -> dict[str, Any]:
    names = (
        "intent",
        "reply",
        "skill",
        "title",
        "goal",
        "target_item",
        "target_rate",
        "mission_kind",
        "missing_capability",
        "question",
    )
    record = {
        name: getattr(decision, name)
        for name in names
        if getattr(decision, name, "") not in ("", 0, 0.0, None)
    }
    record.setdefault("intent", "")
    return record


def find_pack_archives(
    pack: ModPack, mods_root: Path
) -> tuple[tuple[Path, ...], tuple[str, ...]]:
    """Return the mod archives for a pack and the names that are missing."""

    if pack.bundled:
        return (), ()
    directory = mods_root / pack.directory
    archives = tuple(sorted(directory.glob("*.zip"))) if directory.is_dir() else ()
    present = {mod_name(path) for path in archives}
    missing = tuple(name for name in pack.mods if name not in present)
    return archives, missing


def mod_name(archive: Path) -> str:
    match = re.match(r"^(.*)_\d+\.\d+\.\d+$", archive.stem)
    return match.group(1) if match else archive.stem


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


class HeadlessDriver:
    def __init__(
        self,
        *,
        image: str = "factoriotools/factorio:2.1.25",
        rcon_port: int = 27060,
        packs: dict[str, ModPack],
        artifact_root: Path | None = None,
        mods_root: Path | None = None,
        settings: Settings | None = None,
        reasoner_factory: ReasonerFactory | None = None,
        keep_containers: bool = False,
        stall_seconds: float = 45.0,
        log: Callable[[str], None] = lambda _message: None,
    ) -> None:
        self.image = image
        self.rcon_port = rcon_port
        self.packs = packs
        self.artifact_root = artifact_root or ROOT / "artifacts" / "benchmark"
        self.mods_root = mods_root or ROOT / "benchmarks" / "mods"
        self.settings = settings or Settings.from_env()
        self.reasoner_factory = reasoner_factory
        self.keep_containers = keep_containers
        self.stall_seconds = stall_seconds
        self.log = log

    @property
    def reasoner_name(self) -> str:
        return self.settings.reasoner or "rule_based"

    def run(self, task: BenchmarkTask) -> TaskTranscript:
        transcript = TaskTranscript(task.id)
        started = time.monotonic()
        pack = self.packs[task.pack]
        archives, missing = find_pack_archives(pack, self.mods_root)
        if missing:
            transcript.skipped = (
                f"mod pack {pack.id} is not installed: missing {', '.join(missing)} "
                f"in {self.mods_root / pack.directory}"
            )
            return transcript
        scenario = HeadlessScenario(
            self.image,
            self.rcon_port,
            self.artifact_root / slug(task.id),
            self.keep_containers,
            container_label=f"bench-{slug(task.id)}"[:48],
            **({"map_gen_seed": task.map_seed} if task.map_seed else {}),
            **(
                {
                    "extra_mods": (FRESH_MARKER_MOD,),
                    "map_gen_settings_name": FRESH_MAP_GEN_SETTINGS,
                }
                if task.world == "fresh"
                else {}
            ),
        )
        try:
            self._prepare(scenario, pack, archives, fresh=task.world == "fresh")
            scenario.start(scenario.create_save())
            self._run_task(scenario, task, transcript)
        except Exception as exc:  # the benchmark records every failure
            transcript.error = f"{type(exc).__name__}: {exc}"[:2000]
        finally:
            transcript.wall_seconds = time.monotonic() - started
            try:
                scenario.write_json("transcript.json", transcript.to_dict())
                scenario.close()
            except Exception as exc:
                self.log(f"{task.id}: could not collect logs: {exc}")
        return transcript

    def _prepare(
        self,
        scenario: HeadlessScenario,
        pack: ModPack,
        archives: tuple[Path, ...],
        *,
        fresh: bool = False,
    ) -> None:
        scenario.prepare()
        enabled = list(pack.mods)
        for archive in archives:
            shutil.copy2(archive, scenario.mods / archive.name)
            if mod_name(archive) not in enabled:
                enabled.append(mod_name(archive))
        names = ["base", *enabled, *COMPANION_MODS]
        if fresh:
            names.append(FRESH_MARKER)
        mod_list = {
            "mods": [{"name": name, "enabled": True} for name in dict.fromkeys(names)]
        }
        if fresh:
            # Factorio enables every bundled mod the list does not name. A
            # fresh world is the game the pack says it is, so the expansion
            # mods a pack leaves out are switched off.
            mod_list["mods"].extend(
                {"name": name, "enabled": False}
                for name in BUNDLED_EXPANSION_MODS
                if name not in names
            )
        (scenario.mods / "mod-list.json").write_text(
            json.dumps(mod_list, indent=2), encoding="utf-8"
        )

    def _run_task(
        self,
        scenario: HeadlessScenario,
        task: BenchmarkTask,
        transcript: TaskTranscript,
    ) -> None:
        if task.world == "fresh":
            # The fixture site sets the game speed; a fresh world has no
            # fixture, so the helper's watch mode sets it instead.
            watching = scenario.remote(HELPER, "watch", {"speed": 64})
            if not watching.get("ok"):
                raise RuntimeError(f"could not set the game speed: {watching}")
        for step in expand_setup(task.setup):
            result = scenario.remote(HELPER, "mutate", step)
            if not result.get("ok"):
                raise RuntimeError(
                    f"world setup {step.get('action')} failed: {result.get('error')}"
                )
        probe_spec = self._probe_spec(task)
        transcript.probe_before = self._probe(scenario, probe_spec)

        state_dir = Path(tempfile.mkdtemp(prefix="fc-benchmark-"))
        store = CompanionStateStore(str(state_dir / "state.db"))
        raw_bridge = scenario.bridge()
        bridge = RecordingBridge(raw_bridge)
        settings = replace(
            self.settings, reconciliation_seconds=0.25, actions_per_step=32
        )
        recorders: list[RecordingReasoner] = []
        supervisor_records: list[dict[str, Any]] = []

        def record(reasoner: Reasoner) -> Reasoner:
            recorders.append(RecordingReasoner(reasoner))
            return recorders[-1]

        orders, runtime = build_runtime(
            bridge,  # type: ignore[arg-type]
            store,
            settings,
            reasoner=(
                self.reasoner_factory(bridge, store, settings)  # type: ignore[arg-type]
                if self.reasoner_factory is not None
                else None
            ),
            wrap_reasoner=record,
        )
        earlier_ids: set[str] = set()
        try:
            for number, earlier in enumerate(task.before, start=1):
                orders.execute(
                    PlayerOrder(
                        text=earlier,
                        player_index=1,
                        force="player",
                        surface="nauvis",
                        order_id=ORDER_ID + 1000 + number,
                        player_name="benchmark-player",
                        position_x=task.standing_at[0],
                        position_y=task.standing_at[1],
                    )
                )
                # A long wait inside an earlier request, such as research, is
                # not a stall: only its end or the timeout moves on.
                self._drive(
                    scenario, bridge, runtime, task, transcript, stall_seconds=600.0
                )
                if transcript.timed_out:
                    raise RuntimeError(f"earlier request timed out: {earlier}")
                self.log(f"{task.id}: finished earlier request: {earlier}")
            if task.before:
                # Only the scored request is scored: forget what the earlier
                # ones said, decided and built.
                bridge.messages.clear()
                for recorder in recorders:
                    recorder.decisions.clear()
                earlier_ids.update(m.spec.id for m in bridge.missions())
                earlier_ids.update(e.id for e in bridge.executions())
                earlier_ids.update(
                    str(plan.get("id") or plan.get("plan_id") or "")
                    for plan in bridge.plans()
                )
                transcript.probe_before = self._probe(scenario, probe_spec)
            result = orders.execute(
                PlayerOrder(
                    text=task.request,
                    player_index=1,
                    force="player",
                    surface="nauvis",
                    order_id=ORDER_ID,
                    player_name="benchmark-player",
                    position_x=task.standing_at[0],
                    position_y=task.standing_at[1],
                )
            )
            if result.reply and result.reply not in bridge.messages:
                bridge.messages.append(result.reply)
            if result.outcome == "refusal":
                supervisor_records.append(
                    {
                        "intent": "refuse",
                        "reply": result.reply,
                        "missing_capability": result.missing_capability,
                        "source": "supervisor",
                    }
                )
            self._drive(scenario, bridge, runtime, task, transcript)
        finally:
            transcript.replies = [value for value in bridge.messages if value]
            transcript.decisions = [*recorders[0].decisions, *supervisor_records]
            self._collect_state(bridge, transcript)
            transcript.missions = [
                value for value in transcript.missions if value["id"] not in earlier_ids
            ]
            transcript.executions = [
                value
                for value in transcript.executions
                if value["id"] not in earlier_ids
            ]
            transcript.plans = [
                value for value in transcript.plans if value["id"] not in earlier_ids
            ]
            self._collect_usage(store, transcript)
            try:
                transcript.probe_after = self._probe(scenario, probe_spec)
                self._measure(scenario, task, transcript, probe_spec)
            finally:
                store.close()
                raw_bridge.close()
                shutil.rmtree(state_dir, ignore_errors=True)

    def _drive(
        self,
        scenario: HeadlessScenario,
        bridge: RecordingBridge,
        runtime: Any,
        task: BenchmarkTask,
        transcript: TaskTranscript,
        *,
        stall_seconds: float | None = None,
    ) -> None:
        stall_after = self.stall_seconds if stall_seconds is None else stall_seconds
        deadline = time.monotonic() + task.timeout_seconds
        last_signature = ""
        last_change = time.monotonic()
        last_log = 0.0
        while True:
            missions = bridge.missions()
            executions = bridge.executions()
            if task.approvals == "auto":
                self._approve(scenario, bridge, missions)
            runtime.run_once()
            missions = bridge.missions()
            executions = bridge.executions()
            if not missions and not executions:
                return
            mission_done = all(
                value.status.value in TERMINAL_MISSION for value in missions
            )
            execution_done = all(
                value.phase.value in TERMINAL_EXECUTION for value in executions
            )
            if mission_done and execution_done:
                return
            signature = json.dumps(
                [
                    [
                        (m.spec.id, m.status.value, m.current_stage_id, m.blocker)
                        for m in missions
                    ],
                    [
                        (
                            e.id,
                            e.phase.value,
                            e.progress_note,
                            sum(len(p.completed_action_ids) for p in e.packages),
                        )
                        for e in executions
                    ],
                    [str(plan.get("status", "")) for plan in bridge.plans()],
                ],
                sort_keys=True,
                default=str,
            )
            now = time.monotonic()
            if signature != last_signature:
                last_signature = signature
                last_change = now
            if now - last_log > 15:
                last_log = now
                self.log(
                    f"{task.id}: missions "
                    f"{[m.status.value for m in missions]} executions "
                    f"{[e.phase.value for e in executions]}"
                )
            if now - last_change > stall_after:
                return
            if now > deadline:
                transcript.timed_out = True
                return
            time.sleep(0.02)

    def _approve(
        self,
        scenario: HeadlessScenario,
        bridge: RecordingBridge,
        missions: list[Any],
    ) -> None:
        for mission in missions:
            if mission.status.value in PENDING_MISSION:
                scenario.remote(HELPER, "approve_mission", mission.spec.id)
        for plan in bridge.plans():
            if str(plan.get("status", "")) == "pending_approval":
                plan_id = str(plan.get("id") or plan.get("plan_id") or "")
                if plan_id:
                    scenario.remote(HELPER, "approve", plan_id)

    def _collect_state(
        self, bridge: RecordingBridge, transcript: TaskTranscript
    ) -> None:
        try:
            transcript.missions = [
                {
                    "id": mission.spec.id,
                    "status": (
                        "completed"
                        if mission.status.value == "complete"
                        else mission.status.value
                    ),
                    "current_stage_id": mission.current_stage_id,
                    "blocker": mission.blocker,
                    "stages": [
                        {
                            "id": stage.id,
                            "kind": stage.kind,
                            "status": str(getattr(stage.status, "value", stage.status)),
                        }
                        for stage in mission.stages
                    ],
                }
                for mission in bridge.missions()
            ]
            transcript.executions = [
                {
                    "id": execution.id,
                    "mission_id": execution.mission_id,
                    "phase": execution.phase.value,
                    "blocker": execution.blocker,
                    "progress_note": execution.progress_note,
                    "verified": "verified" in execution.progress_note.lower(),
                    "planned_actions": sum(
                        len(package.action_ids) for package in execution.packages
                    ),
                    "committed_actions": sum(
                        len(package.completed_action_ids)
                        for package in execution.packages
                    ),
                    "measured_rates": dict(execution.measured_rates),
                }
                for execution in bridge.executions()
            ]
            transcript.plans = [
                {
                    "id": str(plan.get("id") or plan.get("plan_id") or ""),
                    "status": str(plan.get("status", "")),
                }
                for plan in bridge.plans()
            ]
        except Exception as exc:
            if not transcript.error:
                transcript.error = f"could not read final state: {exc}"

    @staticmethod
    def _collect_usage(store: CompanionStateStore, transcript: TaskTranscript) -> None:
        try:
            rows = store.connection.execute(
                "SELECT response_json, error FROM model_traces"
            ).fetchall()
            transcript.model_calls = len(rows)
            for row in rows:
                # A failed model call is answered by the rule-based fallback,
                # which must not be scored as the model's work.
                if row[1] and not transcript.error:
                    transcript.error = f"model call failed: {row[1]}"[:600]
                usage = (json.loads(row[0] or "{}") or {}).get("usage") or {}
                transcript.input_tokens += int(usage.get("input_tokens", 0))
                transcript.output_tokens += int(usage.get("output_tokens", 0))
            transcript.tool_calls = int(
                store.connection.execute("SELECT COUNT(*) FROM tool_traces").fetchone()[
                    0
                ]
            )
        except Exception:
            return

    @staticmethod
    def _probe_spec(task: BenchmarkTask) -> dict[str, Any]:
        items: list[str] = []
        technologies: list[str] = []
        stock: list[str] = []
        for check in task.checks:
            if check.kind == "production_rate":
                items.append(str(check.params.get("item", "")))
            elif check.kind == "researched":
                raw = check.params.get("technologies", [])
                technologies.extend([raw] if isinstance(raw, str) else raw)
            elif check.kind == "item_stock":
                stock.append(str(check.params.get("item", "")))
        return {
            "surface": "nauvis",
            "force": "player",
            "items": sorted(set(filter(None, items))),
            "technologies": sorted(set(filter(None, technologies))),
            "stock": sorted(set(filter(None, stock))),
        }

    @staticmethod
    def _probe(scenario: HeadlessScenario, spec: dict[str, Any]) -> dict[str, Any]:
        result = scenario.remote(HELPER, "probe", spec)
        if not result.get("ok"):
            raise RuntimeError(f"world probe failed: {result.get('error')}")
        return result

    def _measure(
        self,
        scenario: HeadlessScenario,
        task: BenchmarkTask,
        transcript: TaskTranscript,
        spec: dict[str, Any],
    ) -> None:
        for execution in transcript.executions:
            for item, rate in dict(execution.get("measured_rates") or {}).items():
                transcript.rates_per_minute[str(item)] = max(
                    float(rate), transcript.rates_per_minute.get(str(item), 0.0)
                )
        if not spec["items"] or task.measure_seconds <= 0:
            return
        if not any(e.get("phase") == "complete" for e in transcript.executions):
            return
        first = transcript.probe_after
        target_tick = int(first["tick"]) + int(task.measure_seconds * 60)
        deadline = time.monotonic() + 120
        second = first
        while time.monotonic() < deadline:
            time.sleep(0.5)
            second = self._probe(scenario, spec)
            if int(second["tick"]) >= target_tick:
                break
        minutes = (int(second["tick"]) - int(first["tick"])) / 3600
        if minutes <= 0:
            return
        for item in spec["items"]:
            produced = float(second["produced"].get(item, 0)) - float(
                first["produced"].get(item, 0)
            )
            transcript.rates_per_minute[item] = max(
                produced / minutes, transcript.rates_per_minute.get(item, 0.0)
            )
        transcript.probe_after = second
