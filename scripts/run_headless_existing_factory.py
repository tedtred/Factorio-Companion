"""Acceptance run for working inside a factory that already exists.

The companion is added to a save that was created and played without it. The
run then checks the factory model, automatic source discovery, and the
upgrade, repair, and remove verbs end to end with a real worker.

Unlike the Docker-based acceptance scripts, this one drives a Factorio headless
binary directly, so it also runs where no Docker daemon is available:

    python scripts/run_headless_existing_factory.py \
        --factorio-binary /opt/factorio/bin/x64/factorio
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from factorio_companion.adapters.site_work import SiteWorkStager
from factorio_companion.bridge import FactorioBridge
from factorio_companion.domain.execution import ExecutionPhase
from factorio_companion.headless.execution import (
    advance_execution,
    load_execution,
)
from factorio_companion.ports.supervisor import PlayerOrder
from factorio_companion.rcon import RconClient

MODS = ROOT / "mods"
PRODUCTION_MOD = MODS / "factorio-companion_2.0.0"
TEST_HELPER_MOD = MODS / "factorio-companion-test-helper_2.0.0"
# The marker stops the helper from generating its synthetic fixture world, so
# the helper only contributes the synthetic approval hook.
MARKER_MOD = MODS / "factorio-companion-fresh-test-marker_2.0.0"
PASSWORD = "factorio-companion-test"
CENTER = {"x": 26.0, "y": 25.0}

# Built by plain console Lua while the companion mod is not installed.
EXISTING_FACTORY = """
local s = game.surfaces.nauvis
local f = game.forces.player
s.request_to_generate_chunks({0, 0}, 3)
s.force_generate_chunk_requests()
local area = {{4, 8}, {48, 44}}
for _, e in pairs(s.find_entities_filtered({area = area})) do
  if e.valid and e.type ~= "character" then e.destroy() end
end
local tiles = {}
for x = 4, 48 do for y = 8, 44 do
  table.insert(tiles, {name = "grass-1", position = {x, y}})
end end
s.set_tiles(tiles)
local function make(name, x, y, direction)
  return s.create_entity({
    name = name, position = {x, y}, direction = direction, force = f
  })
end
local out = {}
for i = 0, 11 do
  local belt = make("transport-belt", 20.5 + i, 20.5, defines.direction.east)
  belt.get_transport_line(1).insert_at_back({name = "iron-plate", count = 1})
end
local furnace = make("stone-furnace", 22, 25)
furnace.insert({name = "coal", count = 20})
furnace.insert({name = "iron-ore", count = 50})
local fed = make("iron-chest", 24.5, 25.5)
fed.insert({name = "iron-plate", count = 200})
for _, direction in ipairs({
  defines.direction.north, defines.direction.east,
  defines.direction.south, defines.direction.west
}) do
  local inserter = make("burner-inserter", 23.5, 25.5, direction)
  inserter.insert({name = "coal", count = 5})
  local drop = inserter.drop_position
  if math.abs(drop.x - 24.5) < 0.75 and math.abs(drop.y - 25.5) < 0.75 then
    break
  end
  inserter.destroy()
end
local stock = make("wooden-chest", 28.5, 25.5)
stock.insert({name = "copper-plate", count = 400})
local tank = make("storage-tank", 34.5, 26.5)
tank.insert_fluid({name = "water", amount = 5000})
for i = 0, 4 do
  local wall = make("stone-wall", 20.5 + i, 30.5)
  wall.health = 100
