from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from factorio_companion.bridge import BridgeError, FactorioBridge
from factorio_companion.copilot_models import GoalSpec
from factorio_companion.models import PlayerSnapshot, Position, WorldSnapshot
from factorio_companion.procedural_planner import ProceduralPlanner, PrototypeCatalog
from factorio_companion.rcon import RconClient
from factorio_companion.tasks import StepType, TaskStatus


PRODUCTION_MOD = ROOT / "mods" / "factorio-companion_1.0.0"
TEST_HELPER_MOD = ROOT / "mods" / "factorio-companion-test-helper_1.0.0"
FRESH_TEST_MARKER_MOD = (
    ROOT / "mods" / "factorio-companion-fresh-test-marker_1.0.0"
)
FIXTURES = ROOT / "tests" / "fixtures"
INITIAL_DEPOT = {
    "assembling-machine-2": 20,
    "transport-belt": 2000,
    "underground-belt": 1000,
    "inserter": 300,
    "fast-inserter": 300,
    "long-handed-inserter": 100,
    "steel-chest": 60,
    "medium-electric-pole": 5000,
    "pumpjack": 20,
    "oil-refinery": 10,
    "chemical-plant": 10,
    "offshore-pump": 5,
    "pipe": 2000,
    "pipe-to-ground": 500,
}


def run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        cwd=ROOT,
        check=False,
        text=True,
        capture_output=True,
    )
    if check and result.returncode != 0:
        rendered = subprocess.list2cmdline(command)
        raise RuntimeError(
            f"command failed ({result.returncode}): {rendered}\n"
            f"stdout:\n{result.stdout[-8000:]}\n"
            f"stderr:\n{result.stderr[-8000:]}"
        )
    return result


