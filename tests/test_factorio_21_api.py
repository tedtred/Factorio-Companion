from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODS = ROOT / "mods"

# Runtime API that Factorio 2.1 removed or made read-only. Each entry was
# confirmed against a live 2.1.25 headless server. Several call sites wrap
# property reads in pcall, so a removed property fails silently instead of
# raising; this guard keeps those from coming back.
REMOVED_IN_2_1 = {
    r"\.fluidbox(?![A-Za-z0-9_])": (
        "LuaEntity.fluidbox was removed; use entity.get_fluid(i), "
        "entity.set_fluid(i, fluid), entity.fluids_count and "
        "entity.get_fluid_box_pipe_connections(i)"
    ),
    r"defines\.inventory\.(furnace|assembling_machine|rocket_silo)_": (
        "crafting-machine inventories were merged; use "
        "defines.inventory.crafter_input, crafter_output, crafter_modules "
        "or crafter_trash"
    ),
    r"\.active\s*=(?!=)": (
        "LuaEntity.active is read-only; write entity.disabled_by_script"
    ),
    r"\.minable\s*=(?!=)": (
        "LuaEntity.minable is read-only; write entity.minable_flag"
    ),
    r"recipe\.category(?![A-Za-z0-9_])": (
        "recipes have a list of categories; read recipe.categories"
    ),
    r"product\.probability(?![A-Za-z0-9_])": (
        "product.probability was split into independent_probability and "
        "shared_probability; use product_probability(product)"
    ),
    r"game\.create_profiler": "use helpers.create_profiler",
    r"pipette_entity": "LuaPlayer.pipette_entity was renamed to pipette",
}


class Factorio21ApiTests(unittest.TestCase):
    def test_mods_declare_factorio_2_1(self) -> None:
        infos = sorted(MODS.glob("*/info.json"))
        self.assertTrue(infos)
        for info in infos:
            text = info.read_text(encoding="utf-8")
            self.assertIn('"factorio_version": "2.1"', text, info)
            self.assertIn("base >= 2.1", text, info)

    def test_lua_does_not_use_api_removed_in_2_1(self) -> None:
        offences: list[str] = []
        for path in sorted(MODS.rglob("*.lua")):
            lines = path.read_text(encoding="utf-8").splitlines()
            for number, line in enumerate(lines, start=1):
                code = line.split("--", 1)[0]
                for pattern, advice in REMOVED_IN_2_1.items():
                    if re.search(pattern, code):
                        offences.append(
                            f"{path.relative_to(ROOT)}:{number}: {advice}"
                        )
        self.assertEqual(offences, [])

    def test_pinned_runtime_is_consistent(self) -> None:
        pins: set[str] = set()
        sources = [
            ROOT / "docker-compose.yml",
            *sorted((ROOT / ".github" / "workflows").glob("*.yml")),
            *sorted((ROOT / "scripts").glob("run_headless_*.py")),
        ]
        for path in sources:
            pins.update(
                re.findall(
                    r"factoriotools/factorio:([0-9][0-9.]*)",
                    path.read_text(encoding="utf-8"),
                )
            )
        self.assertEqual(len(pins), 1, pins)
        self.assertTrue(next(iter(pins)).startswith("2.1."), pins)

    def test_compose_publishes_rcon_on_loopback_only(self) -> None:
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        mappings = re.findall(r'-\s*"([^"]*27015[^"]*)"', compose)
        self.assertTrue(mappings)
        for mapping in mappings:
            self.assertTrue(mapping.startswith("127.0.0.1:"), mapping)


if __name__ == "__main__":
    unittest.main()