end
make("small-electric-pole", 18.5, 22.5)
local depot = make("steel-chest", 15.5, 20.5)
depot.insert({name = "fast-transport-belt", count = 20})
depot.insert({name = "repair-pack", count = 5})
rcon.print(helpers.table_to_json({
  depot = depot.unit_number, fed = fed.unit_number, stock = stock.unit_number,
  tick = game.tick
}))
"""


class DirectScenario:
    """Runs a Factorio headless binary without a container."""

    def __init__(self, binary: Path, artifact_dir: Path, rcon_port: int) -> None:
        self.binary = binary
        self.artifact_dir = artifact_dir.resolve()
        self.rcon_port = rcon_port
        self.mods = self.artifact_dir / "mods"
        self.save = self.artifact_dir / "saves" / "existing.zip"
        self.process: subprocess.Popen[str] | None = None
        self.log = self.artifact_dir / "factorio.log"

    def prepare(self) -> None:
        if self.artifact_dir.exists():
            shutil.rmtree(self.artifact_dir)
        self.mods.mkdir(parents=True)
        self.save.parent.mkdir()
        version = subprocess.run(
            [str(self.binary), "--version"],
            check=True,
            text=True,
            capture_output=True,
        ).stdout
        match = re.search(r"Version:\s*(\d+)\.(\d+)", version)
        if match is None:
            raise RuntimeError(f"cannot read Factorio version: {version[:200]}")
        game_version = f"{match.group(1)}.{match.group(2)}"
        for mod in (PRODUCTION_MOD, TEST_HELPER_MOD, MARKER_MOD):
            target = self.mods / mod.name
            shutil.copytree(mod, target)
            info_path = target / "info.json"
            info = json.loads(info_path.read_text(encoding="utf-8"))
            # Only the scratch copy is retargeted to the installed game.
            info["factorio_version"] = game_version
            info["dependencies"] = [
                re.sub(r"base >= [0-9.]+", f"base >= {game_version}", str(value))
                for value in info.get("dependencies", [])
            ]
            info_path.write_text(json.dumps(info), encoding="utf-8")
        (self.artifact_dir / "config.ini").write_text(
            "[path]\n"
            f"read-data={self.binary.parents[2] / 'data'}\n"
            f"write-data={self.artifact_dir / 'write'}\n",
            encoding="utf-8",
        )
        settings = json.loads(
            (ROOT / "tests" / "fixtures" / "server-settings.json").read_text(
                encoding="utf-8"
            )
        )
        (self.artifact_dir / "server-settings.json").write_text(
            json.dumps(settings),
            encoding="utf-8",
        )

    def enable_companion(self, enabled: bool) -> None:
        names = (
            "factorio-companion",
            "factorio-companion-test-helper",
            "factorio-companion-fresh-test-marker",
        )
        mods = [{"name": "base", "enabled": True}]
        mods.extend(
            {"name": name, "enabled": False}
            for name in ("elevated-rails", "quality", "space-age", "recycler")
        )
        mods.extend({"name": name, "enabled": enabled} for name in names)
        (self.mods / "mod-list.json").write_text(
            json.dumps({"mods": mods}),
            encoding="utf-8",
        )

    def _base_command(self) -> list[str]:
        return [
            str(self.binary),
            "--config",
            str(self.artifact_dir / "config.ini"),
            "--mod-directory",
            str(self.mods),
        ]

    def create_save(self) -> None:
        result = subprocess.run(
            [*self._base_command(), "--create", str(self.save)],
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode != 0 or not self.save.exists():
            raise RuntimeError(f"save creation failed:\n{result.stdout[-4000:]}")

    def start(self) -> None:
        with self.log.open("a", encoding="utf-8") as log:
            self.process = subprocess.Popen(
                [
                    *self._base_command(),
                    "--start-server",
                    str(self.save),
                    "--server-settings",
                    str(self.artifact_dir / "server-settings.json"),
                    "--rcon-port",
                    str(self.rcon_port),
                    "--rcon-password",
                    PASSWORD,
                ],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                text=True,
            )
        deadline = time.monotonic() + 120
        last_error = ""
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(
                    "Factorio exited during startup:\n" + self.logs()[-6000:]
                )
            try:
                client = self.rcon()
                client.execute("/sc rcon.print(game.tick)")
                client.close()
                return
            except Exception as exc:
                last_error = str(exc)
                time.sleep(0.5)
        raise RuntimeError(f"RCON did not become ready: {last_error}")

    def rcon(self) -> RconClient:
        return RconClient(
            "127.0.0.1",
            self.rcon_port,
            PASSWORD,
            timeout=15,
            response_idle_timeout=0.005,
        )

    def bridge(self) -> FactorioBridge:
        return FactorioBridge(self.rcon())

    def lua(self, source: str) -> str:
        client = self.rcon()
        try:
            return client.execute("/sc " + " ".join(source.split())).strip()
        finally:
            client.close()

    def save_and_stop(self) -> None:
        client = self.rcon()
        try:
            client.execute("/server-save")
        finally:
            client.close()
        time.sleep(2)
        self.stop()

    def stop(self) -> None:
        if self.process is None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.process = None

    def logs(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def approve_and_run(
    scenario: DirectScenario,
    bridge: FactorioBridge,
    plan_id: str,
    timeout: float,
) -> str:
    approval = json.loads(
        scenario.lua(
            "rcon.print(helpers.table_to_json(remote.call("
            f'"factorio_companion", "test_approve", "{plan_id}")))'
        )
    )
    expect(bool(approval.get("ok")), f"approval failed: {approval}")
    execution_id = next(
        str(plan["execution_id"]) for plan in bridge.plans() if plan["id"] == plan_id
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        execution = load_execution(bridge, execution_id)
        if execution.phase == ExecutionPhase.COMPLETE:
            return execution.progress_note
        if execution.phase in {ExecutionPhase.BLOCKED, ExecutionPhase.CANCELLED}:
            raise RuntimeError(
                f"{plan_id} {execution.phase.value}: "
                f"{execution.blocker or execution.progress_note}"
            )
        advance_execution(bridge, execution)
        time.sleep(0.02)
    raise TimeoutError(f"{plan_id} did not complete within {timeout:g}s")


def count(scenario: DirectScenario, name: str) -> int:
    return int(
        scenario.lua(
            "rcon.print(game.surfaces.nauvis.count_entities_filtered({"
            f'name = "{name}", force = "player"'
            "}))"
        )
    )


def staged_plan_id(reply: str) -> str:
    match = re.search(r"/fc approve (\S+?)\.?$", reply)
    if match is None:
        raise AssertionError(f"no plan was staged: {reply}")
    return match.group(1)


def order(order_id: int, text: str) -> PlayerOrder:
    return PlayerOrder(
        text=text,
        player_index=1,
        force="player",
        surface="nauvis",
        order_id=order_id,
        position_x=CENTER["x"],
        position_y=CENTER["y"],
    )


def run(scenario: DirectScenario, timeout: float) -> dict[str, Any]:
    report: dict[str, Any] = {}
    scenario.prepare()

    # Phase 1: a save created and built up without the companion.
    scenario.enable_companion(False)
    scenario.create_save()
    scenario.start()
    fixture = json.loads(scenario.lua(EXISTING_FACTORY))
    time.sleep(3)
    scenario.save_and_stop()

    # Phase 2: the companion joins the existing save.
    scenario.enable_companion(True)
    scenario.start()
    bridge = scenario.bridge()
    tick = int(scenario.lua("rcon.print(game.tick)"))
    expect(tick > fixture["tick"], "the save must already be in progress")
    ping = bridge.ping()
    expect(bool(ping.get("ok")), f"companion is inert in an existing save: {ping}")
    report["existing_save_tick"] = tick

    registered = bridge.register_sources(
        {
            "surface": "nauvis",
            "force": "player",
            "supplies": [{"unit_number": fixture["depot"]}],
        }
    )
    expect(bool(registered.get("ok")), f"depot registration failed: {registered}")

    model = bridge.factory_model("nauvis", "player", CENTER, 32)
    expect(model.entity_counts.get("transport-belt") == 12, "belts not modelled")
    expect(model.damaged_count == 5, f"damaged count {model.damaged_count}")
    expect("transport-belt" in model.upgradeable, "upgradeable belts not found")
    expect(model.belt_items.get("iron-plate", 0) > 0, "belt contents not read")
    expect(len(model.supply_depots) == 1, "depot not listed")
    expect(model.stock_of("copper-plate") == 400, "chest stock not read")
    report["factory_model"] = {
        "entity_total": model.entity_total,
        "entity_counts": dict(model.entity_counts),
        "belt_items": dict(model.belt_items),
        "damaged_count": model.damaged_count,
        "upgradeable": dict(model.upgradeable),
        "free_chunks": len(model.free_chunks()),
    }

    candidates = bridge.discover_sources("nauvis", "player", CENTER, 64)
    by_material = {value.material: value for value in candidates}
    expect("iron-plate" in by_material, f"iron source not found: {candidates}")
    expect(by_material["iron-plate"].sustained, "fed chest should be sustained")
    expect("copper-plate" in by_material, "stock chest not found")
    expect(not by_material["copper-plate"].sustained, "stock chest is not fed")
    expect(
        fixture["depot"] not in {value.unit_number for value in candidates},
        "the depot must not be offered as a source",
    )
    adopted = bridge.adopt_sources(
        "nauvis",
        "player",
        1,
        tuple(value for value in candidates if value.kind == "item"),
    )
    endpoints = bridge.inputs("player", "nauvis", 1)
    expect(
        {value.item for value in endpoints} >= {"iron-plate", "copper-plate"},
        f"discovered sources were not registered: {adopted}",
    )
    report["discovered_sources"] = [
        {
            "kind": value.kind,
            "material": value.material,
            "rate_per_minute": value.rate_per_minute,
            "basis": value.basis,
        }
        for value in candidates
    ]

    stager = SiteWorkStager(bridge)

    reply = stager.stage(
        order(1001, "upgrade belts to fast"),
        operation="upgrade",
        target="belts",
        upgrade_to="fast",
    )
    note = approve_and_run(scenario, bridge, staged_plan_id(reply), timeout)
    expect(count(scenario, "fast-transport-belt") == 12, "belts were not upgraded")
    expect(count(scenario, "transport-belt") == 0, "old belts remain")
    report["upgrade"] = {"reply": reply, "verification": note}

    reply = stager.stage(order(1002, "repair the walls"), operation="repair")
    note = approve_and_run(scenario, bridge, staged_plan_id(reply), timeout)
    damaged = bridge.factory_scan("nauvis", "player", CENTER, 32, mode="damaged")
    expect(not damaged.entities, f"still damaged: {damaged.entities}")
    report["repair"] = {"reply": reply, "verification": note}

    reply = stager.stage(
        order(1003, "remove the walls"),
        operation="remove",
        target="walls",
        radius=32,
    )
    plan_id = staged_plan_id(reply)
    expect(count(scenario, "stone-wall") == 5, "nothing may go before approval")
    note = approve_and_run(scenario, bridge, plan_id, timeout)
    expect(count(scenario, "stone-wall") == 0, "walls were not removed")
    report["remove"] = {"reply": reply, "verification": note}

    depot = json.loads(
        scenario.lua(
            "local e = game.surfaces.nauvis.find_entities_filtered("
            '{name = "steel-chest"})[1] local r = {} '
            "for _, i in pairs(e.get_inventory(defines.inventory.chest)"
            ".get_contents()) do r[i.name] = i.count end "
            "rcon.print(helpers.table_to_json(r))"
        )
    )
    expect(depot.get("stone-wall") == 5, f"walls not returned to depot: {depot}")
    expect(depot.get("transport-belt") == 12, f"old belts not returned: {depot}")
    report["depot_after"] = depot

    refusal = stager.stage(
        order(1004, "remove the walls"),
        operation="remove",
        target="walls",
    )
    expect("/fc approve" not in refusal, "an empty removal must be refused")
    report["refusal"] = refusal

    bad_lines = [
        line
        for line in scenario.logs().splitlines()
        if (" Error " in line and "EOF on stdin" not in line)
        or "stack traceback" in line.lower()
    ]
    expect(not bad_lines, "Factorio log has errors:\n" + "\n".join(bad_lines[-10:]))
    bridge.close()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--factorio-binary", type=Path, required=True)
    parser.add_argument(
        "--artifact-dir",
        type=Path,
        default=ROOT / "artifacts" / "headless-existing-factory",
    )
    parser.add_argument("--rcon-port", type=int, default=27115)
    parser.add_argument("--timeout", type=float, default=300)
    args = parser.parse_args()
    scenario = DirectScenario(
        args.factorio_binary.resolve(),
        args.artifact_dir,
        args.rcon_port,
    )
    try:
        report = run(scenario, args.timeout)
    finally:
        scenario.stop()
    (scenario.artifact_dir / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    print("existing-factory acceptance passed")


if __name__ == "__main__":
    main()