class HeadlessScenario:
    def __init__(
        self,
        image: str,
        rcon_port: int,
        artifact_dir: Path,
        keep: bool,
        *,
        game_port: int | None = None,
        mod_list_name: str = "mod-list.json",
        server_settings_name: str = "server-settings.json",
        container_label: str = "60spm",
        extra_mods: tuple[Path, ...] = (),
        map_gen_settings_name: str = "",
        map_settings_name: str = "",
        map_gen_seed: int = 424242,
    ):
        self.image = image
        self.rcon_port = rcon_port
        self.artifact_dir = artifact_dir.resolve()
        self.keep = keep
        self.game_port = game_port
        self.mod_list_name = mod_list_name
        self.server_settings_name = server_settings_name
        self.extra_mods = tuple(extra_mods)
        self.map_gen_settings_name = map_gen_settings_name
        self.map_settings_name = map_settings_name
        self.map_gen_seed = int(map_gen_seed)
        self.container = (
            f"factorio-companion-{container_label}-{os.getpid()}"
        )
        self.mods = self.artifact_dir / "mods"
        self.saves = self.artifact_dir / "saves"
        self.log_chunks: list[str] = []

    def prepare(self) -> None:
        expected_parent = (ROOT / "artifacts").resolve()
        if self.artifact_dir.exists():
            if expected_parent not in self.artifact_dir.parents:
                raise RuntimeError(f"refusing to replace artifact directory outside {expected_parent}")
            shutil.rmtree(self.artifact_dir)
        self.mods.mkdir(parents=True)
        self.saves.mkdir()
        shutil.copytree(PRODUCTION_MOD, self.mods / PRODUCTION_MOD.name)
        shutil.copytree(TEST_HELPER_MOD, self.mods / TEST_HELPER_MOD.name)
        for mod in self.extra_mods:
            if not mod.is_dir():
                raise RuntimeError(f"headless mod directory is missing: {mod}")
            shutil.copytree(mod, self.mods / mod.name)
        shutil.copy2(
            FIXTURES / self.mod_list_name,
            self.mods / "mod-list.json",
        )

    def create_save(self, save_name: str = "fc-60spm") -> Path:
        save = self.saves / f"{save_name}.zip"
        command = [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{self.mods}:/factorio/mods",
            "-v",
            f"{self.saves}:/opt/factorio/saves",
        ]
        if self.map_gen_settings_name:
            command.extend(
                [
                    "-v",
                    (
                        f"{(FIXTURES / self.map_gen_settings_name).resolve()}:"
                        "/factorio/map-gen-settings.json:ro"
                    ),
                ]
            )
        if self.map_settings_name:
            command.extend(
                [
                    "-v",
                    (
                        f"{(FIXTURES / self.map_settings_name).resolve()}:"
                        "/factorio/map-settings.json:ro"
                    ),
                ]
            )
        command.extend(
            [
                "--entrypoint",
                "/opt/factorio/bin/x64/factorio",
                self.image,
                "--mod-directory",
                "/factorio/mods",
                "--create",
                f"/opt/factorio/saves/{save.name}",
                "--map-gen-seed",
                str(self.map_gen_seed),
            ]
        )
        if self.map_gen_settings_name:
            command.extend(
                [
                    "--map-gen-settings",
                    "/factorio/map-gen-settings.json",
                ]
            )
        if self.map_settings_name:
            command.extend(
                [
                    "--map-settings",
                    "/factorio/map-settings.json",
                ]
            )
        run(command)
        if not save.exists():
            raise RuntimeError(f"Factorio did not create {save}")
        return save

    def start(self, save: Path) -> None:
        run(["docker", "rm", "-f", "-v", self.container], check=False)
        command = [
            "docker",
            "run",
            "-d",
            "-i",
            "--name",
            self.container,
            "-p",
            f"{self.rcon_port}:27015",
            "-v",
            f"{self.mods}:/factorio/mods",
            "-v",
            f"{self.saves}:/opt/factorio/saves",
            "-v",
            (
                f"{(FIXTURES / self.server_settings_name).resolve()}:"
                "/factorio/server-settings.json:ro"
            ),
            "--entrypoint",
            "/opt/factorio/bin/x64/factorio",
            self.image,
            "--mod-directory",
            "/factorio/mods",
            "--start-server",
            f"/opt/factorio/saves/{save.name}",
        ]
        if self.game_port is not None:
            command[6:6] = [
                "-p",
                f"{self.game_port}:34197/udp",
            ]
        command.extend(
            [
                "--server-settings",
                "/factorio/server-settings.json",
                "--rcon-port",
                "27015",
                "--rcon-password",
                "factorio-companion-test",
            ]
        )
        run(command)
        self.wait_ready()

    def wait_ready(self, timeout: float = 90) -> None:
        deadline = time.monotonic() + timeout
        last_error = ""
        while time.monotonic() < deadline:
            bridge = self.bridge()
            try:
                bridge.ping()
                return
            except Exception as exc:
                last_error = str(exc)
                if "requires a fresh save" in last_error.lower():
                    raise RuntimeError(last_error) from exc
                time.sleep(0.5)
            finally:
                bridge.close()
        raise RuntimeError(f"Factorio RCON did not become ready: {last_error}\n{self.logs()[-4000:]}")

    def bridge(self) -> FactorioBridge:
        return FactorioBridge(
            RconClient(
                "127.0.0.1",
                self.rcon_port,
                "factorio-companion-test",
                timeout=15,
                response_idle_timeout=0.005,
            )
        )

    def remote(self, interface: str, method: str, argument: Any) -> dict[str, Any]:
        if interface != "factorio_companion_test_helper":
            raise ValueError(f"unsupported fixture interface: {interface}")
        encoded = (
            argument
            if isinstance(argument, str)
            else json.dumps(argument, separators=(",", ":"), sort_keys=True)
        )
        command = f"/fctest {method} {encoded}"
        bridge = self.bridge()
        try:
            raw = bridge.rcon.execute(command)
        finally:
            bridge.close()
        return json.loads(raw.strip())

    def save_and_reload(self, name: str) -> None:
        save = self.save(name)
        self.log_chunks.append(self.logs())
        self.stop(remove=True)
        self.start(save)

    def save(self, name: str) -> Path:
        bridge = self.bridge()
        try:
            bridge.rcon.execute(f"/save {name}")
        finally:
            bridge.close()
        save = self.saves / f"{name}.zip"
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not save.exists():
            time.sleep(0.25)
        if not save.exists():
            raise RuntimeError(f"Factorio did not create {save}")
        return save

    def logs(self) -> str:
        return run(["docker", "logs", self.container], check=False).stdout

    def stop(self, *, remove: bool = True) -> None:
        run(["docker", "stop", "-t", "10", self.container], check=False)
        if remove:
            run(["docker", "rm", "-v", self.container], check=False)

    def close(self) -> None:
        logs = "\n".join([*self.log_chunks, self.logs()])
        (self.artifact_dir / "factorio.log").write_text(logs, encoding="utf-8")
        if not self.keep:
            self.stop(remove=True)

    def assert_clean_logs(self) -> None:
        logs = "\n".join([*self.log_chunks, self.logs()])
        bad_lines = [
            line
            for line in logs.splitlines()
            if " Error " in line or "stack traceback" in line.lower()
        ]
        if bad_lines:
            raise AssertionError("Factorio log contains errors:\n" + "\n".join(bad_lines[-20:]))


