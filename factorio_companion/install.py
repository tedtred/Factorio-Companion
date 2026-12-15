"""One-step setup for playing with the companion on your own computer.

``factorio-companion setup`` installs the mod into Factorio's mods folder,
turns on Factorio's local RCON socket (used when you host a save from the
multiplayer menu), and writes the service's config file with a matching
password. It needs no Docker and no hand-edited files.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .config import default_config_path, read_env_file, write_env_values

MOD_NAME = "factorio-companion"
DEFAULT_RCON_PORT = 27015
_SOCKET_KEY = "local-rcon-socket"
_PASSWORD_KEY = "local-rcon-password"
_INSTALLED_MOD = re.compile(rf"^{re.escape(MOD_NAME)}_\d+\.\d+\.\d+(\.zip)?$")


class SetupError(RuntimeError):
    """A setup step could not finish; the message says what to do next."""


@dataclass(frozen=True)
class RconSettings:
    port: int
    password: str
    changed: bool


@dataclass(frozen=True)
class SetupResult:
    mod_archive: Path
    config_path: Path
    rcon: RconSettings
    kept_unpacked_mod: Path | None


def find_factorio_user_dir(
    environ: dict[str, str] | None = None,
    *,
    platform: str | None = None,
    home: Path | None = None,
) -> Path | None:
    """Factorio's user data folder: the one holding ``mods`` and ``config``."""

    values = dict(os.environ) if environ is None else environ
    system = platform or sys.platform
    home_dir = home or Path.home()
    candidates: list[Path] = []
    if system.startswith("win"):
        appdata = values.get("APPDATA")
        candidates.append(
            Path(appdata) / "Factorio"
            if appdata
            else home_dir / "AppData" / "Roaming" / "Factorio"
        )
    elif system == "darwin":
        candidates.append(
            home_dir / "Library" / "Application Support" / "factorio"
        )
    else:
        candidates.append(home_dir / ".factorio")
        candidates.append(
            home_dir / ".var/app/com.valvesoftware.Steam/.factorio"
        )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def find_mod_source(start: Path | None = None) -> Path:
    """The production mod folder in this checkout."""

    root = start or Path(__file__).resolve().parents[1]
    matches = sorted(
        path
        for path in (root / "mods").glob(f"{MOD_NAME}_*")
        if path.is_dir() and (path / "info.json").is_file()
        and _INSTALLED_MOD.match(path.name)
    )
    if not matches:
        raise SetupError(
            f"The mod folder was not found under {root / 'mods'}. Run setup "
            "from a full copy of the Factorio Companion repository."
        )
    return matches[-1]


def install_mod(mod_source: Path, mods_dir: Path) -> tuple[Path, Path | None]:
    """Zip the mod into Factorio's mods folder, replacing older zips.

    An unpacked ``factorio-companion_x.y.z`` folder is left alone, because it
    is most likely a developer's link to a checkout. Factorio prefers it over
    the zip, so it is returned for the caller to mention.
    """

    info = json.loads((mod_source / "info.json").read_text(encoding="utf-8"))
    archive_root = f"{info['name']}_{info['version']}"
    mods_dir.mkdir(parents=True, exist_ok=True)
    kept: Path | None = None
    for existing in sorted(mods_dir.iterdir()):
        if not _INSTALLED_MOD.match(existing.name):
            continue
        if existing.is_dir():
            kept = existing
        else:
            existing.unlink()
    archive_path = mods_dir / f"{archive_root}.zip"
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(mod_source.rglob("*")):
            if path.is_file():
                relative = path.relative_to(mod_source).as_posix()
                archive.write(path, f"{archive_root}/{relative}")
    return archive_path, kept


def _setting_line(key: str) -> re.Pattern[str]:
    return re.compile(rf"^\s*(;\s*)?{re.escape(key)}\s*=(.*)$")


def _active_value(lines: list[str], key: str) -> str:
    pattern = _setting_line(key)
    for line in lines:
        match = pattern.match(line)
        if match and match.group(1) is None:
            return match.group(2).strip()
    return ""


def _set_value(lines: list[str], key: str, value: str) -> None:
    """Set ``key`` in place, uncommenting Factorio's stock line when present."""

    pattern = _setting_line(key)
    active = [
        index
        for index, line in enumerate(lines)
        if (match := pattern.match(line)) and match.group(1) is None
    ]
    commented = [
        index
        for index, line in enumerate(lines)
        if (match := pattern.match(line)) and match.group(1) is not None
    ]
    target = (active or commented or [None])[0]
    if target is not None:
        lines[target] = f"{key}={value}"
        return
    section = next(
        (
            index
            for index, line in enumerate(lines)
            if line.strip().lower() == "[other]"
        ),
        None,
    )
    if section is None:
        lines.extend(["", "[other]", f"{key}={value}"])
    else:
        lines.insert(section + 1, f"{key}={value}")


