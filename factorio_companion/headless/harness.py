from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from factorio_companion.bridge import FactorioBridge
from factorio_companion.rcon import RconClient

ROOT = Path(__file__).resolve().parents[2]
PRODUCTION_MOD = ROOT / "mods" / "factorio-companion_2.0.0"
TEST_HELPER_MOD = ROOT / "mods" / "factorio-companion-test-helper_2.0.0"
FIXTURES = ROOT / "tests" / "fixtures"


def _json_default(value: object) -> object:
    """Serialize frozen domain mappings that plain ``json`` cannot encode."""
    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def run_command(
    command: list[str],
    *,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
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
    """Owns one isolated Factorio container, save set, and artifact directory."""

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
        container_label: str = "acceptance",
        extra_mods: tuple[Path, ...] = (),
        map_gen_settings_name: str = "",
        map_settings_name: str = "",
        map_gen_seed: int = 424242,
    ) -> None:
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
        self.container = f"factorio-companion-{container_label}-{os.getpid()}"
        self.mods = self.artifact_dir / "mods"
        self.saves = self.artifact_dir / "saves"
        self.log_chunks: list[str] = []

    def prepare(self) -> None:
        expected_parent = (ROOT / "artifacts").resolve()
        if self.artifact_dir.exists():
            if expected_parent not in self.artifact_dir.parents:
                raise RuntimeError(
                    "refusing to replace artifact directory outside "
                    f"{expected_parent}"
                )
            shutil.rmtree(self.artifact_dir)
        self.mods.mkdir(parents=True)
        self.saves.mkdir()
        shutil.copytree(PRODUCTION_MOD, self.mods / PRODUCTION_MOD.name)
        shutil.copytree(TEST_HELPER_MOD, self.mods / TEST_HELPER_MOD.name)
        for mod in self.extra_mods:
            if not mod.is_dir():
                raise RuntimeError(f"headless mod directory is missing: {mod}")
            shutil.copytree(mod, self.mods / mod.name)
        shutil.copy2(FIXTURES / self.mod_list_name, self.mods / "mod-list.json")

    def create_save(self, save_name: str = "fc-acceptance") -> Path:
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
                    f"{(FIXTURES / self.map_gen_settings_name).resolve()}:"
                    "/factorio/map-gen-settings.json:ro",
                ]
            )
        if self.map_settings_name:
            command.extend(
                [
                    "-v",
                    f"{(FIXTURES / self.map_settings_name).resolve()}:"
                    "/factorio/map-settings.json:ro",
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
            command.extend(["--map-gen-settings", "/factorio/map-gen-settings.json"])
        if self.map_settings_name:
            command.extend(["--map-settings", "/factorio/map-settings.json"])
        run_command(command)
        if not save.exists():
            raise RuntimeError(f"Factorio did not create {save}")
        return save

    def start(self, save: Path) -> None:
        run_command(["docker", "rm", "-f", "-v", self.container], check=False)
        command = [
            "docker",
            "run",
            "-d",
            "-i",
            "--name",
            self.container,
            "-p",
            f"127.0.0.1:{self.rcon_port}:27015",
            "-v",
            f"{self.mods}:/factorio/mods",
            "-v",
            f"{self.saves}:/opt/factorio/saves",
            "-v",
            f"{(FIXTURES / self.server_settings_name).resolve()}:"
            "/factorio/server-settings.json:ro",
            "--entrypoint",
            "/opt/factorio/bin/x64/factorio",
            self.image,
            "--mod-directory",
            "/factorio/mods",
            "--start-server",
            f"/opt/factorio/saves/{save.name}",
        ]
        if self.game_port is not None:
            command[6:6] = ["-p", f"127.0.0.1:{self.game_port}:34197/udp"]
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
        run_command(command)
        self.wait_ready()

    def wait_ready(self, timeout: float = 90) -> None:
        deadline = time.monotonic() + timeout
        last_error = ""
        while time.monotonic() < deadline:
            bridge = self.bridge()
            try:
                bridge.ping()
                raw_fixture = bridge.rcon.execute("/fctest fixture {}")
                fixture = json.loads(raw_fixture.strip())
                self._register_source_contract(fixture, bridge)
                return
            except Exception as exc:
                last_error = str(exc)
                if "requires a fresh save" in last_error.lower():
                    raise RuntimeError(last_error) from exc
                time.sleep(0.5)
            finally:
                bridge.close()
        raise RuntimeError(
            "Factorio RCON did not become ready: "
            f"{last_error}\n{self.logs()[-4000:]}"
        )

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
            else json.dumps(
                argument,
                separators=(",", ":"),
                sort_keys=True,
                default=_json_default,
            )
        )
        bridge = self.bridge()
        try:
            raw = bridge.rcon.execute(f"/fctest {method} {encoded}")
            result = json.loads(raw.strip())
            self._register_source_contract(result, bridge)
        finally:
            bridge.close()
        return result

    @staticmethod
    def _register_source_contract(
        result: dict[str, Any],
        bridge: FactorioBridge,
    ) -> None:
        registration = result.get("source_registration")
        if not isinstance(registration, dict) or not any(
            registration.get(name)
            for name in ("supplies", "inputs", "fluid_inputs")
        ):
            return
        registered = bridge.register_sources(registration)
        result["source_registration_result"] = registered
        if result.get("endpoint") is not None:
            endpoints = registered.get("input_endpoints") or registered.get(
                "fluid_endpoints"
            )
            if endpoints:
                result["endpoint"] = endpoints[0]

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
        return run_command(
            ["docker", "logs", self.container],
            check=False,
        ).stdout

    def stop(self, *, remove: bool = True) -> None:
        run_command(
            ["docker", "stop", "-t", "10", self.container],
            check=False,
        )
        if remove:
            run_command(["docker", "rm", "-v", self.container], check=False)

    def close(self) -> None:
        logs = "\n".join([*self.log_chunks, self.logs()])
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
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
            raise AssertionError(
                "Factorio log contains errors:\n" + "\n".join(bad_lines[-20:])
            )

    def write_json(self, name: str, value: object) -> Path:
        path = self.artifact_dir / name
        path.write_text(
            json.dumps(value, indent=2, sort_keys=True, default=_json_default),
            encoding="utf-8",
        )
        return path

    def capture_failure(
        self,
        error: BaseException,
        *,
        stage: str,
        command: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        capture_errors: list[str] = []
        failure_save = ""
        try:
            failure_save = self.save("failure").name
        except Exception as exc:
            capture_errors.append(f"save: {exc}")

        bridge: FactorioBridge | None = None
        try:
            bridge = self.bridge()
            self.write_json("execution-state.json", bridge.work_queue())
        except Exception as exc:
            capture_errors.append(f"executions: {exc}")
        finally:
            if bridge is not None:
                bridge.close()

        bridge = None
        try:
            bridge = self.bridge()
            self.write_json("factorio-plans.json", bridge.plans())
        except Exception as exc:
            capture_errors.append(f"plans: {exc}")
        finally:
            if bridge is not None:
                bridge.close()

        failure: dict[str, Any] = {
            "status": "failed",
            "failed_at": datetime.now().astimezone().isoformat(),
            "stage": stage,
            "command": command,
            "error": str(error),
            "failure_save": failure_save,
            "capture_errors": capture_errors,
        }
        if details:
            failure.update(details)
        self.write_json("failure.json", failure)
        return failure