def make_plan(
    bridge: FactorioBridge,
    event_id: int = 60001,
    target_item: str = "automation-science-pack",
):
    inputs = [item.to_dict() for item in bridge.inputs("player", "nauvis", 1)]
    site = bridge.site_context("nauvis", "player", {"x": 0, "y": 0}, 96)
    catalog = PrototypeCatalog.from_dict(bridge.prototype_catalog(page_size=200))
    label = (
        "logistic science"
        if target_item == "logistic-science-pack"
        else "automation science"
    )
    goal = GoalSpec(
        id=f"headless-60spm-{event_id}",
        text=f"Build a greenfield 60 SPM {label} factory.",
        title=f"60 SPM {label}",
        player_index=1,
        force="player",
        surface="nauvis",
        created_event_id=event_id,
        target_item=target_item,
        target_rate=60,
        constraints={
            "require_input_endpoints": True,
            "site_blockers": list(site.get("blockers", [])),
        },
    )
    snapshot = WorldSnapshot(
        tick=bridge.ping()["tick"],
        players=[
            PlayerSnapshot(
                1,
                "headless-fixture",
                "player",
                "nauvis",
                Position(0, 0),
            )
        ],
        input_endpoints=inputs,
        site_context=site,
    )
    return ProceduralPlanner(catalog).plan(goal, snapshot)


def drive(
    scenario: HeadlessScenario,
    task_id: str,
    timeout: float,
    exercise_restarts: bool,
) -> tuple[FactorioBridge, dict[str, bool]]:
    bridge = scenario.bridge()
    deadline = time.monotonic() + timeout
    restarted_service = False
    reloaded_save = False
    last_progress_at = 0.0
    while time.monotonic() < deadline:
        task = next(item for item in bridge.tasks() if item.id == task_id)
        if task.status == TaskStatus.COMPLETE:
            return bridge, {
                "service_restart": restarted_service,
                "save_reload": reloaded_save,
            }
        if task.status == TaskStatus.BLOCKED:
            raise RuntimeError(f"task blocked: {task.blocker or task.progress_note}")
        step = task.next_step()
        if step is None:
            raise RuntimeError("task has no next step but is not complete")

        completed_actions = sum(int(item.get("current_action", 0)) for item in task.work_packages)
        package_two = next(
            (item for item in task.work_packages if item.get("id") == "package-2"),
            {},
        )
        now = time.monotonic()
        if now - last_progress_at >= 5:
            package_progress = ", ".join(
                f"{item.get('id')}:{item.get('status')}"
                f"/{item.get('current_batch', 0)}:{item.get('current_action', 0)}"
                for item in task.work_packages
            )
            print(
                f"{task.status.value} step={task.current_step} "
                f"{package_progress} | {task.progress_note}",
                flush=True,
            )
            last_progress_at = now
        if exercise_restarts and not restarted_service and completed_actions >= 20:
            bridge.close()
            bridge = scenario.bridge()
            restarted_service = True
            continue
        if (
            exercise_restarts
            and not reloaded_save
            and int(package_two.get("current_action", 0)) >= 35
        ):
            bridge.close()
            scenario.save_and_reload("fc-60spm-mid-package")
            bridge = scenario.bridge()
            reloaded_save = True
            continue

        try:
            if step.type == StepType.EXECUTE_PACKAGES:
                for package in task.work_packages:
                    if package.get("status") != "complete":
                        bridge.work_package_step(task.id, str(package["id"]))
            else:
                bridge.worker_step(task.id, step)
        except BridgeError as exc:
            refreshed = next(item for item in bridge.tasks() if item.id == task_id)
            if refreshed.status == TaskStatus.BLOCKED:
                detail = refreshed.blocker or refreshed.progress_note or str(exc)
                raise RuntimeError(f"task blocked: {detail}") from exc
            raise
        time.sleep(0.015)
    raise TimeoutError(f"headless workflow did not complete within {timeout:g} seconds")