def configure_rcon(config_ini: Path, *, port: int = DEFAULT_RCON_PORT) -> RconSettings:
    """Turn on the RCON socket Factorio opens when a player hosts a game.

    A password and port the player already set are kept. The socket is bound
    to this computer only, because RCON gives full console control.
    """

    if not config_ini.is_file():
        raise SetupError(
            f"{config_ini} does not exist. Start Factorio once, close it, and "
            "run setup again."
        )
    original = config_ini.read_text(encoding="utf-8")
    lines = original.splitlines()
    password = _active_value(lines, _PASSWORD_KEY)
    socket_value = _active_value(lines, _SOCKET_KEY)
    existing_port = 0
    if ":" in socket_value:
        tail = socket_value.rpartition(":")[2]
        existing_port = int(tail) if tail.isdigit() else 0
    if not password:
        password = secrets.token_hex(16)
        _set_value(lines, _PASSWORD_KEY, password)
    if existing_port > 0:
        port = existing_port
    else:
        _set_value(lines, _SOCKET_KEY, f"127.0.0.1:{port}")
    updated = "\n".join(lines) + "\n"
    changed = updated != original
    if changed:
        backup = config_ini.with_name(config_ini.name + ".before-companion")
        if not backup.exists():
            shutil.copyfile(config_ini, backup)
        config_ini.write_text(updated, encoding="utf-8")
    return RconSettings(port=port, password=password, changed=changed)


def factorio_is_running(user_dir: Path) -> bool:
    """Factorio keeps a ``.lock`` file in its user folder while it runs."""

    return (user_dir / ".lock").exists()


def run_setup(
    user_dir: Path,
    config_path: Path,
    *,
    mod_source: Path | None = None,
    port: int = DEFAULT_RCON_PORT,
    ignore_lock: bool = False,
) -> SetupResult:
    if not user_dir.is_dir():
        raise SetupError(
            f"{user_dir} is not a folder. Pass --factorio-dir with the folder "
            "that holds Factorio's mods and config folders."
        )
    if factorio_is_running(user_dir) and not ignore_lock:
        raise SetupError(
            "Factorio looks like it is running. It rewrites its settings when "
            "it closes, which would undo this setup. Close Factorio and run "
            "setup again. If it is closed, a crash left a stale lock; pass "
            "--ignore-lock."
        )
    source = mod_source or find_mod_source()
    rcon = configure_rcon(user_dir / "config" / "config.ini", port=port)
    archive, kept = install_mod(source, user_dir / "mods")
    existing = read_env_file(config_path)
    updates = {
        "FACTORIO_RCON_HOST": "127.0.0.1",
        "FACTORIO_RCON_PORT": str(rcon.port),
        "FACTORIO_RCON_PASSWORD": rcon.password,
    }
    if not existing.get("FC_STATE_PATH"):
        updates["FC_STATE_PATH"] = str(
            config_path.parent / "factorio-companion.db"
        )
    if not existing.get("FC_REASONER"):
        updates["FC_REASONER"] = "rule_based"
    write_env_values(config_path, updates)
    return SetupResult(
        mod_archive=archive,
        config_path=config_path,
        rcon=rcon,
        kept_unpacked_mod=kept,
    )


def _report(result: SetupResult) -> str:
    lines = [
        "Factorio Companion is set up.",
        "",
        f"  Mod installed:   {result.mod_archive}",
        f"  Service config:  {result.config_path}",
        f"  RCON:            127.0.0.1:{result.rcon.port} (this computer only)",
    ]
    if result.kept_unpacked_mod is not None:
        lines += [
            "",
            f"  Note: {result.kept_unpacked_mod} is an unpacked copy of the "
            "mod. Factorio loads it instead of the zip, so update or remove "
            "it yourself.",
        ]
    lines += [
        "",
        "Next:",
        "  1. Start the service: start.bat on Windows, ./start.sh elsewhere.",
        "  2. Start Factorio and host your save: Multiplayer, Host saved game.",
        "     Hosting is what opens the connection the companion uses. You can",
        "     host privately and play alone.",
        "  3. In game, type /fc setup to check the connection and paste a",
        "     Claude or OpenAI API key. Without a key the companion still",
        "     works with its built-in rules.",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="factorio-companion setup",
        description="Install the mod and connect the service to Factorio.",
    )
    parser.add_argument(
        "--factorio-dir",
        type=Path,
        help="Factorio's user data folder (holds mods and config). Found "
        "automatically in the usual place.",
    )
    parser.add_argument(
        "--rcon-port",
        type=int,
        default=DEFAULT_RCON_PORT,
        help="Port to use when Factorio has none configured yet.",
    )
    parser.add_argument(
        "--ignore-lock",
        action="store_true",
        help="Continue even though Factorio's lock file exists.",
    )
    args = parser.parse_args(argv)
    user_dir = args.factorio_dir or find_factorio_user_dir()
    if user_dir is None:
        print(
            "Factorio's user data folder was not found. Start Factorio once, "
            "or pass --factorio-dir.",
            file=sys.stderr,
        )
        return 1
    try:
        result = run_setup(
            user_dir,
            default_config_path(),
            port=args.rcon_port,
            ignore_lock=args.ignore_lock,
        )
    except SetupError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(_report(result))
    return 0
