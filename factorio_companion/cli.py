"""Command line entry point: ``factorio-companion [setup|check|run]``."""

from __future__ import annotations

import sys

from .bridge import BridgeError, FactorioBridge
from .config import Settings, default_config_path


def check() -> int:
    """Say, in plain words, whether the service could talk to the game."""

    config_path = default_config_path()
    settings = Settings.load()
    found = "found" if config_path.is_file() else "missing"
    print(f"Config file: {config_path} ({found})")
    if not settings.rcon_password:
        print("No RCON password is configured. Run `factorio-companion setup`.")
        return 1
    reasoner = settings.reasoner.strip().lower()
    if reasoner in {"claude", "anthropic"}:
        key_set = bool(settings.anthropic_api_key)
        print(f"Model: Claude, API key {'set' if key_set else 'NOT set'}")
    elif reasoner in {"openai", "responses"}:
        key_set = bool(settings.openai_api_key)
        print(f"Model: OpenAI, API key {'set' if key_set else 'NOT set'}")
    else:
        print("Model: none, built-in rules only (set a key with /fc setup)")
    bridge = FactorioBridge.from_connection(
        settings.rcon_host,
        settings.rcon_port,
        settings.rcon_password,
        secret=settings.bridge_secret,
        protocol_version=2,
    )
    try:
        reply = bridge.ping()
    except BridgeError as exc:
        print(
            f"Could not reach the mod at {settings.rcon_host}:"
            f"{settings.rcon_port}: {exc}"
        )
        print(
            "Is Factorio running, with the save hosted from the Multiplayer "
            "menu and the Factorio Companion mod enabled?"
        )
        return 1
    finally:
        bridge.close()
    print(f"Connected to Factorio Companion mod {reply.get('version', '?')}.")
    return 0


def main(argv: list[str] | None = None) -> None:
    arguments = list(sys.argv[1:] if argv is None else argv)
    command = arguments[0] if arguments else ""
    if command == "setup":
        from .install import main as setup_main

        raise SystemExit(setup_main(arguments[1:]))
    if command == "check":
        raise SystemExit(check())
    if command == "run":
        arguments = arguments[1:]
    from .service import main as service_main

    service_main(arguments)