def depot_inventory(report: dict[str, Any]) -> dict[str, int]:
    supplies = report.get("supplies", {}).get("player", [])
    if not supplies:
        raise AssertionError("fixture report did not include the construction depot")
    total: dict[str, int] = {}
    for supply in supplies:
        for name, count in supply.get("inventory", {}).items():
            item = str(name)
            total[item] = total.get(item, 0) + int(count)
    return total


def assert_acceptance(
    scenario: HeadlessScenario,
    bridge: FactorioBridge,
    plan,
    task_id: str,
    restarts: dict[str, bool],
    *,
    require_restarts: bool = True,
) -> dict[str, Any]:
    report = scenario.remote("factorio_companion_test_helper", "report", task_id)
    if not report.get("ok"):
        raise AssertionError(report.get("error", "fixture report failed"))
    approved_hash = str(report.get("plan", {}).get("approved_revision_hash", ""))
    task_hash = str(report.get("task", {}).get("revision_hash", ""))
    if approved_hash != plan.revision_hash or task_hash != plan.revision_hash:
        raise AssertionError(
            "approval/task revision mismatch: "
            f"approved={approved_hash}, task={task_hash}, plan={plan.revision_hash}"
        )
    workers = report.get("workers", {})
    if len(workers) != 2:
        raise AssertionError(f"expected two distinct workers, got {list(workers)}")
    if report["committed_actions"] != report["planned_actions"]:
        raise AssertionError(
            f"committed {report['committed_actions']} of {report['planned_actions']} actions"
        )
    planned_builds = int(
        report.get("planned_build_actions", report["planned_actions"])
    )
    if report["built_actions"] != planned_builds:
        raise AssertionError(
            f"built {report['built_actions']} of {planned_builds} build actions"
        )
    if report["duplicate_entities"] != 0:
        raise AssertionError(f"found {report['duplicate_entities']} duplicate entities")
    committed_by_worker = report.get("committed_by_worker", {})
    if len([count for count in committed_by_worker.values() if int(count) > 0]) != 2:
        raise AssertionError(
            f"both workers must commit actions, got {committed_by_worker}"
        )

    remaining = depot_inventory(report)
    for item, initial in INITIAL_DEPOT.items():
        expected = initial - int(plan.required_items.get(item, 0))
        if remaining.get(item, 0) != expected:
            raise AssertionError(
                f"{item} accounting mismatch: expected {expected}, got {remaining.get(item, 0)}"
            )
    for worker in workers.values():
        if worker.get("inventory"):
            raise AssertionError(f"worker {worker['id']} retained construction items")

    before = {
        "committed": report["committed_actions"],
        "built": report["built_actions"],
        "duplicates": report["duplicate_entities"],
        "depot": remaining,
    }
    for package in plan.work_packages:
        result = bridge.work_package_step(task_id, package.id)
        if result.get("status") != "complete":
            raise AssertionError(f"completed package replay failed: {result}")
    replay = scenario.remote("factorio_companion_test_helper", "report", task_id)
    after = {
        "committed": replay["committed_actions"],
        "built": replay["built_actions"],
        "duplicates": replay["duplicate_entities"],
        "depot": depot_inventory(replay),
    }
    if after != before:
        raise AssertionError(f"completed package replay mutated state: {before} -> {after}")

    note = str(report["task"].get("progress_note", ""))
    if "verified" not in note:
        raise AssertionError(f"task did not report measured verification: {note}")
    if require_restarts and not all(restarts.values()):
        raise AssertionError(f"restart exercises were not reached: {restarts}")
    target_item = plan.goal.target_item
    expected_minimums = {
        target.item: target.minimum_rate_per_minute
        for target in (plan.verification.targets if plan.verification else ())
    }
    measured_rates = {
        str(item): float(rate)
        for item, rate in report.get("measured_rates", {}).items()
    }
    for item, minimum in expected_minimums.items():
        if measured_rates.get(item, 0) + 0.01 < minimum:
            raise AssertionError(
                f"{item} measured {measured_rates.get(item, 0):.2f}/min, "
                f"below {minimum:.2f}/min"
            )
    return {
        "task_id": task_id,
        "revision_hash": plan.revision_hash,
        "planned_actions": report["planned_actions"],
        "worker_ids": sorted(workers),
        "progress_note": note,
        "automation_science_produced": report["automation_science_produced"],
        "logistic_science_produced": report.get("logistic_science_produced", 0),
        "target_item": target_item,
        "measured_rates": measured_rates,
        "committed_by_worker": committed_by_worker,
        "restarts": restarts,
        "duplicate_entities": report["duplicate_entities"],
        "material_accounting": "exact",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the proven 60 SPM Nauvis vertical slice.")
    parser.add_argument("--image", default="factoriotools/factorio:2.0.77")
    parser.add_argument("--rcon-port", type=int, default=27017)
    parser.add_argument("--timeout", type=float, default=420)
    parser.add_argument("--keep-container", action="store_true")
    parser.add_argument("--skip-restarts", action="store_true")
    parser.add_argument(
        "--science",
        choices=("red", "logistic"),
        default="red",
        help="Acceptance factory to build.",
    )
    args = parser.parse_args()

    scenario = HeadlessScenario(
        args.image,
        args.rcon_port,
        ROOT / "artifacts" / f"headless-{args.science}-60spm",
        args.keep_container,
    )
    try:
        scenario.prepare()
        scenario.start(scenario.create_save())
        bridge = scenario.bridge()
        plan = make_plan(
            bridge,
            target_item=(
                "logistic-science-pack"
                if args.science == "logistic"
                else "automation-science-pack"
            ),
        )
        (scenario.artifact_dir / "plan.json").write_text(
            json.dumps(plan.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        validation = bridge.validate_plan(plan)
        if validation.get("status") != "valid":
            raise AssertionError(f"Factorio rejected generated placements: {validation}")
        bridge.stage_plan(plan)
        approval = scenario.remote(
            "factorio_companion_test_helper",
            "approve",
            plan.plan_id,
        )
        if not approval.get("ok"):
            raise AssertionError(f"synthetic fixture approval failed: {approval}")
        task_id = plan.to_task().id
        bridge, restarts = drive(
            scenario,
            task_id,
            args.timeout,
            exercise_restarts=not args.skip_restarts,
        )
        result = assert_acceptance(
            scenario,
            bridge,
            plan,
            task_id,
            restarts,
            require_restarts=not args.skip_restarts,
        )
        scenario.assert_clean_logs()
        result_path = scenario.artifact_dir / "result.json"
        result_path.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (AssertionError, BridgeError, RuntimeError, TimeoutError) as exc:
        print(f"headless 60 SPM scenario failed: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            scenario.close()
        except Exception as exc:
            print(f"could not collect headless logs: {exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
